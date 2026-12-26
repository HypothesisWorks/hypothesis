# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import requests

from hypothesis.extra.hypofuzz.dashboard.dashboard import frontend_routes
from hypothesis.extra.hypofuzz.dashboard.models import DashboardEventType

from tests.hypofuzz.common import (
    BASIC_TEST_CODE,
    WAIT,
    check_serves_frontend,
    dashboard,
    free_port,
    fuzz,
    read_websocket,
    setup_test_code,
    wait_for,
    write_test_code,
)


def test_can_launch_dashboard(tmp_path):
    test_dir, _db_dir = setup_test_code(tmp_path, BASIC_TEST_CODE)

    port = free_port()
    with dashboard(test_path=test_dir, port=port) as dash:
        assert dash.port == port
        check_serves_frontend(dash.port)
        dash.state()


def test_fuzzing_fills_dashboard(tmp_path):
    test_dir, _db_dir = setup_test_code(tmp_path, BASIC_TEST_CODE)

    with dashboard(test_path=test_dir) as dash:
        state = dash.state()
        assert state.keys() == {"test_a.py::test"}
        # dashboard runs a collection step, so it knows about the test, but doesn't
        # have any reports for it
        assert not state["test_a.py::test"]["reports_by_worker"]

        # now launch a fuzzer, and check that it eventually updates the dashboard state
        with fuzz(test_dir):
            wait_for(
                lambda: len(dash.state()["test_a.py::test"]["reports_by_worker"]) > 0,
                interval=0.25,
            )


def test_dashboard_failure(tmp_path):
    test_dir, db_dir = setup_test_code(
        tmp_path,
        """
        def maybe_fail():
            assert False

        @given(st.integers())
        def test_maybe_fail(n):
            maybe_fail()
        """,
    )

    with dashboard(test_path=test_dir) as dash:
        assert dash.state()["test_a.py::test_maybe_fail"]["failures"] == {}
        with fuzz(test_dir):
            wait_for(
                lambda: dash.state()["test_a.py::test_maybe_fail"]["failures"],
                interval=0.25,
            )

    # if we restart the dasbhoard, the failure is still shown
    with dashboard(test_path=test_dir) as dash:
        failures = dash.state()["test_a.py::test_maybe_fail"]["failures"]
        assert len(failures) == 1
        failure = next(iter(failures.values()))
        assert failure["observation"]["property"] == "test_a.py::test_maybe_fail"
        # TODO wait for shrinking to finish? or put that into a separate test?
        assert failure["state"] in ["unshrunk", "shrunk"]

    # and also if we change the code to pass, but don't run the worker again, the
    # failure is still shown
    write_test_code(
        test_dir / "test_a.py",
        db_dir,
        """
        def maybe_fail():
            assert True

        @given(st.integers())
        def test_maybe_fail(n):
            maybe_fail()
        """,
    )
    with dashboard(test_path=test_dir) as dash:
        failures = dash.state()["test_a.py::test_maybe_fail"]["failures"]
        assert len(failures) == 1
        failure = next(iter(failures.values()))
        assert failure["observation"]["property"] == "test_a.py::test_maybe_fail"
        assert failure["state"] in ["unshrunk", "shrunk"]

        # but if we run the worker again, the failure disappears
        with fuzz(test_dir):
            wait_for(
                lambda: dash.state()["test_a.py::test_maybe_fail"]["failures"] == {},
                interval=0.25,
            )


def get(dash, path):
    response = requests.get(f"http://localhost:{dash.port}{path}", timeout=WAIT)
    response.raise_for_status()
    return response.json()


def types(events):
    return {DashboardEventType(event["type"]) for event in events}


def test_dashboard_api_and_websocket(tmp_path):
    code = BASIC_TEST_CODE + """
@given(st.integers())
def test_fails(n):
    assert n < 1000

@pytest.mark.skip
@given(st.integers())
def test_skipped(n):
    pass
"""
    test_dir, _db_dir = setup_test_code(tmp_path, code)
    nodeid = "test_a.py::test"
    failing = "test_a.py::test_fails"
    with dashboard(test_path=test_dir, numprocesses=1) as dash:
        wait_for(
            lambda: dash.state()[nodeid]["reports_by_worker"]
            and dash.state()[failing]["failures"],
            interval=0.25,
        )

        assert get(dash, f"/api/tests/{nodeid}")["nodeid"] == nodeid
        wait_for(lambda: failing in get(dash, "/api/available_patches/"), interval=0.25)
        for path in [f"failing/{failing}", f"all/{failing}"]:
            response = requests.get(
                f"http://localhost:{dash.port}/api/patch/{path}", timeout=WAIT
            )
            response.raise_for_status()
            assert response.headers["content-type"].startswith("text/plain")
            assert '.via("discovered failure")' in response.text
        statuses = {
            item["nodeid"]: item["status"]
            for item in get(dash, "/api/collection_status/")
        }
        assert statuses == {
            nodeid: "collected",
            failing: "collected",
            "test_a.py::test_skipped": "not_collected",
        }
        assert get(dash, "/api/backing_state/tests")[nodeid]["reports_by_worker"]
        observations = get(dash, "/api/backing_state/observations")
        assert observations[nodeid].keys() == {"rolling", "corpus"}
        assert get(dash, "/api/backing_state/api").keys() == {
            "collection_status",
            "patches",
            "combined_patches",
        }

        # The overview page gets every test, and then updates as they happen,
        # but not their observations.
        def loaded_and_updated(events):
            loaded = [
                i
                for i, event in enumerate(events)
                if event["type"] == DashboardEventType.TEST_LOAD_FINISHED
            ]
            return len(loaded) >= 2 and len(events) > loaded[-1] + 3

        events = read_websocket(dash.port, until=loaded_and_updated)
        assert types(events) >= {
            DashboardEventType.SET_STATUS,
            DashboardEventType.ADD_TESTS,
            DashboardEventType.ADD_REPORTS,
            DashboardEventType.TEST_LOAD_FINISHED,
        }
        assert DashboardEventType.ADD_OBSERVATIONS not in types(events)

        # A test's page gets only that test, including its observations.
        events = read_websocket(
            dash.port,
            nodeid=nodeid,
            until=lambda events: len(events) > 30
            and DashboardEventType.TEST_LOAD_FINISHED in types(events),
        )
        assert DashboardEventType.ADD_OBSERVATIONS in types(events)
        assert DashboardEventType.SET_STATUS not in types(events)
        for event in events:
            assert nodeid in (event.get("nodeid"), *event.get("nodeids", ())) or [
                test["nodeid"] for test in event["tests"]
            ] == [nodeid]

        assert read_websocket(dash.port, nodeid="nonexistent", until=bool) == []


def test_frontend_routes(tmp_path):
    (not_built,) = frontend_routes(tmp_path)
    assert not_built.endpoint.status_code == 501

    (tmp_path / "assets").mkdir()
    (tmp_path / "favicon").mkdir()
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    assets, favicon, index = frontend_routes(tmp_path)
    assert (assets.path, favicon.path) == ("/assets", "/favicon")
    assert index.endpoint.path == tmp_path / "index.html"
