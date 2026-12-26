# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import contextlib
import dataclasses
import inspect
import json
import os
import queue
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from queue import Queue
from urllib.parse import quote

import requests
from wsproto import ConnectionType, WSConnection
from wsproto.events import CloseConnection, RejectConnection, Request, TextMessage

from hypothesis.database import DirectoryBasedExampleDatabase, InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import collection
from hypothesis.extra.hypofuzz.collection import CollectionResult, collect_tests
from hypothesis.extra.hypofuzz.database import (
    FailureState,
    HypofuzzDatabase,
    test_keys_key,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.internal.escalation import InterestingOrigin
from hypothesis.internal.reflection import get_pretty_function_description

FRONTEND_DIST = Path(collection.__file__).parent / "frontend" / "dist"


# How long to wait for something which should happen promptly. This is generous
# because the tests may be sharing the machine, or running under coverage.
WAIT = 60


def fuzz_target(test):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test, database=db)
    target._enter_fixtures()
    return target


def check_serves_frontend(port: int) -> None:
    # A source checkout only has the frontend after running `npm run build`
    # in hypothesis/frontend/; without it the dashboard still serves the api.
    resp = requests.get(f"http://localhost:{port}", timeout=10)
    built = (FRONTEND_DIST / "index.html").exists()
    assert resp.status_code == (200 if built else 501), resp.text


def is_serving(port: int) -> bool:
    # use an api route, since / is only served once the frontend is built
    url = f"http://localhost:{port}/api/collection_status/"
    try:
        return requests.get(url, timeout=10).status_code == 200
    except requests.ConnectionError:
        # the dashboard prints its port shortly before it starts listening
        return False


def stop(process):
    """Stop `hypothesis fuzz` and every process it started."""
    try:
        group = os.getpgid(process.pid)
    except ProcessLookupError:
        # it has exited already
        process.wait()
        return
    # Interrupt it rather than terminating it, so that each process unwinds and
    # exits normally. Among other things, that lets coverage save its data.
    os.killpg(group, signal.SIGINT)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        pass
    # clean up whatever is left, such as a worker which ignored the interrupt.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(group, signal.SIGKILL)
    process.wait()


def read_websocket(port, *, nodeid=None, until):
    """
    Connect to the dashboard's websocket, and return the events it sends, up to
    the first for which until(events_so_far) is true, or until it disconnects.
    """
    target = "/ws" if nodeid is None else f"/ws?nodeid={quote(nodeid)}"
    connection = WSConnection(ConnectionType.CLIENT)
    events = []
    message = ""
    with socket.create_connection(("localhost", port), timeout=WAIT) as sock:
        sock.sendall(connection.send(Request(host=f"localhost:{port}", target=target)))
        while data := sock.recv(2**16):
            connection.receive_data(data)
            for event in connection.events():
                if isinstance(event, (CloseConnection, RejectConnection)):
                    return events
                if isinstance(event, TextMessage):
                    message += event.data
                    if event.message_finished:
                        events.append(json.loads(message))
                        message = ""
                        if until(events):
                            sock.sendall(connection.send(CloseConnection(1000)))
                            return events
    return events


@dataclass(frozen=True, slots=False)
class Dashboard:
    port: int
    process: subprocess.Popen

    def state(self, *, nodeid=None):
        r = requests.get(
            f"http://localhost:{self.port}/api/tests/{'' if nodeid is None else nodeid}",
            timeout=10,
        )
        r.raise_for_status()
        return r.json()

    def available_patches(self):
        r = requests.get(
            f"http://localhost:{self.port}/api/available_patches/",
            timeout=10,
        )
        r.raise_for_status()
        return r.json()


