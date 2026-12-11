"""Fetches a project and starts fuzzing it. Runs under Pyodide, in worker.ts."""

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
from pyodide.http import pyfetch

PROJECTS = Path("/projects")
TEST_GROUPS = {"test", "tests", "testing", "dev"}
# Tests sometimes read data files, so we fetch more than just the python code
# from a repository, but there's no point in downloading its images.
MAX_FILES = 3000
MAX_FILE_SIZE = 512 * 1024
SOURCE_SUFFIXES = {".py", ".pyi", ".toml", ".cfg", ".ini"}

EXAMPLE = '''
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
'''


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
        f["name"]
        for f in (await listing.json())["files"]
        if f["size"] <= MAX_FILE_SIZE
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


async def load(source, send, report, fail):
    """Fetch the project described by ``source``, and start fuzzing it.

    Returns None, after calling ``fail``, if that didn't work out.
    """
    try:
        return await _load(source.to_py(), send, report)
    except LoadError as e:
        fail(str(e))
        return None


async def _load(source, send, report):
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

    # Import these only now, so that we pick up a version of Hypothesis's
    # dependencies which the project might have pinned.
    from hypothesis import settings
    from hypothesis.database import InMemoryExampleDatabase
    from hypothesis.extra.hypofuzz import hypofuzz
    from hypothesis.extra.hypofuzz.inprocess import InProcessFuzzer

    # We can't respond to the page while shrinking, so don't do it for an hour.
    hypofuzz.SHRINK_TIMEOUT = 10

    settings.register_profile("hypofuzz-browser", database=InMemoryExampleDatabase())
    settings.load_profile("hypofuzz-browser")

    report("Collecting tests")
    fuzzer = InProcessFuzzer(
        [
            *([source["path"]] if source.get("path") else []),
            "-p",
            "no:cacheprovider",
            # options here are often for plugins which we haven't installed
            "-o",
            "addopts=",
        ],
        send=send,
    )
    try:
        fuzzer.start()
    except SystemExit as e:
        raise LoadError(
            e.code
            if isinstance(e.code, str)
            else "Could not collect any Hypothesis tests to fuzz. If this project "
            "has some, they might not be included in what we downloaded, or "
            "need something which isn't available in the browser."
        ) from None
    return fuzzer
