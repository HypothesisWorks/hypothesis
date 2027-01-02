# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for how the dashboard tracks the database, without serving anything."""

import dataclasses
import json
import subprocess
import threading
from collections import defaultdict
from queue import Empty
from types import SimpleNamespace

import pytest
import requests
import trio
import trio.testing

from hypothesis.database import DirectoryBasedExampleDatabase, InMemoryExampleDatabase
from hypothesis.extra.hypofuzz.collection import CollectionResult, collect_tests
from hypothesis.extra.hypofuzz.dashboard import (
    dashboard,
    models,
    patching,
    state,
    websocket,
)
from hypothesis.extra.hypofuzz.dashboard.models import DashboardEventType
from hypothesis.extra.hypofuzz.dashboard.test import Test
from hypothesis.extra.hypofuzz.dashboard.websocket import _sample_reports, websockets
from hypothesis.extra.hypofuzz.database import (
    FailureState,
    FatalFailure,
    HypofuzzDatabase,
    KnownKeys,
    ObservationStatus,
    Stability,
    choices_hash,
    convert_db_key,
    database,
)
from hypothesis.extra.hypofuzz.database.database import DatabaseEvent, DatabaseEventKey
from hypothesis.extra.hypofuzz.database.models import StatusCounts
from hypothesis.internal.conjecture.data import Status

from tests.common.debug import minimal
from tests.hypofuzz.common import (
    WAIT,
    collect,
    free_port,
    is_serving,
    read_websocket,
    wait_for,
    write_test_for_this_process,
)
from tests.hypofuzz.test_database import observations, reports
from tests.hypofuzz.test_shared_database import PROGRESS

OTHER_KEY = b"k" * DatabaseEvent.DATABASE_KEY_LENGTH
OBSERVATION = dataclasses.replace(
    minimal(observations()),
    status=ObservationStatus.FAILED,
    status_reason="reason",
    property="unknown",
)
REPORT = dataclasses.replace(minimal(reports()), nodeid="unknown")


class Recorder:
    """Stands in for a starlette WebSocket."""

    def __init__(self):
        self.sent = []

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    @property
    def types(self):
        return [DashboardEventType(event["type"]) for event in self.sent]


@pytest.fixture
def no_patches(monkeypatch):
    for name in ["FUNCTIONS", "EXAMPLES", "AVAILABLE", "TRIPLES"]:
        monkeypatch.setattr(patching, name, getattr(patching, name).copy())
        getattr(patching, name).clear()


@pytest.fixture
def dash(monkeypatch, no_patches):
    (target,) = collect("""
        @given(st.integers())
        def test_a(n):
            pass
        """).fuzz_targets
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    not_collected = {"test_b": {"status_reason": "skip"}}
    collected = CollectionResult([target], not_collected)
    monkeypatch.setattr(state, "COLLECTION_RESULT", collected)
    monkeypatch.setattr(state, "db", db)
    monkeypatch.setattr(state, "KNOWN_KEYS", None)
    monkeypatch.setattr(state, "TESTS", {})
    monkeypatch.setattr(state, "OBSERVATIONS_LOADED", set())
    monkeypatch.setattr(state, "_DEFERRED", defaultdict(list))
    yield SimpleNamespace(
        db=db,
        key=target.database_key,
        key_str=target.database_key_str,
        nodeid=target.nodeid,
        load=lambda: state.load_initial_state(target),
    )
    websockets.clear()


def save(key, value, *, database_key=OTHER_KEY):
    return DatabaseEvent(
        type="save",
        database_key=database_key,
        key=key,
        value=value,
        choices_hash=(
            choices_hash((1,)) if key is DatabaseEventKey.CORPUS_OBSERVATION else None
        ),
    )


@pytest.mark.parametrize(
    "event",
    [
        save(DatabaseEventKey.REPORT, REPORT),
        save(DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION, OBSERVATION),
        save(DatabaseEventKey.ROLLING_OBSERVATION, OBSERVATION),
        save(DatabaseEventKey.CORPUS_OBSERVATION, OBSERVATION),
        save(DatabaseEventKey.FAILURE_FATAL, FatalFailure("unknown", "traceback")),
        DatabaseEvent(
            type="delete",
            database_key=OTHER_KEY,
            key=DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
            value=None,
        ),
        DatabaseEvent(
            type="delete",
            database_key=OTHER_KEY,
            key=DatabaseEventKey.CORPUS_OBSERVATION,
            value=None,
            choices_hash=choices_hash((1,)),
        ),
        # we get what we need from the observations of the corpus
        save(DatabaseEventKey.CORPUS, (1,)),
        save(DatabaseEventKey.CORPUS, (1,), database_key=None),
        DatabaseEvent(
            type="delete",
            database_key=OTHER_KEY,
            key=DatabaseEventKey.CORPUS,
            value=(1,),
        ),
        DatabaseEvent(
            type="delete",
            database_key=None,
            key=DatabaseEventKey.CORPUS,
            value=(1,),
        ),
    ],
)
def test_ignores_events_it_has_no_use_for(dash, event):
    if event.database_key is None:
        event = dataclasses.replace(event, database_key=dash.key)
    dash.load()
    assert state.dashboard_events(event) == []


def test_rejects_unknown_event_types(dash):
    event = DatabaseEvent(
        type="rename", database_key=dash.key, key=DatabaseEventKey.REPORT, value=None
    )
    dash.load()
    with pytest.raises(ValueError, match="Unknown database event type"):
        state.dashboard_events(event)


def test_tracks_reports_observations_and_failures(dash):
    dash.load()
    test = state.TESTS[dash.nodeid]
    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid)
    # reports also update the stability, for pages which are already open
    test.rolling_observations = [
        dataclasses.replace(observation, stability=Stability.UNSTABLE)
    ] * 20

    event = state.dashboard_event(
        state.TESTS[dash.nodeid], save(DatabaseEventKey.REPORT, report)
    )
    assert isinstance(event, models.AddReportsEvent)
    assert event.stability == 0
    assert len(test.linear_reports) == 1
    test.rolling_observations = []

    event = state.dashboard_event(
        state.TESTS[dash.nodeid],
        save(DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION, observation),
    )
    assert isinstance(event, models.AddFailuresEvent)
    assert test.failures == {"reason": (FailureState.UNSHRUNK, observation)}

    for key, kind in [
        (DatabaseEventKey.ROLLING_OBSERVATION, "rolling"),
        (DatabaseEventKey.CORPUS_OBSERVATION, "corpus"),
    ]:
        event = state.dashboard_event(state.TESTS[dash.nodeid], save(key, observation))
        assert isinstance(event, models.AddObservationsEvent)
        assert event.observation_type == kind
    assert test.rolling_observations == [observation]
    assert test.all_corpus_observations == [observation]


