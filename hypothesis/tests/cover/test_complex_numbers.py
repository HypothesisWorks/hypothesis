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
import sys
from decimal import Decimal
from fractions import Fraction

import pytest

from hypothesis import HealthCheck, given, reject, settings, strategies as st
from hypothesis.errors import InvalidArgument
from hypothesis.internal.floats import width_smallest_normals
from hypothesis.strategies import complex_numbers

from tests.common.debug import (
    assert_all_examples,
    assert_no_examples,
    check_can_generate_examples,
    find_any,
    minimal,
)


def test_minimal():
    assert minimal(complex_numbers()) == 0


def test_minimal_nonzero_real():
    assert minimal(complex_numbers(), lambda x: x.real != 0) == 1


def test_minimal_nonzero_imaginary():
    assert minimal(complex_numbers(), lambda x: x.imag != 0) == 1j


def test_minimal_quadrant1():
    assert minimal(complex_numbers(), lambda x: x.imag > 0 and x.real > 0) == 1 + 1j


def test_minimal_quadrant2():
    assert minimal(complex_numbers(), lambda x: x.imag > 0 and x.real < 0) == -1 + 1j


def test_minimal_quadrant3():
    assert minimal(complex_numbers(), lambda x: x.imag < 0 and x.real < 0) == -1 - 1j


def test_minimal_quadrant4():
    assert minimal(complex_numbers(), lambda x: x.imag < 0 and x.real > 0) == 1 - 1j


@given(st.data(), st.integers(-5, 5).map(lambda x: 10**x))
def test_max_magnitude_respected(data, mag):
    c = data.draw(complex_numbers(max_magnitude=mag))
    # Note we accept epsilon errors here as internally sqrt is used to draw
    # complex numbers. sqrt on some platforms gets epsilon errors, which is
    # too tricky to filter out and so - for now - we just accept them.
    assert abs(c) <= mag * (1 + sys.float_info.epsilon)


@given(complex_numbers(max_magnitude=0))
def test_max_magnitude_zero(val):
    assert val == 0


@settings(suppress_health_check=[HealthCheck.too_slow])
@given(st.data(), st.integers(-5, 5).map(lambda x: 10**x))
def test_min_magnitude_respected(data, mag):
    c = data.draw(complex_numbers(min_magnitude=mag))
    # See test_max_magnitude_respected comment
    assert (
        abs(c.real) >= mag
        or abs(c.imag) >= mag
        or abs(c) >= mag * (1 - sys.float_info.epsilon)
    )


def test_minimal_min_magnitude_zero():
    assert minimal(complex_numbers(min_magnitude=0)) == 0


def test_minimal_min_magnitude_positive():
    assert minimal(complex_numbers(min_magnitude=0.5)) in (0.5, 1)


def test_minimal_minmax_magnitude():
    assert minimal(complex_numbers(min_magnitude=0.5, max_magnitude=1.5)) in (0.5, 1)


@given(st.data(), st.floats(0, 10e300, allow_infinity=False, allow_nan=False))
def test_minmax_magnitude_equal(data, mag):
    val = data.draw(st.complex_numbers(min_magnitude=mag, max_magnitude=mag))
    try:
        # Cap magnitude at 10e300 to avoid float overflow, and imprecision
        # at very large exponents (which makes math.isclose fail)
        assert math.isclose(abs(val), mag)
    except OverflowError:
        reject()


def _is_subnormal(x):
    return 0 < abs(x) < sys.float_info.min


@pytest.mark.parametrize(
    "allow_subnormal, min_magnitude, max_magnitude",
    [
        (True, 0, None),
        (True, 1, None),
        (False, 0, None),
    ],
)
def test_allow_subnormal(allow_subnormal, min_magnitude, max_magnitude):
    strat = complex_numbers(
        min_magnitude=min_magnitude,
        max_magnitude=max_magnitude,
        allow_subnormal=allow_subnormal,
    ).filter(lambda x: x.real != 0 and x.imag != 0)

    if allow_subnormal:
        find_any(strat, lambda x: _is_subnormal(x.real) or _is_subnormal(x.imag))
    else:
        assert_no_examples(
            strat, lambda x: _is_subnormal(x.real) or _is_subnormal(x.imag)
        )


