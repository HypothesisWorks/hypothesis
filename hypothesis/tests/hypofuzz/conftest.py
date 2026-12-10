# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import os

import pytest

# If this envvar is set, Hypothesis loads the CI profile. We can't combine that
# with hypofuzz, since the CI profile sets derandomize=True, which hypofuzz
# skips during collection.
#
# This has to be changed at the os.environ level, instead of doing
# settings.load_profile("default"), because pytest collection and subprocesses
# inherit the current os.environ and would think themselves as in CI.
os.environ.pop("__TOX_ENVIRONMENT_VARIABLE_ORIGINAL_CI", None)


@pytest.fixture(autouse=True)
def _consistently_increment_time():
    # Override the fixture of this name in tests/conftest.py: these tests wait
    # on real subprocesses, so they need real clocks.
    pass
