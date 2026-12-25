# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.models import (
    dashboard_failures,
    dashboard_observation,
    dashboard_report,
    dashboard_test,
)
from hypothesis.extra.hypofuzz.dashboard.patching import (
    available_patches,
    patches_for,
)
from hypothesis.extra.hypofuzz.database import HypofuzzEncoder


class HypofuzzJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        data = json.dumps(
            content,
            ensure_ascii=False,
            separators=(",", ":"),
            cls=HypofuzzEncoder,
        )
        return data.encode("utf-8", errors="surrogatepass")


async def api_tests(request: Request) -> Response:
    return HypofuzzJSONResponse(
        {nodeid: dashboard_test(test) for nodeid, test in state.TESTS.items()}
    )


async def api_test(request: Request) -> Response:
    nodeid = request.path_params["nodeid"]
    return HypofuzzJSONResponse(dashboard_test(state.TESTS[nodeid]))


async def api_available_patches(request: Request) -> Response:
    # returns the nodeids with available patches
    return HypofuzzJSONResponse(available_patches())


async def api_patch(request: Request) -> Response:
    nodeid = request.path_params["nodeid"]
    if nodeid not in state.TESTS:
        return Response(status_code=404)

    return HypofuzzJSONResponse(await patches_for(nodeid))


async def api_collection_status(request: Request) -> Response:
    return HypofuzzJSONResponse(state.collection_status())


# get the backing state of the dashboard, suitable for use by dashboard_state/*.json.
async def api_backing_state_tests(request: Request) -> Response:
    tests = {
        nodeid: {
            "database_key": test.database_key,
            "nodeid": test.nodeid,
            "failures": dashboard_failures(test.failures),
            "reports_by_worker": {
                worker_uuid: [dashboard_report(report) for report in reports]
                for worker_uuid, reports in test.reports_by_worker.items()
            },
            "stability": test.stability,
        }
        for nodeid, test in state.TESTS.items()
    }
    return HypofuzzJSONResponse(tests)


async def api_backing_state_observations(request: Request) -> Response:
    observations = {
        nodeid: {
            "rolling": [
                dashboard_observation(obs) for obs in test.rolling_observations
            ],
            "corpus": [dashboard_observation(obs) for obs in test.corpus_observations],
        }
        for nodeid, test in state.TESTS.items()
    }
    return HypofuzzJSONResponse(observations)


async def api_backing_state_api(request: Request) -> Response:
    assert state.COLLECTION_RESULT is not None
    return HypofuzzJSONResponse(
        {
            "collection_status": state.collection_status(),
            "patches": {
                target.nodeid: await patches_for(target.nodeid)
                for target in state.COLLECTION_RESULT.fuzz_targets
            },
        }
    )


api_routes = [
    Route("/api/tests/", api_tests),
    Route("/api/tests/{nodeid:path}", api_test),
    Route("/api/patches/{nodeid:path}", api_patch),
    Route("/api/available_patches/", api_available_patches),
    Route("/api/collection_status/", api_collection_status),
    Route("/api/backing_state/tests", api_backing_state_tests),
    Route("/api/backing_state/observations", api_backing_state_observations),
    Route("/api/backing_state/api", api_backing_state_api),
]
