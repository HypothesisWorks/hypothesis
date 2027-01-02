# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Live web dashboard for a fuzzing run."""

import math
import socket
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import trio
from hypercorn.config import Config
from hypercorn.trio import serve
from starlette.applications import Starlette
from starlette.responses import FileResponse, PlainTextResponse
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles
from trio import MemoryReceiveChannel

from hypothesis.database import ListenerEventT
from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.api import api_routes
from hypothesis.extra.hypofuzz.dashboard.patching import start_patching_thread
from hypothesis.extra.hypofuzz.dashboard.test import Test
from hypothesis.extra.hypofuzz.dashboard.websocket import (
    broadcast_event,
    websocket_routes,
    websockets,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.utils import perf_counter

# How often in seconds to look in the database for changes to each test which we
# weren't told about.
REFRESH_INTERVAL = 5 * 60


async def serve_app(app: Any, host: str, port: int) -> None:
    config = Config()
    config.bind = [f"{host}:{port}"]
    # disable the dashboard url print. We already print it ourselves in a better
    # way
    config.loglevel = "warning"
    await serve(app, config)


async def handle_event(receive_channel: MemoryReceiveChannel[ListenerEventT]) -> None:
    async for listener_event in receive_channel:
        try:
            events = state.handle_listener_event(listener_event)
        except Exception:
            # This might read from the database. If that fails, we'll find whatever
            # we missed when we next refresh.
            traceback.print_exc()
            continue
        for event in events:
            await broadcast_event(event)


class Loader:
    """Loads every test from the database, starting with what someone is looking at.

    We only load one thing at a time. This spends most of its time running Python code,
    rather than waiting for the database, so using more threads is much slower: they'd
    compete for the GIL with each other, and with the one serving the dashboard.
    """

    def __init__(self, fuzz_targets: Sequence[FuzzTarget]) -> None:
        # in the order that we'll load them
        self._tests = {target.nodeid: target for target in fuzz_targets}
        self._observations = dict(self._tests)

    async def run(self) -> None:
        while self._tests or self._observations:
            for websocket in websockets:
                nodeid = getattr(websocket, "nodeid", None)
                if nodeid in self._observations:
                    break
            else:
                nodeid = next(iter(self._tests or self._observations))

            if nodeid in self._tests:
                await self._load_test(self._tests.pop(nodeid))
            else:
                await self._load_observations(self._observations.pop(nodeid))

    async def _load_test(self, target: FuzzTarget) -> None:
        test = await trio.to_thread.run_sync(state.load_test, target)
        state.set_test(test)
        for websocket in websockets.copy():
            # TODO: make this more granular? So we send incremental batches
            # of reports as they're loaded, etc. Would need trio.from_thread inside
            # state.load_test.
            await websocket.send_tests({test.nodeid: test})

    async def _load_observations(self, target: FuzzTarget) -> None:
        observations = await trio.to_thread.run_sync(state.load_observations, target)
        state.set_observations(target.nodeid, *observations)
        for websocket in websockets.copy():
            await websocket.send_observations(state.TESTS[target.nodeid])


async def try_refresh(test: Test) -> None:
    try:
        await refresh(test)
    except Exception:
        # the database might be back by the next time we try
        traceback.print_exc()


async def refresh(test: Test) -> None:
    for db_event in await trio.to_thread.run_sync(state.missed_events, test):
        event = state.dashboard_event(test, db_event)
        if event is not None:
            await broadcast_event(event)


async def load_and_refresh() -> None:
    targets = await trio.to_thread.run_sync(state.loading_order)
    await Loader(targets).run()
    while True:
        await trio.sleep(REFRESH_INTERVAL)
        for target in targets:
            start = perf_counter()
            await try_refresh(state.TESTS[target.nodeid])
            # so that we spend most of our time on serving the dashboard
            await trio.sleep(10 * (perf_counter() - start))


async def run_dashboard(port: int, host: str) -> None:
    assert state.COLLECTION_RESULT is not None
    assert state.db is not None

    send_channel, receive_channel = trio.open_memory_channel[ListenerEventT](math.inf)
    trio_token = trio.lowlevel.current_trio_token()

    def send_nowait_from_anywhere(event: ListenerEventT) -> None:
        # DirectoryBasedExampleDatabase sends events from a background thread (via watchdog),
        # so we need to support sending from anywhere, i.e. whether or not the calling thread
        # has any Trio state.  We can do that with the following branch:
        try:
            trio.lowlevel.current_task()
        except RuntimeError:
            trio.from_thread.run_sync(
                send_channel.send_nowait, event, trio_token=trio_token
            )
        else:
            send_channel.send_nowait(event)

    # We set aside events for each test until we've loaded it.
    state.db._db.add_listener(send_nowait_from_anywhere)

    async with trio.open_nursery() as nursery:
        nursery.start_soon(load_and_refresh)
        nursery.start_soon(serve_app, app, host, port)
        nursery.start_soon(handle_event, receive_channel)


def start_dashboard_process(
    port: int,
    *,
    pytest_args: list,
    host: str = "localhost",
    print_status: bool = False,
) -> None:
    if print_status:
        print("collecting tests... ", end="", flush=True)
    state.collect(pytest_args)
    if print_status:
        print("done")

    start_patching_thread()

    if port == 0:
        # we would normally let hypercorn choose the port here via the standard
        # port=0 mechanism, but then we wouldn't be able to print it.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, 0))
            port = s.getsockname()[1]

    print(f"\n\tNow serving dashboard at http://{host}:{port}/\n", flush=True)
    trio.run(run_dashboard, port, host)


def frontend_routes(dist: Path) -> list[BaseRoute]:
    if (dist / "index.html").exists():
        return [
            Mount("/assets", StaticFiles(directory=dist / "assets")),
            Mount("/favicon", StaticFiles(directory=dist / "favicon")),
            # catchall fallback. react will handle the routing of dynamic urls here,
            # such as to a node id. This also includes the 404 page.
            Route("/{path:path}", FileResponse(dist / "index.html")),
        ]
    # Wheels and sdists include the built dashboard, but a source checkout
    # doesn't until `npm run build` has been run in hypothesis/frontend/.
    return [
        Route(
            "/{path:path}",
            PlainTextResponse(
                "The HypoFuzz dashboard frontend has not been built.\n\n"
                "Run `npm ci && npm run build` in hypothesis/frontend/, "
                "or install a released version of Hypothesis.",
                status_code=501,
            ),
        )
    ]


routes = [
    *websocket_routes,
    *api_routes,
    *frontend_routes(Path(__file__).parent.parent / "frontend" / "dist"),
]
app = Starlette(routes=routes)
