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
import json
import math
import traceback
from typing import Any

import anyio
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from starlette.concurrency import run_in_threadpool
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.models import (
    AddObservationsEvent,
    AddReportsEvent,
    AddTestsEvent,
    AddVersionEvent,
    DashboardEventT,
    DashboardEventType,
    ObservationType,
    RemoveCorpusObservationsEvent,
    SetStatusEvent,
    TestLoadFinishedEvent,
    dashboard_failures,
    dashboard_fatal_failure,
    dashboard_observation,
    dashboard_report,
)
from hypothesis.extra.hypofuzz.dashboard.test import Test
from hypothesis.extra.hypofuzz.database import (
    HypofuzzEncoder,
    Observation,
    ReportWithDiff,
)

# keep in sync with DataProvider.tsx
CLOSE_NOT_FOUND = 4404

# How long in seconds to wait for a client to accept a message, before we give up on it.
SEND_TIMEOUT = 60

websockets: set["HypofuzzWebsocket"] = set()


def _sample_reports(
    reports_by_worker: dict[str, list[ReportWithDiff]], *, soft_limit: int
) -> dict[str, list[ReportWithDiff]]:
    keep_start = 10
    keep_end = 10
    # Sample reports up to a soft limit of ``soft_limit`` reports.
    #
    # We keep the first and last 10 reports from each worker (which does not
    # count against ``soft_limit``), and fill in with ``soft_limit`` reports
    # sampled evenly across workers.
    #
    # An ideal algorithm would also:
    # * prefer keeping reports with new behaviors, which we expect to be less
    #   common than reports with new fingerprints.
    # * sample more tightly earlier on and less tightly later on. This improves
    #   log x axis graphs, which show more early intervals than late intervals.
    #   (but we probably don't want to do a full log sampling, which would make
    #   the linear graph look worse in comparison. Something in between log and
    #   linear).
    count_reports = sum(len(reports) for reports in reports_by_worker.values())
    by_worker = {}
    for worker_uuid, reports in reports_by_worker.items():
        if len(reports) <= keep_start + keep_end:
            by_worker[worker_uuid] = reports
            continue

        worker_step = (count_reports // soft_limit) + 1
        by_worker[worker_uuid] = (
            reports[:keep_start]
            + reports[keep_start:-keep_end:worker_step]
            + reports[-keep_end:]
        )
    return by_worker


class Outbox:
    """Sends messages to a client from a separate task, so that a client which has
    stopped reading, such as a suspended laptop, doesn't delay the others."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self._sending_since: float | None = None
        self._send: MemoryObjectSendStream[str]
        self._receive: MemoryObjectReceiveStream[str]
        self._send, self._receive = anyio.create_memory_object_stream(math.inf)

    async def send_text(self, text: str) -> None:
        if (
            self._sending_since is not None
            and anyio.current_time() - self._sending_since > SEND_TIMEOUT
        ):
            # Don't use any more memory for this client. If it starts reading again,
            # we close the connection so that it reconnects and gets the latest state.
            self._send.close()
            while self._receive.statistics().current_buffer_used:
                self._receive.receive_nowait()
        # raises an exception if closed
        await self._send.send(text)

    async def run(self) -> None:
        async with self._send, self._receive:
            async for text in self._receive:
                self._sending_since = anyio.current_time()
                try:
                    await self.websocket.send_text(text)
                except Exception:
                    # The client went away before we noticed. How we're told depends
                    # on the server and its version, and it's no reason to stop.
                    return
                self._sending_since = None
            # we gave up on this client, but it's reading again
            with contextlib.suppress(Exception):
                await self.websocket.close()


class HypofuzzWebsocket:
    def __init__(self, websocket: WebSocket | Outbox) -> None:
        self.websocket = websocket

    async def send_json(self, data: Any) -> None:
        text = json.dumps(data, cls=HypofuzzEncoder)
        try:
            await self.websocket.send_text(text)
        except Exception:
            # the client went away, or we gave up on it
            websockets.discard(self)

    async def send_event(self, event: DashboardEventT) -> None:
        data = {
            "type": event.type.value,
            **{
                field.name: getattr(event, field.name)
                for field in dataclasses.fields(event)
            },
        }
        await self.send_json(data)

    async def send_tests(self, tests: dict[str, Test]) -> None:
        raise NotImplementedError

    async def send_observations(self, test: Test) -> None:
        """Called once we've loaded the observations of a test, after send_tests."""
        raise NotImplementedError

    async def on_event(self, event: DashboardEventT) -> None:
        raise NotImplementedError


class OverviewWebsocket(HypofuzzWebsocket):
    async def send_tests(self, tests: dict[str, Test]) -> None:
        assert state.COLLECTION_RESULT is not None

        event = SetStatusEvent(
            count_tests=len(state.COLLECTION_RESULT.fuzz_targets),
            count_tests_loaded=len(state.TESTS),
        )
        await self.send_event(event)

        # we start by sending all tests, which is the most important
        # thing for the user to see first.
        event = AddTestsEvent(
            tests=[
                {
                    "database_key": test.database_key,
                    "nodeid": test.nodeid,
                    "failures": dashboard_failures(test.failures),
                    "fatal_failure": (
                        None
                        if test.fatal_failure is None
                        else dashboard_fatal_failure(test.fatal_failure)
                    ),
                }
                for test in tests.copy().values()
            ],
        )
        await self.send_event(event)

        # then we send the reports for each test.
        for test in tests.copy().values():
            # limit for performance
            reports_by_worker = _sample_reports(test.reports_by_worker, soft_limit=1000)
            for worker_uuid, reports in reports_by_worker.items():
                report_event = AddReportsEvent(
                    nodeid=test.nodeid,
                    worker_uuid=worker_uuid,
                    reports=[dashboard_report(report) for report in reports],
                    stability=test.stability,
                )
                await self.send_event(report_event)

            await broadcast_event(TestLoadFinishedEvent(nodeids=[test.nodeid]))

    async def send_observations(self, test: Test) -> None:
        # we only show what they say about the stability of the test
        if test.stability is not None:
            await self.send_event(
                AddReportsEvent(
                    nodeid=test.nodeid,
                    worker_uuid="",
                    reports=[],
                    stability=test.stability,
                )
            )

    async def on_event(self, event: DashboardEventT) -> None:
        # skip observations to the websocket page
        if event.type in [
            DashboardEventType.ADD_OBSERVATIONS,
            DashboardEventType.REMOVE_CORPUS_OBSERVATIONS,
        ]:
            return
        await self.send_event(event)


class TestWebsocket(HypofuzzWebsocket):
    def __init__(self, websocket: WebSocket | Outbox, nodeid: str) -> None:
        super().__init__(websocket)
        self.nodeid = nodeid
        self._sent_test = False
        # the types of observation which we've sent, or started to
        self._sent_observations: set[ObservationType] = set()

    async def send_tests(self, tests: dict[str, Test]) -> None:
        # We might connect while this test is loading, and then be asked to send it both
        # by websocket_route and once it has loaded. The client would show it twice.
        if self.nodeid not in tests or self._sent_test:
            return
        self._sent_test = True
        test = tests[self.nodeid]
        # send the test first
        test_data = AddTestsEvent(
            tests=[
                {
                    "database_key": test.database_key,
                    "nodeid": test.nodeid,
                    "failures": dashboard_failures(test.failures),
                    "fatal_failure": (
                        None
                        if test.fatal_failure is None
                        else dashboard_fatal_failure(test.fatal_failure)
                    ),
                }
            ],
        )
        await self.send_event(test_data)

        # then its reports. Note we still downsample reports_by_worker, but with
        # a higher limit than the overview page.
        reports_by_worker = _sample_reports(test.reports_by_worker, soft_limit=5_000)
        for worker_uuid, reports in reports_by_worker.items():
            report_event = AddReportsEvent(
                nodeid=test.nodeid,
                worker_uuid=worker_uuid,
                reports=[dashboard_report(report) for report in reports],
                stability=test.stability,
            )
            await self.send_event(report_event)

        # then its observations, or if we're still loading them then we'll be asked to
        # send them later.
        if self.nodeid in state.OBSERVATIONS_LOADED:
            await self._send_all_observations(test)

        await broadcast_event(TestLoadFinishedEvent(nodeids=[self.nodeid]))
        # This is less important, and we have to load it first
        await self._send_other_versions()

    async def send_observations(self, test: Test) -> None:
        if test.nodeid != self.nodeid or not self._sent_test or self._sent_observations:
            return
        await self._send_all_observations(test)
        # this also depends on them
        await self.send_event(
            AddReportsEvent(
                nodeid=self.nodeid, worker_uuid="", reports=[], stability=test.stability
            )
        )

    async def _send_all_observations(self, test: Test) -> None:
        await self._send_observations("rolling", test.rolling_observations)
        # look this up only once we've sent the last one, since it might have changed
        await self._send_observations("corpus", test.all_corpus_observations)

    async def _send_other_versions(self) -> None:
        try:
            if state.USE_THREADS:
                versions = await run_in_threadpool(state.other_versions, self.nodeid)
            else:
                versions = state.other_versions(self.nodeid)
        except Exception:
            # we can still show the current version
            traceback.print_exc()
            return
        for version in versions:
            sampled = _sample_reports(version.reports_by_worker, soft_limit=1000)
            await self.send_event(
                AddVersionEvent(
                    nodeid=self.nodeid,
                    database_key=version.database_key,
                    reports_by_worker={
                        worker_uuid: [dashboard_report(report) for report in reports]
                        for worker_uuid, reports in sampled.items()
                    },
                )
            )

    async def _send_observations(
        self, observation_type: ObservationType, observations: list[Observation]
    ) -> None:
        self._sent_observations.add(observation_type)
        await self.send_event(
            AddObservationsEvent(
                nodeid=self.nodeid,
                observation_type=observation_type,
                observations=[dashboard_observation(obs) for obs in observations],
            )
        )

    async def on_event(self, event: DashboardEventT) -> None:
        # we only send these events for test websockets
        if event.type not in [
            DashboardEventType.ADD_REPORTS,
            DashboardEventType.ADD_OBSERVATIONS,
            DashboardEventType.REMOVE_CORPUS_OBSERVATIONS,
            DashboardEventType.ADD_FAILURES,
            DashboardEventType.SET_FAILURES,
            DashboardEventType.SET_FATAL_FAILURE,
            DashboardEventType.TEST_LOAD_FINISHED,
        ]:
            return

        # only broadcast events related to this nodeid
        if isinstance(event, TestLoadFinishedEvent):
            if self.nodeid not in event.nodeids:
                return
        else:
            assert hasattr(event, "nodeid")
            if event.nodeid != self.nodeid:
                return

        # send_tests will include these changes when it gets to these observations
        if isinstance(event, AddObservationsEvent):
            if event.observation_type not in self._sent_observations:
                return
        elif isinstance(event, RemoveCorpusObservationsEvent):
            if "corpus" not in self._sent_observations:
                return

        await self.send_event(event)


async def broadcast_event(event: DashboardEventT) -> None:
    # avoid error on websocket disconnecting during iteration
    for websocket in websockets.copy():
        await websocket.on_event(event)


async def websocket_route(websocket: WebSocket) -> None:
    assert state.db is not None
    assert state.COLLECTION_RESULT is not None

    nodeid = websocket.query_params.get("nodeid")
    if nodeid is not None and not any(
        target.nodeid == nodeid for target in state.COLLECTION_RESULT.fuzz_targets
    ):
        # requesting a test page that doesn't exist. Tell the client not to retry,
        # which it can only see if we accept the connection first.
        await websocket.accept()
        await websocket.close(code=CLOSE_NOT_FOUND)
        return

    outbox = Outbox(websocket)
    hypofuzz_websocket: HypofuzzWebsocket = (
        TestWebsocket(outbox, nodeid)
        if nodeid is not None
        else OverviewWebsocket(outbox)
    )
    await websocket.accept()
    websockets.add(hypofuzz_websocket)

    try:
        async with anyio.create_task_group() as task_group:
            task_group.start_soon(outbox.run)
            await hypofuzz_websocket.send_tests(state.TESTS)
            try:
                while True:
                    await websocket.receive_json()
            except WebSocketDisconnect:
                task_group.cancel_scope.cancel()
    finally:
        websockets.discard(hypofuzz_websocket)


websocket_routes = [WebSocketRoute("/ws", websocket_route)]
