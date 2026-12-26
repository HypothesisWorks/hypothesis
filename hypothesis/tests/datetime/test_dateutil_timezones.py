# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import datetime as dt
import sys
import warnings

import pytest

from hypothesis import assume, given
from hypothesis.errors import FailedHealthCheck, InvalidArgument
from hypothesis.strategies import data, datetimes, just, sampled_from, times
from hypothesis.strategies._internal.datetime import (
    _SCAN_HI,
    _SCAN_LO,
    _instant,
    _interesting_instants,
    _probe_transitions,
    _tz_state,
    datetime_does_not_exist,
)

from tests.common.debug import assert_all_examples, find_any, minimal
from tests.common.utils import Why, fails_with, xfail_on_crosshair

# Before https://github.com/dateutil/dateutil/pull/1285/ `import datetime.tz`
# calls `datetime.utcfromtimestamp` which is deprecated on Python 3.12+.
with warnings.catch_warnings():
    if sys.version_info[:2] >= (3, 12):
        warnings.simplefilter("ignore", DeprecationWarning)
    from dateutil import tz

from hypothesis.extra.dateutil import timezones


def test_utc_is_minimal():
    assert tz.UTC is minimal(timezones())


def test_can_generate_non_naive_time():
    assert minimal(times(timezones=timezones()), lambda d: d.tzinfo).tzinfo == tz.UTC


def test_can_generate_non_naive_datetime():
    assert (
        minimal(datetimes(timezones=timezones()), lambda d: d.tzinfo).tzinfo == tz.UTC
    )


@given(datetimes(timezones=timezones()))
def test_timezone_aware_datetimes_are_timezone_aware(dt):
    assert dt.tzinfo is not None


@given(sampled_from(["min_value", "max_value"]), datetimes(timezones=timezones()))
def test_mixed_naive_aware_datetime_bounds_are_invalid(name, val):
    kwargs = {"min_value": dt.datetime.min, "max_value": dt.datetime.max, name: val}
    with pytest.raises(InvalidArgument):
        datetimes(**kwargs).validate()


@given(data(), datetimes(timezones=timezones()), datetimes(timezones=timezones()))
def test_datetimes_stay_within_aware_bounds(data, lo, hi):
    if _instant(lo) > _instant(hi):
        lo, hi = hi, lo
    out = data.draw(datetimes(lo, hi, timezones=timezones()))
    assert _instant(lo) <= _instant(out) <= _instant(hi)


def test_timezones_arg_to_datetimes_must_be_search_strategy():
    timezone_names = [
        "America/Port_of_Spain",
        "Asia/Tomsk",
        "Atlantic/Bermuda",
        "Australia/West",
        "Etc/GMT-11",
    ]
    with pytest.raises(InvalidArgument):
        datetimes(timezones=timezone_names).validate()


@given(times(timezones=timezones()))
def test_timezone_aware_times_are_timezone_aware(dt):
    assert dt.tzinfo is not None


def test_can_generate_non_utc():
    times(timezones=timezones()).filter(
        lambda d: assume(d.tzinfo) and d.tzinfo.zone != "UTC"
    ).validate()


@given(sampled_from(["min_value", "max_value"]), times(timezones=timezones()))
def test_time_bounds_must_be_naive(name, val):
    with pytest.raises(InvalidArgument):
        times(**{name: val}).validate()


def test_should_have_correct_ordering():
    def offset(timezone):
        return abs(timezone.utcoffset(dt.datetime(2000, 1, 1)))

    next_interesting_tz = minimal(timezones(), lambda tz: offset(tz) > dt.timedelta(0))
    assert offset(next_interesting_tz) == dt.timedelta(seconds=3600)


@given(data(), datetimes(), datetimes())
def test_datetimes_stay_within_naive_bounds(data, lo, hi):
    if lo > hi:
        lo, hi = hi, lo
    out = data.draw(datetimes(lo, hi, timezones=timezones()))
    assert lo <= out.replace(tzinfo=None) <= hi


DAY_WITH_IMAGINARY_HOUR_KWARGS = {
    # The day of a spring-forward transition; 2am is imaginary
    "min_value": dt.datetime(2020, 10, 4),
    "max_value": dt.datetime(2020, 10, 5),
    "timezones": just(tz.gettz("Australia/Sydney")),
}


@given(datetimes(timezones=timezones()) | datetimes(**DAY_WITH_IMAGINARY_HOUR_KWARGS))
def test_dateutil_exists_our_not_exists_are_inverse(value):
    assert datetime_does_not_exist(value) == (not tz.datetime_exists(value))


def test_generates_imaginary_datetimes():
    new_york = tz.gettz("America/New_York")
    find_any(datetimes(timezones=just(new_york)), datetime_does_not_exist)


@pytest.mark.parametrize("fold", [0, 1])
def test_generates_ambiguous_datetimes_in_both_folds(fold):
    new_york = tz.gettz("America/New_York")
    find_any(
        datetimes(timezones=just(new_york)),
        lambda x: x.fold == fold and tz.datetime_ambiguous(x),
    )


def test_probed_transitions_are_cached_for_unhashable_timezones():
    new_york = tz.gettz("America/New_York")
    with pytest.raises(TypeError):
        hash(new_york)
    window = (dt.datetime(2007, 1, 1), dt.datetime(2008, 1, 1))
    instants, _ = _interesting_instants(new_york, *window)
    # 2007-03-11 02:00 EST sprang forward to 03:00 EDT, i.e. 07:00 UTC
    assert dt.datetime(2007, 3, 11, 7) in instants
    assert _interesting_instants(new_york, *window)[0] is instants


def test_datetimes_can_exclude_imaginary():
    find_any(
        datetimes(**DAY_WITH_IMAGINARY_HOUR_KWARGS, allow_imaginary=True),
        lambda x: not tz.datetime_exists(x),
    )
    assert_all_examples(
        datetimes(**DAY_WITH_IMAGINARY_HOUR_KWARGS, allow_imaginary=False),
        tz.datetime_exists,
    )


@xfail_on_crosshair(Why.other)
@fails_with(FailedHealthCheck)
@given(
    datetimes(
        max_value=dt.datetime(1, 1, 1, 9),
        timezones=just(tz.gettz("Australia/Sydney")),
        allow_imaginary=False,
    )
)
def test_non_imaginary_datetimes_at_boundary(val):
    # This is expected to fail because Australia/Sydney is UTC+10,
    # and the filter logic overflows when checking for round-trips.
    raise AssertionError


def _tz_state_via_utc(instant, tzinfo):
    aware = instant.replace(tzinfo=dt.timezone.utc).astimezone(tzinfo)
    return (aware.utcoffset(), aware.dst(), aware.tzname())


@given(datetimes(min_value=_SCAN_LO, max_value=_SCAN_HI), timezones())
def test_tz_state_matches_astimezone(instant, tzinfo):
    assert _tz_state(instant, tzinfo) == _tz_state_via_utc(instant, tzinfo)


def test_tz_state_matches_astimezone_at_dublin_transitions():
    # Europe/Dublin has a negative DST offset since 1971
    tzinfo = tz.gettz("Europe/Dublin")
    for transition in _probe_transitions(tzinfo, _SCAN_LO, _SCAN_HI):
        for seconds in (-1, 0, 1):
            instant = transition + dt.timedelta(seconds=seconds)
            assert _tz_state(instant, tzinfo) == _tz_state_via_utc(instant, tzinfo)