def test_loads_only_its_own_reports_from_a_shared_database_key(dash, monkeypatch):
    # The same worker fuzzes both tests, so combining its reports for each
    # would look like it had run fewer inputs over time.
    targets = collect("""
        class TestA:
            @given(st.integers())
            def test_a(self, n):
                pass

        class TestB:
            @given(st.integers())
            def test_a(self, n):
                pass
        """).fuzz_targets
    monkeypatch.setattr(state, "COLLECTION_RESULT", CollectionResult(targets, {}))
    (key,) = {target.database_key for target in targets}
    saved = {
        target.nodeid: dataclasses.replace(
            REPORT,
            database_key=target.database_key_str,
            nodeid=target.nodeid,
            elapsed_time=float(i),
            status_counts=StatusCounts(dict.fromkeys(Status, 10 - i)),
        )
        for i, target in enumerate(targets, start=1)
    }
    for report in saved.values():
        dash.db.reports.save(key, report)

    for target in targets:
        state.load_initial_state(target)
    for nodeid, report in saved.items():
        assert state.TESTS[nodeid].has_report(report)
        assert len(state.TESTS[nodeid].linear_reports) == 1


def test_tracks_fatal_failures(dash):
    dash.load()
    test = state.TESTS[dash.nodeid]
    failure = FatalFailure(dash.nodeid, "traceback")

    event = state.dashboard_event(
        state.TESTS[dash.nodeid],
        save(DatabaseEventKey.FAILURE_FATAL, failure, database_key=dash.key),
    )
    assert event == models.SetFatalFailureEvent(dash.nodeid, {"traceback": "traceback"})
    assert test.fatal_failure == failure

    event = state.dashboard_event(
        state.TESTS[dash.nodeid],
        DatabaseEvent(
            type="delete",
            database_key=dash.key,
            key=DatabaseEventKey.FAILURE_FATAL,
            value=None,
        ),
    )
    assert event == models.SetFatalFailureEvent(dash.nodeid, None)
    assert test.fatal_failure is None


def test_rescans_failures_when_one_is_deleted(dash):
    dash.load()
    failures = dash.db.failures(state=FailureState.SHRUNK)
    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    for choices in [(1,), (2, 3), (4, 5, 6)]:
        failures.save(dash.key, choices, observation)
    # a failure which never got its observation
    dash.db.failure_observations(state=FailureState.SHRUNK).delete(
        dash.key, (1,), observation
    )

    event = state.dashboard_event(
        state.TESTS[dash.nodeid],
        DatabaseEvent(
            type="delete",
            database_key=dash.key,
            key=DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
            value=None,
        ),
    )
    assert isinstance(event, models.SetFailuresEvent)
    # we show one failure for each distinct error
    assert list(event.failures) == ["reason"]
    assert state.TESTS[dash.nodeid].failures == {
        "reason": (FailureState.SHRUNK, observation)
    }


@pytest.fixture(params=[True, False], ids=["value-deletion", "no-value-deletion"])
def listen(request, dash):
    """Load the dashboard, and return a list of its events for each later change to
    the database, which might not support value deletion."""
    events = []

    def on_event(event):
        kind, (key, value) = event
        if kind == "delete" and not request.param:
            value = None
        events.extend(state.handle_listener_event((kind, (key, value))))

    def listen():
        dash.load()
        dash.db._db.add_listener(on_event)
        return events

    listen.supports_value_deletion = request.param
    return listen


def test_deleting_failures(dash, listen, monkeypatch):
    shrunk = dash.db.failures(state=FailureState.SHRUNK)
    unshrunk = dash.db.failures(state=FailureState.UNSHRUNK)
    long, short, other = (
        dataclasses.replace(OBSERVATION, property=dash.nodeid, representation=r)
        for r in ["long", "short", "other"]
    )
    unshrunk.save(dash.key, (1, 2), long)
    events = listen()
    test = state.TESTS[dash.nodeid]
    scans = []
    get_failures = state.get_failures
    monkeypatch.setattr(
        state,
        "get_failures",
        lambda *args: scans.append(args) or get_failures(*args),
    )

    # We're already showing the shrunk failure when the unshrunk one is deleted, so
    # only need to look for others if we don't know which one that was.
    shrunk.save(dash.key, (1,), short)
    unshrunk.delete(dash.key, (1, 2))
    assert test.failures == {"reason": (FailureState.SHRUNK, short)}
    assert bool(scans) != listen.supports_value_deletion

    # if we delete the one that we're showing, we show another with the same reason
    shrunk.save(dash.key, (3,), other)
    assert test.failures == {"reason": (FailureState.SHRUNK, other)}
    shrunk.delete(dash.key, (3,))
    assert test.failures == {"reason": (FailureState.SHRUNK, short)}
    shrunk.delete(dash.key, (1,))
    assert test.failures == {}
    assert events[-1] == models.SetFailuresEvent(dash.nodeid, {})


def test_ignores_deletion_of_a_replaced_fatal_failure(dash):
    dash.load()
    test = state.TESTS[dash.nodeid]
    test.fatal_failure = FatalFailure(dash.nodeid, "new")

    def delete(value):
        return state.dashboard_event(
            state.TESTS[dash.nodeid],
            DatabaseEvent(
                type="delete",
                database_key=dash.key,
                key=DatabaseEventKey.FAILURE_FATAL,
                value=value,
            ),
        )

    assert delete(FatalFailure(dash.nodeid, "old")) is None
    assert test.fatal_failure is not None
    assert delete(FatalFailure(dash.nodeid, "new")) is not None
    assert test.fatal_failure is None


def test_removes_evicted_corpus_observations(dash, listen):
    first, second, replacement = (
        dataclasses.replace(OBSERVATION, property=dash.nodeid, representation=r)
        for r in ["first", "second", "replacement"]
    )
    corpus = dash.db.corpus_observations
    dash.db.corpus.save(dash.key, (1,))
    corpus.save(dash.key, (1,), first)
    events = listen()

    def covering_patch():
        (examples,) = patching.EXAMPLES.values()
        return list(examples["covering"].values())

    test = state.TESTS[dash.nodeid]
    corpus.save(dash.key, (2,), second)
    assert test.all_corpus_observations == [first, second]

    # another worker replaces the observation of the same choices
    corpus.save(dash.key, (1,), replacement)
    assert test.all_corpus_observations == [replacement, second]
    # and then finds something better
    corpus.delete(dash.key, (1,), replacement)
    assert test.all_corpus_observations == [second]
    assert covering_patch() == ["second"]

    assert [
        (type(event), [o["representation"] for o in event.observations])
        for event in events
    ] == [
        (models.AddObservationsEvent, ["second"]),
        (models.AddObservationsEvent, ["replacement"]),
        (models.RemoveCorpusObservationsEvent, ["first"]),
        (models.RemoveCorpusObservationsEvent, ["replacement"]),
    ]


def test_removes_evicted_corpus_observations_from_directory_database(
    dash, monkeypatch, tmp_path
):
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(tmp_path / "db"))
    monkeypatch.setattr(state, "db", db)
    dash.db = db
    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    db.corpus.save(dash.key, (1,))
    db.corpus_observations.save(dash.key, (1,), observation)
    recorder = Recorder()
    websockets.add(websocket.TestWebsocket(recorder, dash.nodeid))

    def evict():
        assert state.TESTS[dash.nodeid].all_corpus_observations == [observation]
        db.corpus.delete(dash.key, (1,))
        db.corpus_observations.delete(dash.key, (1,), observation)

    serve(
        dash,
        save=evict,
        client=lambda port: wait_for(
            lambda: DashboardEventType.REMOVE_CORPUS_OBSERVATIONS in recorder.types,
            interval=0.01,
        ),
    )
    db._db.clear_listeners()
    assert state.TESTS[dash.nodeid].all_corpus_observations == []