@pytest.mark.parametrize("allow_subnormal", [1, 0.0, "False"])
def test_allow_subnormal_validation(allow_subnormal):
    with pytest.raises(InvalidArgument):
        check_can_generate_examples(complex_numbers(allow_subnormal=allow_subnormal))


@pytest.mark.parametrize(
    "min_magnitude, width",
    [
        (1e-50, 64),
        (1e-10, 32),
        (1e-50, 32),
        (1e-320, 128),
        (Decimal("1e-1000"), 128),
        (Fraction(1, 10**1000), 128),
    ],
)
@pytest.mark.parametrize("allow_subnormal", [True, False])
def test_tiny_min_magnitude_excludes_zero(min_magnitude, width, allow_subnormal):
    s = complex_numbers(
        min_magnitude=min_magnitude, width=width, allow_subnormal=allow_subnormal
    )
    assert_all_examples(s, lambda z: z != 0)


@pytest.mark.parametrize("max_magnitude, width", [(1e300, 64), (1e10, 32)])
def test_max_magnitude_too_large_for_width_is_clamped(max_magnitude, width):
    s = complex_numbers(max_magnitude=max_magnitude, width=width)
    assert_all_examples(s, lambda z: math.isfinite(z.real) and math.isfinite(z.imag))


@pytest.mark.parametrize("min_magnitude, width", [(1e39, 64), (1e5, 32)])
def test_min_magnitude_too_large_for_width_is_invalid(min_magnitude, width):
    with pytest.raises(InvalidArgument):
        check_can_generate_examples(
            complex_numbers(min_magnitude=min_magnitude, width=width)
        )


@pytest.mark.parametrize("max_magnitude", [0.1, 0.3, 1e-39])
@pytest.mark.parametrize("width", [32, 64])
def test_max_magnitude_which_rounds_up_at_width_is_respected(max_magnitude, width):
    # e.g. float32(0.1) > 0.1, so the bound on each component is rounded down
    assert_all_examples(
        complex_numbers(max_magnitude=max_magnitude, width=width),
        lambda z: abs(z.real) <= max_magnitude and abs(z.imag) <= max_magnitude,
    )


@pytest.mark.parametrize(
    "min_magnitude, max_magnitude, width, allow_subnormal",
    [
        (1e-320, 2e-320, 128, False),
        (1e-40, 2e-40, 64, False),
        (1e-5, 2e-5, 32, False),
        (1e-10, 2e-10, 32, True),
        (1e-50, 2e-50, 64, True),
    ],
)
def test_impossible_small_magnitude_range_is_invalid(
    min_magnitude, max_magnitude, width, allow_subnormal
):
    with pytest.raises(InvalidArgument):
        check_can_generate_examples(
            complex_numbers(
                min_magnitude=min_magnitude,
                max_magnitude=max_magnitude,
                width=width,
                allow_subnormal=allow_subnormal,
            )
        )


@pytest.mark.parametrize(
    "min_magnitude, max_magnitude, width",
    [
        (3e-308, 3.2e-308, 128),
        (2.999999999999e-308, 3e-308, 128),
        (3.1467296279827175e-308, 3.1467296279827175e-308, 128),
        (1.5e-38, 1.6e-38, 64),
        (1e-37, 1e-37, 64),
        (7e-5, 8e-5, 32),
        (0.001, 0.001, 32),
        (6.104e-5, 6.105e-5, 32),
        (0, 1e-320, 128),
    ],
)
def test_allow_subnormal_false_respects_bounds_and_disallows_subnormals(
    min_magnitude, max_magnitude, width
):
    smallest_normal = width_smallest_normals(width // 2)
    strat = complex_numbers(
        min_magnitude=min_magnitude,
        max_magnitude=max_magnitude,
        width=width,
        allow_subnormal=False,
    )
    assert_all_examples(
        strat,
        lambda z: (z.real == 0 or abs(z.real) >= smallest_normal)
        and (z.imag == 0 or abs(z.imag) >= smallest_normal)
        and (min_magnitude == 0 or z != 0),
    )


def test_allow_subnormal_false_generates_both_real_and_imaginary_axes():
    strat = complex_numbers(
        min_magnitude=3e-308, max_magnitude=3.2e-308, allow_subnormal=False
    )
    find_any(strat, lambda z: z.imag == 0 and abs(z.real) >= 3e-308)
    find_any(strat, lambda z: z.real == 0 and abs(z.imag) >= 3e-308)
