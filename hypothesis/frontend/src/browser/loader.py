# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Fetches a project, then either fuzzes it or runs the dashboard for it.

Runs under Pyodide, in worker.ts. As with ``hypothesis fuzz``, the workers and
the dashboard each collect the tests for themselves, and communicate only
through the Hypothesis database.
"""

import asyncio
import configparser
import io
import os
import shutil
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import micropip
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from pyodide.ffi import to_js
from pyodide.http import pyfetch

PROJECTS = Path("/projects")
TEST_GROUPS = {"test", "tests", "testing", "dev"}
# Tests sometimes read data files, so we fetch more than just the python code
# from a repository, but there's no point in downloading its images.
MAX_FILES = 3000
MAX_FILE_SIZE = 512 * 1024
SOURCE_SUFFIXES = {".py", ".pyi", ".toml", ".cfg", ".ini"}

EXAMPLE = """
from hypothesis import given, strategies as st


def run_length_encode(text):
    runs = []
    for char in text:
        if runs and runs[-1][0] == char:
            runs[-1][1] += 1
        else:
            runs.append([char, 1])
    return runs


def run_length_decode(runs):
    return "".join(char * count for char, count in runs)


def merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        # bug: this should also merge the intervals when start == merged[-1][1]
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def classify_triangle(a, b, c):
    a, b, c = sorted([a, b, c])
    if a + b <= c:
        return "invalid"
    if a == b == c:
        return "equilateral"
    if a == b or b == c:
        return "isosceles"
    if a * a + b * b == c * c:
        return "right"
    return "scalene"


@given(st.text())
def test_run_length_roundtrip(text):
    assert run_length_decode(run_length_encode(text)) == text


@given(st.lists(st.tuples(st.integers(), st.integers()).map(sorted)))
def test_merged_intervals_do_not_touch(intervals):
    merged = merge_intervals(intervals)
    for (_, end), (start, _) in zip(merged, merged[1:]):
        assert end < start


sides = st.integers(min_value=1, max_value=10_000)


@given(sides, sides, sides)
def test_classify_triangle(a, b, c):
    kind = classify_triangle(a, b, c)
    assert kind == classify_triangle(c, a, b)
    if kind == "equilateral":
        assert a == b == c