def wait_for(condition, *, timeout=WAIT, interval):
    for _ in range(int(timeout // interval) + 1):
        if value := condition():
            return value
        time.sleep(interval)
    raise Exception(
        f"timing out after waiting {timeout}s for condition "
        f"{get_pretty_function_description(condition)}"
    )


def wait_for_test_key(db, *, timeout=WAIT):
    keys = wait_for(
        lambda: list(db.fetch(test_keys_key)), interval=0.1, timeout=timeout
    )
    # assume we're only working with a single test
    assert len(keys) == 1
    return next(iter(keys))


def _enqueue_output(stream, queue):
    try:
        for line in iter(stream.readline, ""):
            queue.put((stream, line))
    except (ValueError, OSError):
        # I'm not sure why this can occur, but it happens after I added a
        # `print("collecting results...", end="", flush=True)`. Something about
        # the end being an empty string, or flush=True.
        pass

    stream.close()


@contextmanager
def dashboard(
    *, port: int = 0, test_path: Path | None = None, numprocesses: int = 0
) -> Generator[Dashboard, None, None]:
    """
    Launches a dashboard process with --dashboard-only (unless numprocesses is
    passed). Defaults to a random open port.
    """

    args = [
        "hypothesis",
        "fuzz",
        "--port",
        str(port),
        *(
            ["--dashboard-only"]
            if numprocesses == 0
            else ["--numprocesses", str(numprocesses)]
        ),
    ]

    if test_path is not None:
        args += ["--", str(test_path)]

    process = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        text=True,
        encoding="utf-8",
        # line buffered
        bufsize=1,
    )
    assert process.stdout is not None
    assert process.stderr is not None

    output_queue = Queue()
    output_thread = threading.Thread(
        target=_enqueue_output, args=(process.stdout, output_queue), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_enqueue_output, args=(process.stderr, output_queue), daemon=True
    )
    output_thread.start()
    stderr_thread.start()
    stdout = []
    stderr = []

    def read_output():
        try:
            while True:
                stream, line = output_queue.get(block=True, timeout=0.1)
                if stream == process.stdout:
                    stdout.append(line)
                else:
                    stderr.append(line)
        except queue.Empty:
            pass

    port = None
    # wait for dashboard to start up
    for _ in range(int(WAIT / 0.05)):
        time.sleep(0.05)
        if process.poll() is not None:
            read_output()
            stdout_text = "".join(stdout)
            stderr_text = "".join(stderr)
            raise Exception(
                f"dashboard exited with return code {process.returncode}. "
                f"args: {args}, cwd: {os.getcwd()}\n"
                f"stdout:\n{stdout_text!r}\nstderr:\n{stderr_text!r}"
            )

        read_output()
        stdout_text = "".join(stdout)
        if m := re.search(
            r"Now serving dashboard at http://localhost:(\d+)", stdout_text
        ):
            port = int(m.group(1))
            break
    else:
        read_output()
        stdout_text = "".join(stdout)
        stderr_text = "".join(stderr)
        raise Exception(
            "dashboard took too long to start up. "
            f"stdout:\n{stdout_text!r}\nstderr:\n{stderr_text!r}"
        )

    dashboard = Dashboard(port=port, process=process)

    try:
        wait_for(lambda: is_serving(port), interval=0.01)
        yield dashboard
    finally:
        read_output()

        stop(process)

        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()

        stdout_text = "".join(stdout)
        stderr_text = "".join(stderr)
        debug_msg = ""
        debug_msg += f"[pid {process.pid}] dashboard stdout: "
        debug_msg += f"\n{stdout_text!r}" if stdout_text else "''"
        debug_msg += f"\n[pid {process.pid}] dashboard stderr: "
        debug_msg += f"\n{stderr_text!r}" if stderr_text else "''"
        print(debug_msg)


@contextmanager
def fuzz(test_path, *, n=1, dashboard=False, pytest_args=()):
    process = subprocess.Popen(
        [
            "hypothesis",
            "fuzz",
            "-n",
            str(n),
            "--dashboard" if dashboard else "--no-dashboard",
            "--",
            str(test_path),
            *pytest_args,
        ],
        start_new_session=True,
    )

    try:
        yield
    finally:
        stop(process)


BASIC_TEST_CODE = """
import json
import time

# some non-trivial test that will exercise a bunch of lines
jsons = st.deferred(lambda: st.none() | st.integers() | st.floats() | st.text() | lists | objects)
lists = st.lists(jsons)
objects = st.dictionaries(st.text(), jsons)

def to_jsonable(obj):
    time.sleep(0.01)
    if isinstance(obj, int):
        # create a bunch of artificial branches
        if abs(obj) <= 100:
            pass
        elif abs(obj) <= 200:
            pass
        elif abs(obj) <= 300:
            pass
        elif abs(obj) <= 400:
            pass
        elif abs(obj) <= 500:
            pass
        elif abs(obj) <= 1000:
            pass
        elif abs(obj) <= 2000:
            pass
        elif abs(obj) <= 3000:
            pass
        elif abs(obj) <= 4000:
            pass
        elif abs(obj) <= 5000:
            pass
        elif abs(obj) <= 10_000:
            pass
        elif abs(obj) <= 20_000:
            pass
        elif abs(obj) <= 30_000:
            pass
        elif abs(obj) <= 40_000:
            pass
        elif abs(obj) <= 50_000:
            pass
        return obj
    if isinstance(obj, float):
        return obj
    if isinstance(obj, str):
        return obj
    if isinstance(obj, bool):
        return obj
    if obj is None:
        return obj
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}

    return str(obj)

@given(jsons)
def test(x):
    to_jsonable(x)
"""


def write_test_code(path: Path, db_dir, code: str) -> None:
    code = inspect.cleandoc(f"""
            from unittest import TestCase

            import pytest
            from hypothesis import given, settings, strategies as st, HealthCheck, target
            from hypothesis.database import DirectoryBasedExampleDatabase
            from hypothesis.stateful import RuleBasedStateMachine, rule

            from hypothesis.extra.hypofuzz import in_hypofuzz_run

            settings.register_profile("testing", settings(database=DirectoryBasedExampleDatabase("{db_dir}")))
            settings.load_profile("testing")
            """) + "\n\n" + inspect.cleandoc(code)
    path.write_text(code, encoding="utf-8")


def setup_test_code(tmp_path, code):
    tmp_path.mkdir(exist_ok=True)
    db_dir = tmp_path / "db"
    test_dir = tmp_path / "test"
    test_dir.mkdir()

    write_test_code(test_dir / "test_a.py", db_dir, code)
    return (test_dir, db_dir)


def interesting_origin(n: int | None = None) -> InterestingOrigin:
    """
    Creates and returns an InterestingOrigin, parameterized by n, such that
    interesting_origin(n) == interesting_origin(m) iff n = m.

    Since n=None may by chance concide with an explicitly-passed value of n, I
    recommend not mixing interesting_origin() and interesting_origin(n) in the
    same test.
    """
    try:
        int("not an int")
    except Exception as e:
        origin = InterestingOrigin.from_exception(e)
        return dataclasses.replace(origin, lineno=n if n is not None else origin.lineno)


SIMPLE_TEST_CODE = """
from hypothesis import given, strategies as st

@given(st.integers())
def test_a(n):
    pass
"""


def write_test_for_this_process(directory: Path, code: str = SIMPLE_TEST_CODE) -> Path:
    """
    Write tests to collect in this process, rather than with `hypothesis fuzz`.
    Unlike write_test_code, we must not load a settings profile, and each
    module needs its own name.
    """
    path = Path(tempfile.mkstemp(prefix="test_", suffix=".py", dir=directory)[1])
    path.write_text(code, encoding="utf-8")
    return path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("localhost", 0))
        return s.getsockname()[1]


