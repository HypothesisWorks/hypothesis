# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Runs a fuzz worker and the dashboard's state together in a single thread.

``hypothesis fuzz`` uses a process per worker, and another for the dashboard,
which serves the frontend over a websocket. That's not possible everywhere.
In a browser, under Pyodide, there are no processes, threads, or sockets.

Here the caller decides when to fuzz, by calling ``step``, and receives the
messages for the frontend through a callback.
"""

import json
from collections.abc import Callable, Coroutine, Sequence
from typing import Any

from hypothesis import settings
from hypothesis.database import ListenerEventT
from hypothesis.extra.hypofuzz import detection
from hypothesis.extra.hypofuzz.collection import collect_tests
from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.patching import (
    PATCHES,
    compute_pending_patches,
    covering_patch,
    failing_patch,
)
from hypothesis.extra.hypofuzz.dashboard.websocket import (
    HypofuzzWebsocket,
    OverviewWebsocket,
    TestWebsocket,
    broadcast_event,
    websockets,
)
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase, HypofuzzEncoder
from hypothesis.extra.hypofuzz.hypofuzz import FuzzWorker


def _run(coroutine: Coroutine[Any, Any, None]) -> None:
    # Our websocket classes are async for the benefit of real websockets, but
    # nothing they await here ever suspends, so there's no need for an event loop.
    try:
        coroutine.send(None)
    except StopIteration:
        return
    raise RuntimeError(f"{coroutine!r} suspended")  # pragma: no cover


class InProcessFuzzer:
    def __init__(
        self, pytest_args: Sequence[str], *, send: Callable[[str], None]
    ) -> None:
        self.pytest_args = pytest_args
        # called with each message for the frontend, as the dashboard's
        # websocket would send it.
        self._send = send
        self.worker: FuzzWorker | None = None

    def start(self) -> None:
        detection._in_hypofuzz_run = True
        collected = collect_tests(self.pytest_args)
        database = settings().database
        assert database is not None

        state.COLLECTION_RESULT = collected
        state.db = HypofuzzDatabase(database)
        for target in collected.fuzz_targets:
            state.load_initial_state(target)
            state.LOADING_STATE[target.database_key] = True
        database.add_listener(self._on_event)

        self.worker = FuzzWorker(
            pytest_args=self.pytest_args,
            shared_state={
                "hub_state": {"nodeids": [t.nodeid for t in collected.fuzz_targets]},
                "worker_state": {"nodeids": {}},
            },
        )
        self.worker.setup(collected=collected)

    def step(self, *, budget: float = 0.1) -> None:
        """Fuzz for roughly ``budget`` seconds.

        This can take much longer when a single input is slow, or when it finds
        a failure and shrinks it.
        """
        assert self.worker is not None
        self.worker.step(budget=budget)

    def connect(self, nodeid: str | None = None) -> None:
        """Start sending the messages for the overview page, or for the page
        of the test ``nodeid``, in place of whichever page came before."""
        websockets.clear()
        if nodeid is not None and nodeid not in state.TESTS:
            return

        websocket: HypofuzzWebsocket = (
            OverviewWebsocket(self) if nodeid is None else TestWebsocket(self, nodeid)
        )
        websockets.add(websocket)
        _run(websocket.send_tests(state.TESTS))

    def api(self, endpoint: str) -> str:
        """The json which the dashboard would serve at ``/api/{endpoint}``."""
        compute_pending_patches()
        prefix, _, nodeid = endpoint.partition("/")
        response: Any
        if prefix == "patches":
            response = {
                "failing": failing_patch(nodeid),
                "covering": covering_patch(nodeid),
            }
        elif prefix == "available_patches":
            response = [
                nodeid
                for nodeid, patches in PATCHES.items()
                if patches["failing"] or patches["covering"]
            ]
        elif prefix == "collection_status":
            response = state.collection_status()
        else:
            raise ValueError(f"unknown api endpoint {endpoint!r}")
        return json.dumps(response, cls=HypofuzzEncoder)

    async def send_text(self, data: str) -> None:
        self._send(data)

    def _on_event(self, listener_event: ListenerEventT) -> None:
        event = state.handle_listener_event(listener_event)
        if event is not None:
            _run(broadcast_event(event))
