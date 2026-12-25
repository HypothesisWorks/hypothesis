# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Workers and dashboards share a database, and might not all be the same version
of Hypothesis, in the same environment, or even running at the same time."""

import dataclasses
import json

import pytest

from hypothesis.extra.hypofuzz.database import HypofuzzEncoder

from tests.common.debug import minimal
from tests.hypofuzz.test_database import observations, reports
from tests.hypofuzz.test_internals import IDENTITY


@pytest.mark.parametrize(
    "saved", [minimal(reports()), minimal(observations()), IDENTITY]
)
def test_parses_what_newer_versions_save(saved):
    encoded = json.loads(json.dumps(dataclasses.asdict(saved), cls=HypofuzzEncoder))
    encoded["from_the_future"] = 1
    if "metadata" in encoded:
        encoded["metadata"]["from_the_future"] = 1
    assert type(saved).from_json(json.dumps(encoded).encode()) == saved
    assert type(saved).from_json(b"{}") is None
