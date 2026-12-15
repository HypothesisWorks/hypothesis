# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import math

from hypothesis import event, given
from hypothesis.strategies import floats


# json.parse can't accept math.nan or math.inf, so we transform those into
# unique identifiers. This visual test checks that we correctly transform on both
# ends, so the user never sees the unique identifier.
@given(floats())
def test_floats(v):
    if math.isnan(v):
        event("math.nan", v)
    elif math.isinf(v) and v > 0:
        event("+math.inf", v)
    elif math.isinf(v) and v < 0:
        event("-math.inf", v)