def collect(code: str, *, debug: bool = False) -> CollectionResult:
    code = inspect.cleandoc("""
            import pytest
            from hypothesis import given, strategies as st, settings, HealthCheck, Phase
            from hypothesis.stateful import RuleBasedStateMachine, Bundle, initialize, rule
            from hypothesis.database import InMemoryExampleDatabase
            """) + "\n" + inspect.cleandoc(code)
    p = Path(tempfile.mkstemp(prefix="test_", suffix=".py")[1])
    p.write_text(code, encoding="utf-8")
    result = collect_tests([str(p)], debug=debug)
    p.unlink()
    return result


def collect_names(code: str) -> set[str]:
    return {fp.test_fn.__name__ for fp in collect(code).fuzz_targets}


def assert_no_failures(db, key):
    fatal_failure = db.fatal_failures.fetch(key)
    assert not fatal_failure, fatal_failure

    for state in [FailureState.SHRUNK, FailureState.UNSHRUNK, FailureState.FIXED]:
        failures = list(db.failures(state=state).fetch(key))
        assert not failures, [
            db.failure_observations(state=state).fetch(key, choices)
            for choices in failures
        ]


def fuzz_with_no_error(tmp_path, code):
    test_path, db_path = setup_test_code(tmp_path, code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_path))

    with fuzz(test_path):
        key = wait_for_test_key(db)
        start = time.time()
        wait_for(
            lambda: len(list(db.rolling_observations.fetch(key))) > 5
            or time.time() - start > 2,
            interval=0.1,
        )

    assert_no_failures(db, key)


@contextmanager
def with_in_hypofuzz_run(*, value: bool = True):
    from hypothesis.extra.hypofuzz import detection

    before = detection._in_hypofuzz_run
    detection._in_hypofuzz_run = value

    try:
        yield
    finally:
        detection._in_hypofuzz_run = before
