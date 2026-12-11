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
from pathlib import Path
from typing import Any

import trio
from hypercorn.config import Config
from hypercorn.trio import serve
from starlette.applications import Starlette
from starlette.responses import FileResponse, PlainTextResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect
from trio import MemoryReceiveChannel

from hypothesis import settings
from hypothesis.database import ListenerEventT
from hypothesis.extra.hypofuzz.collection import collect_tests
from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.api import api_routes
from hypothesis.extra.hypofuzz.dashboard.patching import start_patching_thread
from hypothesis.extra.hypofuzz.dashboard.websocket import (
    HypofuzzWebsocket,
    OverviewWebsocket,
    TestWebsocket,
    broadcast_event,
    websockets,
)
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget


async def serve_app(app: Any, host: str, port: int) -> None:
    config = Config()
    config.bind = [f"{host}:{port}"]
    # disable the dashboard url print. We already print it ourselves in a better
    # way
    config.loglevel = "warning"
    await serve(app, config)


async def handle_event(receive_channel: MemoryReceiveChannel[ListenerEventT]) -> None:
    async for listener_event in receive_channel:
        event = state.handle_listener_event(listener_event)
        if event is not None:
            await broadcast_event(event)


async def load_initial_state(fuzz_target: FuzzTarget) -> None:
    await trio.to_thread.run_sync(state.load_initial_state, fuzz_target)

    test = state.TESTS[fuzz_target.nodeid]
    state.LOADING_STATE[fuzz_target.database_key] = True

    for websocket in websockets.copy():
        # TODO: make this more granular? So we send incremental batches
        # of reports as they're loaded, etc. Would need trio.from_thread inside
        # state.load_initial_state.
        await websocket.send_tests({test.nodeid: test})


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

    # Any database events that get submitted while we're computing initial state
    # won't be displayed until a dashboard restart. We could solve this by adding the
    # listener first, then storing reports in a queue, to be resolved after
    # computing initial state.
    #
    # For now this is an acceptable loss.
    state.db._db.add_listener(send_nowait_from_anywhere)

    async with trio.open_nursery() as nursery:
        for fuzz_target in state.COLLECTION_RESULT.fuzz_targets:
            nursery.start_soon(load_initial_state, fuzz_target)

        nursery.start_soon(serve_app, app, host, port)
        nursery.start_soon(handle_event, receive_channel)


def start_dashboard_process(
    port: int,
    *,
    pytest_args: list,
    host: str = "localhost",
    print_status: bool = False,
) -> None:
    # we run a pytest collection step for the dashboard to pick up on the database
    # from any custom profiles, and as a ground truth for what tests to display.
    if print_status:
        print("collecting tests... ", end="", flush=True)
    state.COLLECTION_RESULT = collect_tests(pytest_args)
    if print_status:
        print("done")
    database = settings().database
    assert database is not None
    state.db = HypofuzzDatabase(database)

    start_patching_thread()

    if port == 0:
        # we would normally let hypercorn choose the port here via the standard
        # port=0 mechanism, but then we wouldn't be able to print it.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, 0))
            port = s.getsockname()[1]

    print(f"\n\tNow serving dashboard at http://{host}:{port}/\n", flush=True)
    trio.run(run_dashboard, port, host)


async def websocket_route(websocket: WebSocket) -> None:
    assert state.db is not None

    nodeid = websocket.query_params.get("nodeid")
    if nodeid is not None and nodeid not in state.TESTS:
        # requesting a test page that doesn't exist
        return

    hypofuzz_websocket: HypofuzzWebsocket = (
        TestWebsocket(websocket, nodeid)
        if nodeid is not None
        else OverviewWebsocket(websocket)
    )
    await websocket.accept()
    websockets.add(hypofuzz_websocket)

    await hypofuzz_websocket.on_connect()
    await hypofuzz_websocket.send_tests(state.TESTS)

    try:
        while True:
            await websocket.receive_json()
    except WebSocketDisconnect:
        websockets.remove(hypofuzz_websocket)


dist = Path(__file__).parent.parent / "frontend" / "dist"
routes = [WebSocketRoute("/ws", websocket_route), *api_routes]
if (dist / "index.html").exists():
    routes += [
        Mount("/assets", StaticFiles(directory=dist / "assets")),
        Mount("/favicon", StaticFiles(directory=dist / "favicon")),
        # catchall fallback. react will handle the routing of dynamic urls here,
        # such as to a node id. This also includes the 404 page.
        Route("/{path:path}", FileResponse(dist / "index.html")),
    ]
else:
    # Wheels and sdists include the built dashboard, but a source checkout
    # doesn't until `npm run build` has been run in hypothesis/frontend/.
    routes.append(
        Route(
            "/{path:path}",
            PlainTextResponse(
                "The HypoFuzz dashboard frontend has not been built.\n\n"
                "Run `npm ci && npm run build` in hypothesis/frontend/, "
                "or install a released version of Hypothesis.",
                status_code=501,
            ),
        )
    )
app = Starlette(routes=routes)
