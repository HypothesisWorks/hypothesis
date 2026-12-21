# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from bisect import bisect_right

from hypothesis import given, strategies as st
from hypothesis.extra.hypofuzz.utils import fast_bisect_right, k_way_merge


@given(st.data())
def test_k_way_merge(data):
    key = data.draw(st.sampled_from([None, lambda x: x, lambda x: -x]))
    lists = data.draw(
        st.lists(st.lists(st.integers()).map(lambda l: sorted(l, key=key)))
    )
    assert k_way_merge(lists, key=key) == sorted(sum(lists, []), key=key)


@given(st.data())
def test_fast_bisect_right(data):
    key = data.draw(st.sampled_from([None, lambda x: x, lambda x: -x]))
    values = data.draw(st.lists(st.integers()).map(lambda l: sorted(l, key=key)))
    x = data.draw(st.integers())
    assert fast_bisect_right(values, x, key=key) == bisect_right(values, x, key=key)