"""


class LoadError(Exception):
    """Something we expect to go wrong, with a message for the user."""


async def fetch(url, *, what):
    try:
        response = await pyfetch(url)
    except OSError as e:
        raise LoadError(f"Could not download {what}: {e}") from e
    if response.status == 404:
        raise LoadError(f"Could not find {what}.")
    if not response.ok:
        raise LoadError(f"Could not download {what} (HTTP {response.status}).")
    return response


def unpack(data, filename, dest):
    if filename.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            zf.extractall(dest)
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(dest, filter="data")
    children = list(dest.iterdir())
    return children[0] if len(children) == 1 and children[0].is_dir() else dest


async def fetch_pypi(name, version, report):
    url = f"https://pypi.org/pypi/{name}/{version + '/' if version else ''}json"
    what = f"{name} {version or ''}".strip()
    metadata = await (await fetch(url, what=f"{what} on PyPI")).json()
    version = metadata["info"]["version"]
    sdists = [f for f in metadata["urls"] if f["packagetype"] == "sdist"]
    if not sdists:
        raise LoadError(
            f"{name} {version} has no source distribution on PyPI, and wheels "
            "rarely include the tests. Try its GitHub repository instead."
        )
    sdist = sdists[0]
    report(f"Downloading {sdist['filename']}")
    data = await (await fetch(sdist["url"], what=sdist["filename"])).bytes()
    root = unpack(data, sdist["filename"], PROJECTS / "pypi")

    report(f"Installing {name} {version}")
    try:
        await micropip.install(f"{name}=={version}")
    except Exception as e:
        # It might still work from the sdist's source, if it's pure python.
        report(f"Could not install {name} from a wheel, using its source: {e}")
    return root


async def fetch_github(owner, repo, ref, report):
    # jsDelivr mirrors GitHub with the CORS headers which GitHub's own tarballs
    # lack, and without the rate limits of GitHub's API.
    ref = ref or "HEAD"
    what = f"github.com/{owner}/{repo}" + ("" if ref == "HEAD" else f" at {ref}")
    report(f"Listing the files in {what}")
    listing = await fetch(
        f"https://data.jsdelivr.com/v1/packages/gh/{owner}/{repo}@{ref}?structure=flat",
        what=what,
    )
    files = [
        f["name"] for f in (await listing.json())["files"] if f["size"] <= MAX_FILE_SIZE
    ]
    # most important first, in case we have to leave some out
    files.sort(key=lambda name: (Path(name).suffix not in SOURCE_SUFFIXES, name))
    if len(files) > MAX_FILES:
        report(f"Only downloading {MAX_FILES} of the {len(files)} files")
        files = files[:MAX_FILES]

    root = PROJECTS / "github" / repo
    semaphore = asyncio.Semaphore(16)
    done = 0

    async def download(name):
        nonlocal done
        async with semaphore:
            try:
                response = await fetch(
                    f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{ref}{name}",
                    what=name,
                )
            except LoadError as e:
                # jsDelivr refuses to serve some kinds of file, such as .bat
                report(f"{e} Continuing without it.")
            else:
                path = root / name.lstrip("/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(await response.bytes())
        done += 1
        if done % 50 == 0 or done == len(files):
            report(f"Downloaded {done}/{len(files)} files")

    await asyncio.gather(*map(download, files))
    return root


def write_example():
    root = PROJECTS / "example"
    root.mkdir(parents=True)
    (root / "test_example.py").write_text(EXAMPLE, encoding="utf-8")
    return root


def requirements(root):
    """The requirements of the project in ``root``, and of its tests."""
    found = []
    name = None

    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = config.get("project", {})
        name = project.get("name")
        found += project.get("dependencies", [])
        groups = project.get("optional-dependencies", {}) | config.get(
            "dependency-groups", {}
        )
        for group, group_requirements in groups.items():
            if group in TEST_GROUPS:
                # dependency groups can also include other groups, as a dict
                found += [r for r in group_requirements if isinstance(r, str)]

    setup_cfg = root / "setup.cfg"
    if setup_cfg.exists():
        config = configparser.ConfigParser()
        config.read(setup_cfg, encoding="utf-8")
        name = name or config.get("metadata", "name", fallback=None)
        found += config.get("options", "install_requires", fallback="").splitlines()
        for group in TEST_GROUPS:
            found += config.get(
                "options.extras_require", group, fallback=""
            ).splitlines()

    result = []
    for requirement in found:
        try:
            parsed = Requirement(requirement)
        except InvalidRequirement:
            continue
        if parsed.marker is not None and not parsed.marker.evaluate():
            continue
        # eg a "dev" extra of "mypackage[tests]"
        if name is not None and canonicalize_name(parsed.name) == canonicalize_name(
            name
        ):
            continue
        result.append(requirement.strip())
    return sorted(set(result))


async def install_requirements(root, report):
    for requirement in requirements(root):
        report(f"Installing {requirement}")
        try:
            await micropip.install(requirement)
        except Exception as e:
            # Often the tests we care about don't need it anyway.
            message = str(e).strip().splitlines()[-1]
            report(f"Could not install {requirement}: {message}")


def mirrored_database(path, post):
    from hypothesis.database import DirectoryBasedExampleDatabase, ExampleDatabase

    class MirroredDatabase(ExampleDatabase):
        """A database which shares each change with its copies in the other
        web workers, like a directory which they can all see."""

        def __init__(self):
            super().__init__()
            self._db = DirectoryBasedExampleDatabase(path)

        def __repr__(self):
            return f"MirroredDatabase({path!r})"

        def fetch(self, key):
            return self._db.fetch(key)

        def save(self, key, value):
            self._db.save(key, value)
            post("save", to_js(key), to_js(value))
            self._broadcast_change(("save", (key, value)))

        def delete(self, key, value):
            self._db.delete(key, value)
            post("delete", to_js(key), to_js(value))
            self._broadcast_change(("delete", (key, value)))

        def receive(self, operation, key, value):
            """Apply a change which another worker made to its copy."""
            key = bytes(key.to_py())
            value = bytes(value.to_py())
            getattr(self._db, operation)(key, value)
            self._broadcast_change((operation, (key, value)))

        # we tell our listeners about each change ourselves
        def _start_listening(self):
            pass

        def _stop_listening(self):
            pass

    return MirroredDatabase()


async def prepare(source, report, database_path, post):
    """Fetch and install the project described by ``source``.

    Returns the arguments for pytest to collect its tests, and the database.
    """
    shutil.rmtree(PROJECTS, ignore_errors=True)
    if source["kind"] == "pypi":
        root = await fetch_pypi(source["name"], source.get("version"), report)
    elif source["kind"] == "github":
        root = await fetch_github(
            source["owner"], source["repo"], source.get("ref"), report
        )
    else:
        root = write_example()

    await install_requirements(root, report)
    os.chdir(root)
    sys.path.insert(0, str(root / "src" if (root / "src").is_dir() else root))

    # Import this only now, so that we pick up a version of Hypothesis's
    # dependencies which the project might have pinned.
    from hypothesis import settings

    database = mirrored_database(database_path, post)
    settings.register_profile("hypofuzz-browser", database=database)
    settings.load_profile("hypofuzz-browser")

    pytest_args = [
        *([source["path"]] if source.get("path") else []),
        "-p",
        "no:cacheprovider",
        # options here are often for plugins which we haven't installed
        "-o",
        "addopts=",
    ]
    return pytest_args, database


NO_TESTS = (
    "Could not collect any Hypothesis tests to fuzz. If this project has some, "
    "they might not be included in what we downloaded, or need something which "
    "isn't available in the browser."
)


async def start(role, source, report, fail, database_path, post, index, n_workers):
    """Start the dashboard for the project described by ``source``, or the
    fuzz worker ``index`` of ``n_workers``.

    Returns it, and the function to call with each change which another
    worker makes to the database. Returns None, after calling ``fail``, if
    we couldn't start.
    """
    try:
        pytest_args, database = await prepare(
            source.to_py(), report, database_path, post
        )
        report("Collecting tests")
        try:
            if role == "dashboard":
                started = await start_dashboard(pytest_args)
            else:
                started = start_worker(pytest_args, index, n_workers)
        except SystemExit as e:
            raise LoadError(e.code if isinstance(e.code, str) else NO_TESTS) from None
    except LoadError as e:
        fail(str(e))
        return None
    return started, database.receive


async def start_dashboard(pytest_args):
    from hypothesis.extra.hypofuzz.dashboard.inprocess import InProcessDashboard

    dashboard = InProcessDashboard(pytest_args)
    await dashboard.start()
    return dashboard


def start_worker(pytest_args, index, n_workers):
    from hypothesis.extra.hypofuzz import detection
    from hypothesis.extra.hypofuzz.hypofuzz import FuzzWorker, assign_nodeids

    detection._in_hypofuzz_run = True
    worker = FuzzWorker(
        pytest_args=pytest_args,
        shared_state={"hub_state": {}, "worker_state": {"nodeids": {}}},
    )
    worker.setup()
    # Every worker collects the same tests, so they agree on how to share
    # them out without a hub to tell them.
    worker.shared_state["hub_state"]["nodeids"] = assign_nodeids(
        list(worker.collected_targets), n_workers=n_workers
    )[index]
    return worker
