# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import asyncio
from unittest import TestCase

import pytest

from hypothesis import assume, given, settings, strategies as st

from tests.common.utils import skipif_emscripten

pytestmark = pytest.mark.skipif(
    settings.get_current_profile_name() == "threading",
    reason="bad interactions when mixing threads and asyncio",
)


class TestAsyncioRun(TestCase):
    # In principle, this test could indeed run on emscripten if we grab the existing
    # event loop and run it there.  However, that seems to have hit an infinite loop
    # and so we're just skipping it for now and will revisit later.

    def execute_example(self, f):
        asyncio.run(f())

    @skipif_emscripten
    @given(st.text())
    async def test_foo_await(self, x):
        assume(x)
        await asyncio.sleep(0.001)
        assert x
