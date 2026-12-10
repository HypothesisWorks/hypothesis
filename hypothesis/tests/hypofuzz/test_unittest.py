# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import pytest

from tests.hypofuzz.common import fuzz_with_no_error


@pytest.mark.parametrize(
    "code",
    [
        """
    class Test(TestCase):
        @given(st.integers())
        def test_trivial(self, n):
            assert isinstance(self, Test)
            assert isinstance(n, int)
    """,
        """
    class Test(TestCase):
        def setUp(self):
            self.a = 1

        @given(st.integers())
        def test_requires_setup(self, n):
            assert isinstance(self, Test)
            assert isinstance(n, int)
            assert self.a == 1
    """,
        """
    class Test(TestCase):
        @classmethod
        def setUpClass(cls):
            cls.a = 1

        @given(st.integers())
        def test_requires_setup_class(self, n):
            assert isinstance(self, Test)
            assert isinstance(n, int)
            assert self.a == 1
    """,
    ],
)
def test_fuzz_with_no_error(tmp_path, code):
    fuzz_with_no_error(tmp_path, code)