def test_observations_which_change_while_sending_them(dash):
    first, second = (
        dataclasses.replace(OBSERVATION, property=dash.nodeid, representation=r)
        for r in ["first", "second"]
    )
    dash.db.corpus.save(dash.key, (1,))
    dash.db.corpus_observations.save(dash.key, (1,), first)
    dash.load()

    class SlowRecorder(Recorder):
        async def send_text(self, text):
            await super().send_text(text)
            if self.types[-1] is DashboardEventType.ADD_OBSERVATIONS and not changes:
                for kind, choices, value in [
                    ("save", (2,), second),
                    ("delete", (1,), first),
                ]:
                    event = DatabaseEvent(
                        type=kind,
                        database_key=dash.key,
                        key=DatabaseEventKey.CORPUS_OBSERVATION,
                        value=value,
                        choices_hash=choices_hash(choices),
                    )
                    changes.append(
                        state.dashboard_event(state.TESTS[dash.nodeid], event)
                    )
                    await client.on_event(changes[-1])

    changes = []
    recorder = SlowRecorder()
    client = websocket.TestWebsocket(recorder, dash.nodeid)
    trio.run(client.send_tests, state.TESTS)
    assert len(changes) == 2
    rolling, corpus = (e for e in recorder.sent if "observations" in e)
    assert rolling["observations"] == []
    assert [o["representation"] for o in corpus["observations"]] == ["second"]

    # and from then on, we send each change
    recorder.sent.clear()
    for event in changes:
        trio.run(client.on_event, event)
    assert recorder.types == [
        DashboardEventType.ADD_OBSERVATIONS,
        DashboardEventType.REMOVE_CORPUS_OBSERVATIONS,
    ]


def test_test_websocket_sends_its_test_once_loaded(dash):
    recorder = Recorder()
    client = websocket.TestWebsocket(recorder, dash.nodeid)
    trio.run(client.send_tests, state.TESTS)
    assert recorder.sent == []
    dash.load()
    for _ in range(2):
        trio.run(client.send_tests, state.TESTS)
        assert recorder.types == [
            DashboardEventType.ADD_TESTS,
            DashboardEventType.ADD_OBSERVATIONS,
            DashboardEventType.ADD_OBSERVATIONS,
        ]


def test_survives_failing_to_read_from_the_database(dash, monkeypatch, capsys):
    recorder = Recorder()
    websockets.add(websocket.OverviewWebsocket(recorder))
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    handle_listener_event = state.handle_listener_event

    def handle(event):
        if event[0] == "delete":
            raise ConnectionError
        return handle_listener_event(event)

    monkeypatch.setattr(state, "handle_listener_event", handle)

    def save():
        dash.db.corpus.save(dash.key, (1,))
        dash.db.corpus.delete(dash.key, (1,))
        dash.db.reports.save(dash.key, report)

    serve(
        dash,
        save=save,
        client=lambda port: wait_for(
            lambda: DashboardEventType.ADD_REPORTS in recorder.types, interval=0.01
        ),
    )
    assert "ConnectionError" in capsys.readouterr().err


def test_forgets_a_client_which_cannot_be_sent_to():
    class Closed:
        async def send_text(self, text):
            raise RuntimeError("closed")

    recorder = Recorder()
    closed = websocket.OverviewWebsocket(Closed())
    websockets.update([closed, websocket.OverviewWebsocket(recorder)])
    try:
        trio.run(websocket.broadcast_event, models.TestLoadFinishedEvent(["test"]))
        assert closed not in websockets
        assert recorder.types == [DashboardEventType.TEST_LOAD_FINISHED]
    finally:
        websockets.clear()


def test_overview_webclientskips_observations():
    recorder = Recorder()
    client = websocket.OverviewWebsocket(recorder)

    async def main():
        await client.on_event(models.AddObservationsEvent("test", "rolling", []))
        await client.on_event(models.RemoveCorpusObservationsEvent("test", []))
        await client.on_event(models.TestLoadFinishedEvent(["test"]))

    trio.run(main)
    assert recorder.types == [DashboardEventType.TEST_LOAD_FINISHED]


def test_test_webclientsends_only_events_for_its_test():
    recorder = Recorder()
    client = websocket.TestWebsocket(recorder, "test")

    async def main():
        await client.send_tests({})
        await client.on_event(
            models.SetStatusEvent(count_tests=1, count_tests_loaded=1)
        )
        await client.on_event(models.TestLoadFinishedEvent(["other"]))
        await client.on_event(models.AddReportsEvent("other", "worker", [], None))
        assert recorder.sent == []
        await client.on_event(models.TestLoadFinishedEvent(["test"]))
        await client.on_event(models.AddReportsEvent("test", "worker", [], None))
        await client.on_event(models.SetFatalFailureEvent("test", None))
        # it hasn't been sent the observations that these would change
        await client.on_event(models.AddObservationsEvent("test", "rolling", []))
        await client.on_event(models.RemoveCorpusObservationsEvent("test", []))

    trio.run(main)
    assert recorder.types == [
        DashboardEventType.TEST_LOAD_FINISHED,
        DashboardEventType.ADD_REPORTS,
        DashboardEventType.SET_FATAL_FAILURE,
    ]


def serve(dash, *, save=lambda: None, client):
    """
    Run the dashboard in this process. Once it has loaded, call save() from
    its own thread, and then client(port) from another.
    """
    port = free_port()

    def wait_until_loaded():
        wait_for(lambda: dash.nodeid in state.OBSERVATIONS_LOADED, interval=0.01)

    async def main():
        with trio.fail_after(WAIT):
            async with trio.open_nursery() as nursery:
                nursery.start_soon(dashboard.run_dashboard, port, "localhost")
                await trio.to_thread.run_sync(wait_until_loaded)
                save()
                await trio.to_thread.run_sync(client, port)
                nursery.cancel_scope.cancel()

    trio.run(main)


def test_dashboard_follows_the_database(dash):
    recorder = Recorder()
    websockets.add(websocket.OverviewWebsocket(recorder))
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid)

    def save():
        # we only pass on the last of these: we don't understand the first,
        # haven't loaded the test for the second, and don't use the third.
        dash.db._db.save(b"key", b"value")
        dash.db.reports.save(OTHER_KEY, REPORT)
        dash.db.corpus.save(dash.key, (1,))
        dash.db.reports.save(dash.key, report)

    serve(
        dash,
        save=save,
        client=lambda port: wait_for(
            lambda: DashboardEventType.ADD_REPORTS in recorder.types, interval=0.01
        ),
    )
    assert recorder.types == [
        DashboardEventType.SET_STATUS,
        DashboardEventType.ADD_TESTS,
        DashboardEventType.TEST_LOAD_FINISHED,
        DashboardEventType.ADD_REPORTS,
    ]
    assert len(state.TESTS[dash.nodeid].linear_reports) == 1


