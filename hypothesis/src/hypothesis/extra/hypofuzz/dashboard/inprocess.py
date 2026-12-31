# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""The dashboard, for a frontend which can't reach it over the network.

``hypothesis fuzz`` serves the dashboard's app with hypercorn, on trio. That
isn't possible everywhere: in a browser, under Pyodide, there are no sockets
or threads to serve from. Here we call the same app directly instead, on
asyncio, and its messages go to callbacks.
"""

import asyncio
from collections.abc import Callable, MutableMapping, Sequence
from typing import Any
from urllib.parse import urlencode

from starlette.applications import Starlette

from hypothesis.database import ListenerEventT
from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.api import api_routes
from hypothesis.extra.hypofuzz.dashboard.patching import check_pending_patches
from hypothesis.extra.hypofuzz.dashboard.websocket import (
    broadcast_event,
    websocket_routes,
)

app = Starlette(routes=[*websocket_routes, *api_routes])


class InProcessDashboard:
    def __init__(self, pytest_args: Sequence[str]) -> None:
        self.pytest_args = pytest_args
        # keep a reference to our tasks, so that they aren't garbage collected
        self._tasks: set[asyncio.Future[None]] = set()

    def _start_soon(self, coroutine: Any) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        state.USE_THREADS = False
        state.collect(self.pytest_args)
        assert state.COLLECTION_RESULT is not None
        assert state.db is not None

        # The database may call its listeners from another thread. We handle events
        # after loading everything, and ignore those for what we loaded.
        state.db._db.add_listener(
            lambda event: loop.call_soon_threadsafe(self._on_event, event)
        )
        for fuzz_target in state.COLLECTION_RESULT.fuzz_targets:
            state.load_initial_state(fuzz_target)
            state.LOADING_STATE[fuzz_target.database_key] = True

    def _on_event(self, listener_event: ListenerEventT) -> None:
        for event in state.handle_listener_event(listener_event):
            self._start_soon(broadcast_event(event))

    def connect(
        self, nodeid: str | None, send: Callable[[str], None]
    ) -> Callable[[], None]:
        """Open a websocket for the overview page, or for the page of the test
        ``nodeid``, which calls ``send`` with each message for the frontend.

        Returns a function which closes the websocket.
        """
        messages: asyncio.Queue[MutableMapping[str, Any]] = asyncio.Queue()
        messages.put_nowait({"type": "websocket.connect"})

        async def asgi_send(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "websocket.send":
                send(message["text"])

        scope = {
            "type": "websocket",
            "path": "/ws",
            "query_string": urlencode(
                {} if nodeid is None else {"nodeid": nodeid}
            ).encode(),
            "headers": [],
            "subprotocols": [],
        }
        self._start_soon(app(scope, messages.get, asgi_send))
        return lambda: messages.put_nowait(
            {"type": "websocket.disconnect", "code": 1000}
        )

    async def get(self, path: str) -> str:
        """The body of the app's response to a GET request for ``path``."""
        # there's no patching thread to have done this in the background
        check_pending_patches()
        body = []

        async def asgi_receive() -> MutableMapping[str, Any]:
            # none of our routes read the body of a request
            return {  # pragma: no cover
                "type": "http.request",
                "body": b"",
                "more_body": False,
            }

        async def asgi_send(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.body":
                body.append(message.get("body", b""))

        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "query_string": b"",
            "headers": [],
        }
        await app(scope, asgi_receive, asgi_send)
        return b"".join(body).decode("utf-8", errors="surrogatepass")