def test_serves_api_and_websockets(dash):
    nodeid = dash.nodeid
    observation = dataclasses.replace(OBSERVATION, property=nodeid)
    report = dataclasses.replace(REPORT, nodeid=nodeid, database_key=dash.key_str)
    dash.db.reports.save(dash.key, report)
    dash.db.rolling_observations.save(dash.key, observation, discard_over=10)
    dash.db.corpus.save(dash.key, (1,))
    dash.db.corpus_observations.save(dash.key, (1,), observation)
    dash.db.failures(state=FailureState.SHRUNK).save(dash.key, (2,), observation)
    dash.db.fatal_failures.save(dash.key, FatalFailure(nodeid, "traceback"))

    def get(port, path):
        response = requests.get(f"http://localhost:{port}{path}", timeout=WAIT)
        response.raise_for_status()
        return response.json()

    def loaded(events):
        return events[-1]["type"] == DashboardEventType.TEST_LOAD_FINISHED.value

    def client(port):
        wait_for(lambda: is_serving(port), interval=0.01)
        # this comes from another thread, like those from a database on disk
        later = dataclasses.replace(report, elapsed_time=report.elapsed_time + 1)
        dash.db.reports.save(dash.key, later)

        assert get(port, "/api/tests/").keys() == {nodeid}
        test = get(port, f"/api/tests/{nodeid}")
        assert test["fatal_failure"] == {"traceback": "traceback"}
        assert test["failures"].keys() == {"reason"}
        assert len(test["rolling_observations"]) == 1
        assert len(test["corpus_observations"]) == 1

        def reports():
            tests = get(port, "/api/backing_state/tests")
            return tests[nodeid]["reports_by_worker"][report.worker_uuid]

        wait_for(lambda: len(reports()) == 2, interval=0.01)
        observations = get(port, "/api/backing_state/observations")
        assert {k: len(v) for k, v in observations[nodeid].items()} == {
            "rolling": 1,
            "corpus": 1,
        }
        assert get(port, "/api/available_patches/") == {}
        for path in [f"failing/{nodeid}", "failing/", "failing/unknown", "unknown/"]:
            url = f"http://localhost:{port}/api/patch/{path}"
            assert requests.get(url, timeout=WAIT).status_code == 404
        status = [
            {"nodeid": nodeid, "status": "collected"},
            {"nodeid": "test_b", "status": "not_collected", "status_reason": "skip"},
        ]
        assert get(port, "/api/collection_status/") == status
        assert get(port, "/api/backing_state/api") == {
            "collection_status": status,
            "patches": {nodeid: {"failing": None, "covering": None}},
            "combined_patches": {"failing": None, "covering": None},
        }

        # the overview gets every test and its reports, but not observations
        events = read_websocket(port, until=loaded)
        assert [DashboardEventType(event["type"]) for event in events] == [
            DashboardEventType.SET_STATUS,
            DashboardEventType.ADD_TESTS,
            DashboardEventType.ADD_REPORTS,
            DashboardEventType.TEST_LOAD_FINISHED,
        ]
        assert len(events[2]["reports"]) == 2
        # the page for a test also gets its observations
        events = read_websocket(port, nodeid=nodeid, until=loaded)
        assert [DashboardEventType(event["type"]) for event in events] == [
            DashboardEventType.ADD_TESTS,
            DashboardEventType.ADD_REPORTS,
            DashboardEventType.ADD_OBSERVATIONS,
            DashboardEventType.ADD_OBSERVATIONS,
            DashboardEventType.TEST_LOAD_FINISHED,
        ]
        assert [len(event["observations"]) for event in events[2:4]] == [1, 1]
        assert read_websocket(port, nodeid="unknown", until=loaded) == []
        # each client is forgotten when it disconnects
        wait_for(lambda: not websockets, interval=0.01)

    serve(dash, client=client)


@pytest.mark.parametrize(
    "stabilities, expected",
    [
        ([], None),
        ([None] * 20, None),
        ([Stability.STABLE, Stability.UNSTABLE] * 9 + [None] * 20, None),
        ([Stability.STABLE] * 19 + [Stability.UNSTABLE], 1),
        ([Stability.STABLE, Stability.UNSTABLE] * 10 + [None], 0.5),
    ],
)
def test_stability(stabilities, expected):
    test = Test(
        database_key="",
        nodeid="",
        rolling_observations=[
            dataclasses.replace(OBSERVATION, stability=stability)
            for stability in stabilities
        ],
        corpus_observations={},
        failures={},
        fatal_failure=None,
        reports_by_worker={},
    )
    assert test.stability == expected


def test_samples_the_middle_of_long_lists_of_reports():
    reports = {"long": list(range(100)), "short": list(range(20))}
    sampled = _sample_reports(reports, soft_limit=10)
    assert sampled["short"] == reports["short"]
    assert sampled["long"][:10] == reports["long"][:10]
    assert sampled["long"][-10:] == reports["long"][-10:]
    assert sampled["long"] == sorted(set(sampled["long"]))
    assert 20 < len(sampled["long"]) < 40


def test_start_dashboard_process(dash, monkeypatch, tmp_path, capsys):
    path = write_test_for_this_process(tmp_path)
    served = []

    async def run_dashboard(port, host):
        served.append((port, host))

    monkeypatch.setattr(dashboard, "run_dashboard", run_dashboard)
    monkeypatch.setattr(dashboard, "start_patching_thread", lambda: None)

    dashboard.start_dashboard_process(0, pytest_args=[str(path)], print_status=True)
    ((port, host),) = served
    assert host == "localhost"
    assert f"http://localhost:{port}/" in capsys.readouterr().out
    (target,) = state.COLLECTION_RESULT.fuzz_targets
    assert target.nodeid.endswith("::test_a")
    assert state.db is not dash.db

    dashboard.start_dashboard_process(port, pytest_args=[str(path)], host="0.0.0.0")
    assert served[1:] == [(port, "0.0.0.0")]


class StopWorker(Exception):
    pass


class ScriptedQueue:
    """Does each of these things in turn when the patching thread asks for work."""

    def __init__(self, *steps):
        self.steps = list(steps)

    def get(self, timeout):
        step = self.steps.pop(0)
        if isinstance(step, tuple):
            return step
        raise step

    def task_done(self):
        pass


def test_patching_worker(no_patches, monkeypatch, tmp_path):
    path = write_test_for_this_process(tmp_path)
    (target,) = collect_tests([str(path)]).fuzz_targets
    items = []
    monkeypatch.setattr(patching, "_queue", SimpleNamespace(put=items.append))
    for n in ["not valid syntax", 12345, 678]:
        patching.add_patch(
            test_function=target.wrapped_test,
            nodeid=target.nodeid,
            observation=dataclasses.replace(
                OBSERVATION, representation=f"test_a(n={n})"
            ),
            observation_type="covering",
        )
    assert target.nodeid not in patching.available_patches()

    computed = []

    def get_patch_for(function, examples, **kwargs):
        computed.append([example for example, _via in examples])
        return real_get_patch_for(function, examples, **kwargs)

    real_get_patch_for = patching.get_patch_for
    monkeypatch.setattr(patching, "get_patch_for", get_patch_for)
    queue = ScriptedQueue(Empty, *items, StopWorker)
    monkeypatch.setattr(patching, "_queue", queue)
    with pytest.raises(StopWorker):
        patching._worker()
    # in the background, we stop at the first example which makes a patch
    assert computed == [["test_a(n=not valid syntax)"], ["test_a(n=12345)"]]
    assert patching.available_patches() == {target.nodeid: ["covering"]}

    for _ in range(2):
        patch = patching.make_patch("covering", target.nodeid)
        assert "+@example(n=12345)" in patch
        assert "+@example(n=678)" in patch
    # and we compute the whole patch once, when we're asked for it
    assert len(computed) == 3


PATCHES_CODE = """
import pytest
from hypothesis import example, given, strategies as st

@given(st.integers())
@example(n=1).via("covering example")
@example(n=2).via("discovered failure")
def test_a(n):
    pass

@pytest.mark.parametrize("p", [1, 2])
@given(n=st.integers())
@example(n=8).via("covering example")
def test_b(n, p):
    pass

@given(st.integers())
@example(n=9).via("covering example")
def test_c(n):
    pass
"""


@pytest.fixture
def add_examples(no_patches, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    path = write_test_for_this_process(tmp_path, PATCHES_CODE)
    targets = [
        SimpleNamespace(
            nodeid=target.nodeid.split("::")[-1],
            test_fn=target.test_fn,
            wrapped_test=target.wrapped_test,
        )
        for target in collect_tests([str(path)]).fuzz_targets
    ]
    monkeypatch.setattr(state, "COLLECTION_RESULT", CollectionResult(targets, {}))

    def add(name, observation_type, *representations, reason="reason"):
        for representation in representations:
            observation = dataclasses.replace(
                OBSERVATION, representation=representation, status_reason=reason
            )
            state._add_patch(name, observation, observation_type)
        patching.check_pending_patches()

    return add


def changes(patch):
    _, *lines = patch.partition("@@")[2].splitlines()
    return [line for line in lines if line.startswith(("+", "-"))]


def git_apply(patch):
    subprocess.run(["git", "apply"], input=patch.encode(), check=True)


def test_combined_patches(add_examples, tmp_path):
    assert patching.make_patch("all") is None

    add_examples("test_a", "covering", "test_a(n=4)")
    add_examples("test_a", "failing", "test_a(n=5)")
    # not valid syntax, so there's no patch
    add_examples("test_b[1]", "failing", "test_b(\n    p=1,\n    n=<object>,\n)")
    add_examples("test_b[1]", "covering", "test_b(\n    p=1,\n    n=6,\n)")
    add_examples(
        "test_b[2]",
        "covering",
        "test_b(\n    p=2,\n    n=7,\n)",
        "test_b(\n    p=2,\n    n=6,\n)",
    )
    # already in the source, so there's nothing to change
    add_examples("test_c", "covering", "test_c(n=9)")
    assert patching.make_patch("covering", "test_c") is None
    assert patching.available_patches() == {
        "test_a": ["failing", "covering"],
        "test_b[1]": ["covering"],
        "test_b[2]": ["covering"],
    }

    a_failing = '+@example(n=5).via("discovered failure")'
    a_covering = [
        '-@example(n=1).via("covering example")',
        '+@example(n=4).via("covering example")',
    ]
    b_covering = [
        '-@example(n=8).via("covering example")',
        '+@example(n=6).via("covering example")',
        '+@example(n=7).via("covering example")',
    ]
    assert changes(patching.make_patch("failing")) == [a_failing]
    assert changes(patching.make_patch("covering")) == [*a_covering, *b_covering]
    assert changes(patching.make_patch("all", "test_a")) == [
        a_covering[0],
        a_failing,
        a_covering[1],
    ]
    # @example applies to every parameter, so the patch has the examples for each
    assert changes(patching.make_patch("all", "test_b[1]")) == b_covering

    git_apply(patching.make_patch("all"))
    (path,) = tmp_path.glob("test_*.py")
    assert (
        path.read_text(encoding="utf-8")
        == PATCHES_CODE.replace(
            """@example(n=1).via("covering example")
@example(n=2).via("discovered failure")
""",
            """@example(n=2).via("discovered failure")
@example(n=5).via("discovered failure")
@example(n=4).via("covering example")
""",
        ).replace(
            """@example(n=8).via("covering example")
""",
            """@example(n=6).via("covering example")
@example(n=7).via("covering example")
""",
        )
    )


def test_combined_patch_only_recomputes_what_changed(add_examples, monkeypatch):
    computed = []

    def get_patch_for(function, examples, **kwargs):
        computed.append(function.__name__)
        return real_get_patch_for(function, examples, **kwargs)

    add_examples("test_a", "covering", "test_a(n=4)")
    add_examples("test_b[1]", "covering", "test_b(\n    p=1,\n    n=6,\n)")
    real_get_patch_for = patching.get_patch_for
    monkeypatch.setattr(patching, "get_patch_for", get_patch_for)

    patching.make_patch("covering", "test_a")
    patching.make_patch("covering")
    assert computed == ["test_a", "test_b"]
    add_examples("test_a", "covering", "test_a(n=5)")
    assert "@example(n=5)" in patching.make_patch("covering")
    assert computed == ["test_a", "test_b", "test_a"]


def test_patches_after_the_source_changes(add_examples, tmp_path):
    add_examples("test_a", "failing", "test_a(n=5)")
    add_examples("test_a", "covering", "test_a(n=4)")
    add_examples("test_c", "covering", "test_c(n=6)")
    failing = patching.make_patch("failing")
    covering = changes(patching.make_patch("covering"))
    assert len(covering) == 4

    git_apply(failing)
    # we don't add the same example again
    assert patching.make_patch("failing") is None
    assert changes(patching.make_patch("covering")) == covering

    # enough lines that each test is now where another used to be
    (path,) = tmp_path.glob("test_*.py")
    code = path.read_text(encoding="utf-8")
    path.write_text("# comment\n" * 12 + code, encoding="utf-8")
    assert changes(patching.make_patch("covering")) == covering
    git_apply(patching.make_patch("covering"))
    assert patching.make_patch("all") is None

    path.unlink()
    assert patching.make_patch("covering") is None


def test_keeps_covering_examples_if_we_cannot_replace_them_all(add_examples):
    add_examples("test_a", "covering", "test_a(n=4)", "test_a(n=<object>)")
    assert changes(patching.make_patch("covering")) == [
        '+@example(n=4).via("covering example")'
    ]


def test_patch_has_only_the_latest_example_of_each_failure(add_examples):
    add_examples("test_a", "failing", "test_a(n=999)", "test_a(n=5)", reason="x")
    add_examples("test_a", "failing", "test_a(n=6)", reason="y")
    assert changes(patching.make_patch("failing")) == [
        '+@example(n=5).via("discovered failure")',
        '+@example(n=6).via("discovered failure")',
    ]
    patching.discard_examples("test_a", "failing", keep={"y"})
    assert changes(patching.make_patch("failing")) == [
        '+@example(n=6).via("discovered failure")'
    ]
    assert patching.available_patches() == {"test_a": ["failing"]}
    patching.discard_examples("test_a", "failing", keep=set())
    assert patching.available_patches() == {}
    assert patching.make_patch("failing") is None


def test_patch_forgets_evicted_covering_examples(add_examples):
    # these share a function, and so a patch
    add_examples("test_b[1]", "covering", "test_b(p=1, n=5)", "test_b(p=1, n=6)")
    add_examples("test_b[2]", "covering", "test_b(p=1, n=5)")

    patching.discard_examples("test_b[1]", "covering", keep=set())
    assert patching.available_patches() == {"test_b[2]": ["covering"]}
    assert changes(patching.make_patch("covering")) == [
        '-@example(n=8).via("covering example")',
        '+@example(p=1, n=5).via("covering example")',
    ]
    patching.discard_examples("test_b[2]", "covering", keep=set())
    assert patching.make_patch("covering") is None


def test_no_patch_for_skipped_tests(add_examples):
    add_examples("test_a", "failing", "test_a(n=5)", reason="Skipped at test.py:1")
    assert patching.available_patches() == {}
    assert patching.make_patch("failing") is None


def test_combined_patch_skips_files_outside_the_working_directory(
    add_examples, monkeypatch, tmp_path
):
    add_examples("test_a", "failing", "test_a(n=5)")
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert patching.make_patch("failing") is None
    assert patching.make_patch("failing", "test_a") is not None


def test_start_patching_thread(monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(patching, "_worker", started.set)
    monkeypatch.setattr(patching, "_thread", None)
    patching.start_patching_thread()
    assert started.wait(WAIT)
    patching._thread.join()


def test_finds_events_it_missed(dash):
    dash.load()
    db, key = dash.db, dash.key
    test = state.TESTS[dash.nodeid]
    assert state.missed_events(test) == []

    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    failure = dataclasses.replace(
        observation, status=ObservationStatus.FAILED, status_reason="reason"
    )
    db.reports.save(key, report)
    db.rolling_observations.save(key, observation, discard_over=10)
    db.corpus.save(key, (1,))
    db.corpus_observations.save(key, (1,), observation)
    db.failures(state=FailureState.UNSHRUNK).save(key, (2,), failure)
    db.fatal_failures.save(key, FatalFailure(dash.nodeid, "traceback"))

    missed = state.missed_events(test)
    assert len(missed) == 5
    assert all(
        state.dashboard_event(state.TESTS[dash.nodeid], event) is not None
        for event in missed
    )
    assert len(test.linear_reports) == 1
    assert test.rolling_observations == test.all_corpus_observations == [observation]
    assert test.failures == {"reason": (FailureState.UNSHRUNK, failure)}
    assert test.fatal_failure is not None
    assert state.missed_events(test) == []

    # and what was deleted, or changed
    replacement = dataclasses.replace(observation, representation="replacement")
    db.corpus_observations.save(key, (1,), replacement)
    for event in state.missed_events(test):
        state.dashboard_event(state.TESTS[dash.nodeid], event)
    assert test.all_corpus_observations == [replacement]
    db.corpus.delete(key, (1,))
    db.corpus_observations.delete(key, (1,), replacement)
    # we know exactly what was evicted, so handling this doesn't read the database
    assert [event.value for event in state.missed_events(test)] == [replacement]
    for event in state.missed_events(test):
        state.dashboard_event(state.TESTS[dash.nodeid], event)
    assert test.all_corpus_observations == []
    db.fatal_failures.delete(key)
    db.failures(state=FailureState.SHRUNK).save(key, (2,), failure)
    db.failures(state=FailureState.UNSHRUNK).delete(key, (2,))
    for event in state.missed_events(test):
        state.dashboard_event(state.TESTS[dash.nodeid], event)
    assert test.failures == {"reason": (FailureState.SHRUNK, failure)}
    assert test.fatal_failure is None
    db.failures(state=FailureState.SHRUNK).delete(key, (2,))
    for event in state.missed_events(test):
        state.dashboard_event(state.TESTS[dash.nodeid], event)
    assert test.failures == {}
    assert state.missed_events(test) == []


def test_ignores_events_for_what_it_already_has(dash):
    dash.load()
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    for key, value in [
        (DatabaseEventKey.REPORT, report),
        (DatabaseEventKey.ROLLING_OBSERVATION, observation),
        (DatabaseEventKey.CORPUS_OBSERVATION, observation),
    ]:
        event = save(key, value, database_key=dash.key)
        assert state.dashboard_event(state.TESTS[dash.nodeid], event) is not None
        assert state.dashboard_event(state.TESTS[dash.nodeid], event) is None
    # which was the corpus observation, that we can also only remove once
    event = dataclasses.replace(event, type="delete")
    assert state.dashboard_event(state.TESTS[dash.nodeid], event) is not None
    assert state.dashboard_event(state.TESTS[dash.nodeid], event) is None
    # another report from the same moment is not the same report
    later = dataclasses.replace(report, timestamp=report.timestamp + 1)
    event = save(DatabaseEventKey.REPORT, later, database_key=dash.key)
    assert state.dashboard_event(state.TESTS[dash.nodeid], event) is not None


def test_dashboard_finds_what_was_saved_while_loading(dash, monkeypatch):
    overview, page = Recorder(), Recorder()
    websockets.add(websocket.OverviewWebsocket(overview))
    websockets.add(websocket.TestWebsocket(page, dash.nodeid))
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)

    def save_after(name, save):
        load = getattr(state, name)

        def load_then_save(fuzz_target):
            result = load(fuzz_target)
            save()
            return result

        monkeypatch.setattr(state, name, load_then_save)

    def save_all():
        dash.db.reports.save(dash.key, report)
        dash.db.rolling_observations.save(dash.key, observation, discard_over=10)

    def save_covering():
        dash.db.corpus.save(dash.key, (1,))
        dash.db.corpus_observations.save(dash.key, (1,), observation)

    save_after("load_test", save_all)
    save_after("load_observations", save_covering)
    serve(dash, client=lambda port: None)
    test = state.TESTS[dash.nodeid]
    assert len(test.linear_reports) == 1
    assert test.rolling_observations == [observation]
    assert test.all_corpus_observations == [observation]
    assert not state._DEFERRED

    # and nobody has been sent anything twice
    for recorder in [overview, page]:
        reports = [r for e in recorder.sent for r in e.get("reports", [])]
        assert len(reports) == 1
    assert [len(e["observations"]) for e in page.sent if "observations" in e] == [1, 1]


def test_survives_an_error_from_what_changed_while_loading(dash, monkeypatch, capsys):
    event = DatabaseEvent(
        type="delete",
        database_key=dash.key,
        key=DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
        value=None,
    )
    assert state.dashboard_events(event) == []

    def fail(*args, **kwargs):
        raise ConnectionError

    monkeypatch.setattr(state, "discard_examples", fail)
    dash.load()
    assert "ConnectionError" in capsys.readouterr().err
    assert dash.nodeid in state.OBSERVATIONS_LOADED


def test_loads_what_is_most_useful_first(dash, monkeypatch):
    targets = [
        SimpleNamespace(
            nodeid=f"test_{i}",
            database_key=(key := bytes([i]) * DatabaseEvent.DATABASE_KEY_LENGTH),
            database_key_str=convert_db_key(key, to="str"),
        )
        for i in range(4)
    ]
    monkeypatch.setattr(state, "COLLECTION_RESULT", CollectionResult(targets, {}))
    for i in [1, 2]:
        dash.db.progress.save(
            targets[i].database_key,
            dataclasses.replace(PROGRESS, timestamp=float(i)),
            replaces=None,
        )
    ordered = state.loading_order()
    assert [t.nodeid for t in ordered] == ["test_2", "test_1", "test_0", "test_3"]

    loaded = []
    for name in ["load_test", "load_observations"]:

        def load(target, *, name=name, load=getattr(state, name)):
            loaded.append((name, target.nodeid))
            if len(loaded) == 2:
                # someone opens the page for this test
                websockets.add(websocket.TestWebsocket(Recorder(), "test_3"))
            return load(target)

        monkeypatch.setattr(state, name, load)
    trio.run(dashboard.Loader(ordered).run)
    assert loaded == [
        ("load_test", "test_2"),
        ("load_test", "test_1"),
        ("load_test", "test_3"),
        ("load_observations", "test_3"),
        ("load_test", "test_0"),
        ("load_observations", "test_2"),
        ("load_observations", "test_1"),
        ("load_observations", "test_0"),
    ]


def test_overview_updates_stability_once_observations_are_loaded(dash):
    observation = dataclasses.replace(
        OBSERVATION, property=dash.nodeid, stability=Stability.STABLE
    )
    for i in range(20):
        dash.db.rolling_observations.save(
            dash.key,
            dataclasses.replace(observation, run_start=float(i)),
            discard_over=300,
        )
    recorder = Recorder()
    websockets.add(websocket.OverviewWebsocket(recorder))
    trio.run(dashboard.Loader(state.loading_order()).run)
    assert recorder.sent[-1]["type"] == DashboardEventType.ADD_REPORTS
    assert recorder.sent[-1]["reports"] == []
    assert recorder.sent[-1]["stability"] == 1


def test_only_sends_missed_events_once(dash, monkeypatch):
    # handle_event might show an event after we find it, but before we send it
    dash.load()
    recorder = Recorder()
    websockets.add(websocket.OverviewWebsocket(recorder))
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    missed_events = state.missed_events

    def find_then_handle(test):
        dash.db.reports.save(dash.key, report)
        (event,) = missed_events(test)
        assert state.dashboard_event(test, event) is not None
        return [event]

    monkeypatch.setattr(state, "missed_events", find_then_handle)
    trio.run(dashboard.refresh, state.TESTS[dash.nodeid])
    assert recorder.sent == []
    assert len(state.TESTS[dash.nodeid].linear_reports) == 1


def test_dashboard_refreshes_without_writing(dash, monkeypatch, capsys):
    """If the database never tells us about anything, we still find out."""
    monkeypatch.setattr(dashboard, "REFRESH_INTERVAL", 0.05)
    recorder = Recorder()
    websockets.add(websocket.OverviewWebsocket(recorder))
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    database = dash.db._db

    def write(*args):
        raise AssertionError("the dashboard is read-only")

    missed_events = state.missed_events
    calls = []

    def missed_events_with_outage(test):
        calls.append(test)
        # If we fail to refresh, we carry on and try again later.
        if len(calls) == 1:
            raise ConnectionError
        return missed_events(test)

    monkeypatch.setattr(state, "missed_events", missed_events_with_outage)

    def client(port):
        wait_for(lambda: len(calls) >= 2, interval=0.01)
        database.clear_listeners()
        dash.db.reports.save(dash.key, report)
        monkeypatch.setattr(database, "save", write)
        monkeypatch.setattr(database, "delete", write)
        wait_for(
            lambda: DashboardEventType.ADD_REPORTS in recorder.types, interval=0.01
        )

    serve(dash, client=client)
    assert len(state.TESTS[dash.nodeid].linear_reports) == 1
    assert "ConnectionError" in capsys.readouterr().err


@pytest.fixture
def shared_key(monkeypatch, dash):
    """Two tests with the same key, because they have identical source code."""
    (target,) = state.COLLECTION_RESULT.fuzz_targets
    other = SimpleNamespace(
        nodeid="other",
        database_key=target.database_key,
        database_key_str=target.database_key_str,
        wrapped_test=target.wrapped_test,
    )
    collected = CollectionResult([target, other], {})
    monkeypatch.setattr(state, "COLLECTION_RESULT", collected)
    return [target, other]


@pytest.mark.parametrize("live", [True, False])
def test_tests_which_share_a_key(dash, shared_key, live):
    def report(nodeid, worker_uuid, elapsed_time):
        return dataclasses.replace(
            REPORT,
            nodeid=nodeid,
            database_key=dash.key_str,
            worker_uuid=worker_uuid,
            elapsed_time=float(elapsed_time),
            timestamp=float(elapsed_time),
        )

    first, second = (target.nodeid for target in shared_key)
    reports = [
        # a single worker which fuzzed several tests, each with its own totals
        report(first, "worker", 1),
        report(second, "worker", 2),
        report("deleted", "worker", 3),
        report(first, "worker", 4),
        # only one test takes over the reports for tests which no longer exist
        report("deleted", "old", 1),
        report("deleted", "old", 2),
        report("also deleted", "old", 3),
    ]
    observation = dataclasses.replace(OBSERVATION, property="deleted")

    def save_all():
        for r in reports:
            dash.db.reports.save(dash.key, r)
        dash.db.rolling_observations.save(dash.key, observation, discard_over=10)

    if not live:
        save_all()
    for target in shared_key:
        state.load_initial_state(target)
    if live:
        for r in reports:
            event = save(DatabaseEventKey.REPORT, r, database_key=dash.key)
            assert len(state.dashboard_events(event)) <= 1
        event = save(
            DatabaseEventKey.ROLLING_OBSERVATION, observation, database_key=dash.key
        )
        events = state.dashboard_events(event)
        assert [e.nodeid for e in events] == [first]
        save_all()

    shown = {
        nodeid: {
            worker: [(r.nodeid, r.elapsed_time) for r in worker_reports]
            for worker, worker_reports in test.reports_by_worker.items()
        }
        for nodeid, test in state.TESTS.items()
    }
    assert shown == {
        first: {
            "worker": [(first, 1), (first, 4)],
            "old": [("deleted", 1), ("deleted", 2)],
        },
        second: {"worker": [(second, 2)]},
    }
    for nodeid, test in state.TESTS.items():
        test._check_invariants()
        assert test.rolling_observations == [observation] * (nodeid == first)
        assert state.missed_events(test) == []


def test_shows_other_tests_if_one_fails_to_load(dash, monkeypatch, capsys):
    report = dataclasses.replace(REPORT, nodeid=dash.nodeid, database_key=dash.key_str)
    dash.db.reports.save(dash.key, report)

    def fail(*args, **kwargs):
        raise ConnectionError

    observation = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    dash.db.rolling_observations.save(dash.key, observation, discard_over=10)
    with monkeypatch.context() as m:
        m.setattr(state, "get_failures", fail)
        m.setattr(dash.db.corpus, "fetch", fail)
        dash.load()
    assert capsys.readouterr().err.count("\nConnectionError") == 2
    test = state.TESTS[dash.nodeid]
    assert test.linear_reports == test.rolling_observations == []
    # and we get another chance when we refresh
    trio.run(dashboard.refresh, test)
    assert len(test.linear_reports) == 1
    assert test.rolling_observations == [observation]


@pytest.mark.parametrize("resumes", [True, False])
def test_stalled_client_does_not_delay_others(resumes):
    class Stalled(Recorder):
        def __init__(self):
            super().__init__()
            self.resume = trio.Event()
            self.closed = False

        async def send_text(self, text):
            await self.resume.wait()
            if not resumes:
                raise RuntimeError("disconnected")
            await super().send_text(text)

        async def close(self):
            self.closed = True

    stalled, recorder = Stalled(), Recorder()
    event = models.TestLoadFinishedEvent(["test"])

    async def main():
        outboxes = [websocket.Outbox(stalled), websocket.Outbox(recorder)]
        clients = [websocket.OverviewWebsocket(outbox) for outbox in outboxes]
        websockets.update(clients)
        async with trio.open_nursery() as nursery:
            for outbox in outboxes:
                nursery.start_soon(outbox.run)
            for _ in range(3):
                await websocket.broadcast_event(event)
                await trio.sleep(1)
            assert len(recorder.sent) == 3
            assert websockets == set(clients)

            # after long enough, we give up on it
            await trio.sleep(websocket.SEND_TIMEOUT)
            await websocket.broadcast_event(event)
            await trio.sleep(1)
            assert len(recorder.sent) == 4
            assert websockets == {clients[1]}

            # and if it ever starts reading again, tell it to reconnect
            stalled.resume.set()
            await trio.sleep(1)
            assert len(stalled.sent) == resumes
            assert stalled.closed == resumes
            nursery.cancel_scope.cancel()

    try:
        trio.run(main, clock=trio.testing.MockClock(autojump_threshold=0))
    finally:
        websockets.clear()


def test_discarding_an_example_which_is_still_in_the_queue(add_examples, monkeypatch):
    check_pending_patches = patching.check_pending_patches

    def discard_then_check():
        patching.discard_examples("test_a", "failing", keep=set())
        check_pending_patches()

    monkeypatch.setattr(patching, "check_pending_patches", discard_then_check)
    add_examples("test_a", "failing", "test_a(n=5)")
    assert patching.available_patches() == {}


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("saved_for", ["second", "elsewhere", "not collected"])
def test_shows_only_what_each_test_found(
    dash, shared_key, monkeypatch, live, saved_for
):
    # There's another test which exists, but no longer has this key since it was edited
    # or skipped. That's not the same as being renamed.
    first, second = shared_key
    elsewhere = SimpleNamespace(nodeid="elsewhere", database_key=OTHER_KEY)
    collected = CollectionResult(
        [elsewhere, first, second], {"not collected": {"status_reason": "skip"}}
    )
    monkeypatch.setattr(state, "COLLECTION_RESULT", collected)
    nodeid = second.nodeid if saved_for == "second" else saved_for

    observation = dataclasses.replace(OBSERVATION, property=nodeid)
    report = dataclasses.replace(REPORT, nodeid=nodeid, database_key=dash.key_str)

    def load():
        for target in shared_key:
            state.load_initial_state(target)

    if live:
        load()
        dash.db._db.add_listener(state.handle_listener_event)
    dash.db.reports.save(dash.key, report)
    dash.db.rolling_observations.save(dash.key, observation, discard_over=10)
    dash.db.corpus.save(dash.key, (1,))
    dash.db.corpus_observations.save(dash.key, (1,), observation)
    dash.db.failures(state=FailureState.SHRUNK).save(dash.key, (2,), observation)
    dash.db.fatal_failures.save(dash.key, FatalFailure(nodeid, "traceback"))
    if not live:
        load()

    for target in shared_key:
        test = state.TESTS[target.nodeid]
        expected = target.nodeid == nodeid
        assert len(test.linear_reports) == expected
        assert len(test.rolling_observations) == expected
        assert len(test.all_corpus_observations) == expected
        assert len(test.failures) == expected
        assert (test.fatal_failure is not None) == expected
        assert state.missed_events(test) == []


def test_shows_the_history_of_other_versions(dash, monkeypatch, capsys):
    keys = [bytes([i]) * DatabaseEvent.DATABASE_KEY_LENGTH for i in range(4)]
    known = KnownKeys(dash.db)
    for i, key in enumerate(keys):
        monkeypatch.setattr(database, "wall_time", lambda i=i: i)
        known.add(dash.nodeid, key)
        for nodeid in [dash.nodeid, "test_b"]:
            report = dataclasses.replace(
                REPORT, nodeid=nodeid, database_key=convert_db_key(key, to="str")
            )
            if i != 2:  # this one was never fuzzed for long enough
                dash.db.reports.save(key, report)
    # we don't show these, because they might have been fixed
    failure = dataclasses.replace(OBSERVATION, property=dash.nodeid)
    dash.db.failures(state=FailureState.SHRUNK).save(keys[-1], (1,), failure)
    dash.load()
    monkeypatch.setattr(state, "MAX_VERSIONS", 2)

    recorder = Recorder()
    client = websocket.TestWebsocket(recorder, dash.nodeid)
    trio.run(client.send_tests, state.TESTS)
    versions = [e for e in recorder.sent if e["type"] == DashboardEventType.ADD_VERSION]
    assert [v["database_key"] for v in versions] == [
        convert_db_key(key, to="str") for key in [keys[3], keys[1]]
    ]
    for version in versions:
        assert version["nodeid"] == dash.nodeid
        (reports,) = version["reports_by_worker"].values()
        assert len(reports) == 1
    # which doesn't affect what we show for the current version
    assert state.TESTS[dash.nodeid].linear_reports == []
    assert state.TESTS[dash.nodeid].failures == {}

    # and that's all that we lose if this goes wrong
    def fail(nodeid):
        raise ConnectionError

    monkeypatch.setattr(state, "other_versions", fail)
    client = websocket.TestWebsocket(recorder, dash.nodeid)
    recorder.sent.clear()
    trio.run(client.send_tests, state.TESTS)
    assert recorder.types[0] is DashboardEventType.ADD_TESTS
    assert DashboardEventType.ADD_VERSION not in recorder.types
    assert "ConnectionError" in capsys.readouterr().err


def test_other_versions_include_history_from_before_a_test_was_renamed(
    dash, shared_key, monkeypatch
):
    first, second = (target.nodeid for target in shared_key)
    known = KnownKeys(dash.db)
    # both of these tests had this key, as did one which has since been renamed
    monkeypatch.setattr(database, "wall_time", iter(range(3)).__next__)
    for nodeid in ["old name", second, first]:
        known.add(nodeid, OTHER_KEY)
        report = dataclasses.replace(
            REPORT,
            nodeid=nodeid,
            worker_uuid=nodeid,
            database_key=convert_db_key(OTHER_KEY, to="str"),
        )
        dash.db.reports.save(OTHER_KEY, report)
    for target in shared_key:
        state.load_initial_state(target)

    def shown(nodeid):
        return [set(v.reports_by_worker) for v in state.other_versions(nodeid)]

    # only one of them can be the renamed test, so we choose the first
    assert shown(second) == [{second, "old name"}]
    assert shown(first) == [{first}]

    # unless there's another test which still has that key
    copy = SimpleNamespace(nodeid="copy", database_key=OTHER_KEY)
    monkeypatch.setattr(
        state, "COLLECTION_RESULT", CollectionResult([*shared_key, copy], {})
    )
    assert shown(second) == [{second}]
