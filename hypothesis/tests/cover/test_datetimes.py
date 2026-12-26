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
from calendar import monthrange

import pytest

from hypothesis import HealthCheck, example, given, settings, strategies as st
from hypothesis.errors import InvalidArgument, StopTest, Unsatisfiable
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.junkdrawer import gc_cumulative_time
from hypothesis.strategies import dates, datetimes, timedeltas, times
from hypothesis.strategies._internal.datetime import (
    _instant,
    _interesting_instants,
    _num_days_in_month,
    _transitions,
)
from hypothesis.strategies._internal.lazy import unwrap_strategies

from tests.common.debug import (
    assert_all_examples,
    assert_simple_property,
    check_can_generate_examples,
    find_any,
    minimal,
)
from tests.common.utils import Why, xfail_on_crosshair


@example(1900)
@example(2000)
@example(2004)
@example(2100)
@given(st.integers(dt.MINYEAR, dt.MAXYEAR))
def test_num_days_in_month_matches_monthrange(year):
    for month in range(1, 13):
        assert _num_days_in_month(year, month) == monthrange(year, month)[1]


def test_can_find_positive_delta():
    assert minimal(timedeltas(), lambda x: x.days > 0) == dt.timedelta(1)


def test_can_find_negative_delta():
    assert minimal(
        timedeltas(max_value=dt.timedelta(10**6)), lambda x: x.days < 0
    ) == dt.timedelta(-1)


def test_can_find_on_the_second():
    find_any(timedeltas(), lambda x: x.seconds == 0)


def test_can_find_off_the_second():
    find_any(timedeltas(), lambda x: x.seconds != 0)


def test_simplifies_towards_zero_delta():
    d = minimal(timedeltas())
    assert d.days == d.seconds == d.microseconds == 0


def test_min_value_is_respected():
    assert minimal(timedeltas(min_value=dt.timedelta(days=10))).days == 10


def test_max_value_is_respected():
    assert minimal(timedeltas(max_value=dt.timedelta(days=-10))).days == -10


@settings(suppress_health_check=list(HealthCheck))
@given(timedeltas())
def test_single_timedelta(val):
    assert_simple_property(timedeltas(val, val), lambda v: v is val)


def test_simplifies_towards_millenium():
    d = minimal(datetimes())
    assert d.year == 2000
    assert d.month == d.day == 1
    assert d.hour == d.minute == d.second == d.microsecond == 0


@given(datetimes())
def test_default_datetimes_are_naive(dt):
    assert dt.tzinfo is None


def test_bordering_on_a_leap_year():
    x = minimal(
        datetimes(
            dt.datetime.min.replace(year=2003), dt.datetime.max.replace(year=2005)
        ),
        lambda x: x.month == 2 and x.day == 29,
        settings=settings(max_examples=2500),
    )
    assert x.year == 2004


def test_can_find_after_the_year_2000():
    assert minimal(dates(), lambda x: x.year > 2000).year == 2001


def test_can_find_before_the_year_2000():
    assert minimal(dates(), lambda x: x.year < 2000).year == 1999


@pytest.mark.parametrize("month", range(1, 13))
def test_can_find_each_month(month):
    find_any(dates(), lambda x: x.month == month, settings(max_examples=10**6))


def test_min_year_is_respected():
    assert minimal(dates(min_value=dt.date.min.replace(2003))).year == 2003


def test_max_year_is_respected():
    assert minimal(dates(max_value=dt.date.min.replace(1998))).year == 1998


@given(dates())
def test_single_date(val):
    assert find_any(dates(val, val)) is val


def test_can_find_midnight():
    find_any(times(), lambda x: x.hour == x.minute == x.second == 0)


def test_can_find_non_midnight():
    assert minimal(times(), lambda x: x.hour != 0).hour == 1


def test_can_find_on_the_minute():
    find_any(times(), lambda x: x.second == 0)


def test_can_find_off_the_minute():
    find_any(times(), lambda x: x.second != 0)


def test_simplifies_towards_midnight():
    d = minimal(times())
    assert d.hour == d.minute == d.second == d.microsecond == 0


def test_can_generate_naive_time():
    find_any(times(), lambda d: not d.tzinfo)


@given(times())
def test_naive_times_are_naive(dt):
    assert dt.tzinfo is None


def test_can_generate_datetime_with_fold_1():
    find_any(datetimes(), lambda d: d.fold)


def test_can_generate_time_with_fold_1():
    find_any(times(), lambda d: d.fold)


@given(datetimes(allow_imaginary=False))
def test_allow_imaginary_is_not_an_error_for_naive_datetimes(d):
    pass


def test_generates_leap_second_adjacent_times():
    # we upweight instants near leap seconds
    find_any(datetimes(), lambda x: x.time() >= dt.time(23, 59, 58, 999999))


def test_generates_unix_rollover_adjacent_times():
    find_any(
        datetimes(),
        lambda x: x.date() == dt.date(2038, 1, 19),
        settings(max_examples=10_000),
    )


def test_tricky_datetimes_respect_bounds():
    lo, hi = dt.datetime(2016, 12, 31, 23), dt.datetime(2017, 1, 1, 1)
    assert_all_examples(datetimes(lo, hi), lambda x: lo <= x <= hi)


class _DatetimeSubclass(dt.datetime):
    pass


def test_tricky_draws_with_datetime_subclass_bounds():
    # Bounds like pandas.Timestamp - a datetime subclass with a narrower
    # representable range - must not leak into the tricky window computation.
    lo = _DatetimeSubclass(2016, 12, 31, 12)
    hi = _DatetimeSubclass(2017, 1, 2, 12)
    assert_all_examples(
        datetimes(lo, hi), lambda x: lo <= x <= hi and type(x) is dt.datetime
    )


def test_tricky_windows_clamp_at_either_bound():
    # Bounds closer to the 2017 leap second than the widest window, on each
    # side in turn, so both clamping branches are always exercised.
    leap = dt.datetime(2017, 1, 1)
    for lo, hi in [
        (leap - dt.timedelta(hours=12), leap + dt.timedelta(days=7)),
        (leap - dt.timedelta(days=7), leap + dt.timedelta(hours=12)),
    ]:
        assert_all_examples(datetimes(lo, hi), lambda x, lo=lo, hi=hi: lo <= x <= hi)


class _LateShiftTimezone(dt.tzinfo):
    # A fixed rule with an offset change two days before datetime.max, in a
    # window that the usual transition scan never reaches.
    def utcoffset(self, value):
        naive = value.replace(tzinfo=None)
        return dt.timedelta(hours=2 * (naive >= dt.datetime(9999, 12, 29)))

    def dst(self, value):
        return dt.timedelta(0)

    def tzname(self, value):
        return "Late"


def test_tricky_draws_near_datetime_max_stay_in_bounds():
    # The sole interesting instant is two days before datetime.max, so the
    # windows around it are clamped to the bounds rather than overflowing.
    lo = dt.datetime(9999, 12, 1, tzinfo=UTC)
    hi = dt.datetime(9999, 12, 31, 20, tzinfo=UTC)
    assert_all_examples(
        datetimes(lo, hi, timezones=st.just(_LateShiftTimezone())),
        lambda x: _instant(lo) <= _instant(x) <= _instant(hi),
    )


class _BrokenTimezone(dt.tzinfo):
    def utcoffset(self, value):
        raise RuntimeError("broken tzinfo")

    def dst(self, value):
        return None

    def tzname(self, value):
        return "Broken"


class _UnhashableTimezone(dt.tzinfo):
    __hash__ = None

    def utcoffset(self, value):
        return dt.timedelta(0)

    def dst(self, value):
        return dt.timedelta(0)

    def tzname(self, value):
        return "Unhashable"


def test_tricky_draw_with_unusable_tzinfo_falls_back():
    # A tzinfo whose methods raise when probed yields no interesting instants;
    # a tricky draw falls back to an ordinary one instead of erroring.
    strategy = unwrap_strategies(datetimes(timezones=st.just(_BrokenTimezone())))
    data = ConjectureData.for_choices((True, 2001, 2, 3, 4, 5, 6, 7, 0))
    value = strategy.do_draw(data)
    assert value.replace(tzinfo=None) == dt.datetime(2001, 2, 3, 4, 5, 6, 7)


def test_tricky_draw_with_unhashable_tzinfo():
    # Timezones from e.g. dateutil are unhashable, but still have interesting
    # instants, which we cache by the identity of the tzinfo object.
    tz = _UnhashableTimezone()
    strategy = unwrap_strategies(datetimes(timezones=st.just(tz)))
    # The tricky selector; the first interesting instant, the Unix epoch; the
    # narrowest window around it; and then a wall time within that window.
    choices = (True, 0, 0, 1970, 1, 1, 0, 0, 0, 7, 0)
    data = ConjectureData.for_choices(choices)
    value = strategy.do_draw(data)
    assert value.replace(tzinfo=None) == dt.datetime(1970, 1, 1, 0, 0, 0, 7)
    assert data.choices == choices
    with pytest.raises(TypeError):
        hash(tz)
    window = (dt.datetime(1972, 1, 1), dt.datetime(1972, 2, 1))
    instants, _ = _interesting_instants(tz, *window)
    assert instants == (dt.datetime(1972, 1, 1),)
    assert _interesting_instants(tz, *window)[0] is instants
    assert _interesting_instants(_UnhashableTimezone(), *window)[0] is not instants


def test_tricky_path_is_skipped_when_provably_fruitless():
    # No timezones to have transitions, and no leap seconds or rollovers
    # within bounds, so the strategy never draws the tricky-path selector.
    quiet = datetimes(dt.datetime(1500, 1, 1), dt.datetime(1600, 1, 1))
    assert not unwrap_strategies(quiet).tricky_possible
    assert unwrap_strategies(datetimes()).tricky_possible
    check_can_generate_examples(quiet)


def test_fixed_offset_timezones_has_no_interesting_instants():
    # A fixed-offset timezone has no transitions
    instants, nearest = _interesting_instants(
        dt.timezone.utc, dt.datetime(2016, 1, 1), dt.datetime(2018, 1, 1)
    )
    assert instants == (dt.datetime(2017, 1, 1),)
    assert nearest == 0


class _EarlyTransitionTimezone(dt.tzinfo):
    # A timezone with an offset change in 1699
    def utcoffset(self, value):
        naive = value.replace(tzinfo=None)
        return dt.timedelta(hours=2 * (naive >= dt.datetime(1699, 6, 1)))

    def dst(self, value):
        return dt.timedelta(0)

    def tzname(self, value):
        return "Early"


def test_early_transition_timezone_interesting_instants():
    lo, hi = dt.datetime.min, dt.datetime(1700, 1, 1)
    instants, nearest = _interesting_instants(_EarlyTransitionTimezone(), lo, hi)
    assert instants == (dt.datetime(1699, 6, 1),)
    assert nearest == 0


def test_probing_for_transitions_is_not_counted_as_draw_time():
    # It's a one-off cost per timezone, on behalf of every later draw.
    before = gc_cumulative_time()
    assert _transitions(_EarlyTransitionTimezone()) == ()
    assert gc_cumulative_time() > before


def test_interesting_instants_near_datetime_min():
    lo, hi = dt.datetime.min, dt.datetime(3, 1, 1)
    assert _interesting_instants(_EarlyTransitionTimezone(), lo, hi) == ((), 0)


UTC = dt.timezone.utc
fixed_offsets = st.builds(
    dt.timezone, st.timedeltas(dt.timedelta(hours=-23), dt.timedelta(hours=23))
)


@pytest.mark.parametrize("aware_arg", ["min_value", "max_value"])
def test_mixing_aware_and_naive_bounds_is_invalid(aware_arg):
    kwargs = {
        "min_value": dt.datetime(2000, 1, 1),
        "max_value": dt.datetime(2001, 1, 1),
    }
    kwargs[aware_arg] = kwargs[aware_arg].replace(tzinfo=UTC)
    with pytest.raises(InvalidArgument):
        datetimes(**kwargs).validate()


def test_aware_bounds_are_compared_as_moments_in_time():
    lo = dt.datetime(2000, 1, 1, 12, tzinfo=UTC)
    hi = lo.astimezone(dt.timezone(dt.timedelta(hours=-5)))  # the same moment
    assert lo.replace(tzinfo=None) > hi.replace(tzinfo=None)
    assert_simple_property(datetimes(lo, hi, timezones=st.just(UTC)), lambda d: d == lo)
    with pytest.raises(InvalidArgument):
        datetimes(hi + dt.timedelta(seconds=1), lo, timezones=st.just(UTC)).validate()


def test_aware_bounds_with_none_from_timezones_strategy_is_invalid():
    lo = dt.datetime(2000, 1, 1, tzinfo=UTC)
    with pytest.raises(InvalidArgument):
        check_can_generate_examples(datetimes(min_value=lo, timezones=st.none()))


# occasional IndexError in draw_tricky_datetime
@xfail_on_crosshair(Why.other, strict=False)
@given(
    st.data(),
    datetimes(timezones=st.just(UTC)),
    datetimes(timezones=st.just(UTC)),
)
def test_datetimes_stay_within_aware_bounds(data, lo, hi):
    if lo > hi:
        lo, hi = hi, lo
    out = data.draw(datetimes(lo, hi, timezones=fixed_offsets))
    assert isinstance(out.tzinfo, dt.timezone)
    assert _instant(lo) <= _instant(out) <= _instant(hi)


@given(datetimes(min_value=dt.datetime(2000, 1, 1, tzinfo=UTC), timezones=st.just(UTC)))
def test_single_aware_bound_min(d):
    assert d >= dt.datetime(2000, 1, 1, tzinfo=UTC)


@given(datetimes(max_value=dt.datetime(2000, 1, 1, tzinfo=UTC), timezones=st.just(UTC)))
def test_single_aware_bound_max(d):
    assert d <= dt.datetime(2000, 1, 1, tzinfo=UTC)


def test_shrinks_to_aware_min_bound():
    lo = dt.datetime(2024, 3, 4, 5, 6, tzinfo=UTC)
    assert minimal(datetimes(min_value=lo, timezones=st.just(UTC))) == lo


def test_bounds_unrepresentable_in_timezone_are_rejected():
    lo = dt.datetime.max.replace(tzinfo=UTC) - dt.timedelta(hours=1)
    tz = dt.timezone(dt.timedelta(hours=5))
    with pytest.raises(Unsatisfiable):
        check_can_generate_examples(datetimes(min_value=lo, timezones=st.just(tz)))


class _FarFromUTCAtTheLimits(dt.tzinfo):
    def utcoffset(self, value):
        naive = value.replace(tzinfo=None)
        sign = (naive == dt.datetime.min) - (naive == dt.datetime.max)
        return dt.timedelta(hours=14 * sign)

    def dst(self, value):
        return dt.timedelta(0)

    def tzname(self, value):
        return "Far"


@pytest.mark.parametrize(
    "bound, extreme, hours",
    [("max_value", dt.datetime.min, 14), ("min_value", dt.datetime.max, -14)],
)
def test_bounds_representable_only_far_from_utc(bound, extreme, hours):
    # These moments are beyond the range of datetimes in UTC, but not in a
    # timezone as far from UTC as the bound's own.
    offset = dt.timedelta(hours=hours)
    value = extreme.replace(minute=30, tzinfo=dt.timezone(offset))
    tz = dt.timezone(offset, "another tzinfo")
    strategy = unwrap_strategies(datetimes(**{bound: value}, timezones=st.just(tz)))
    assert_all_examples(strategy, strategy.in_bounds)
    assert minimal(strategy, lambda d: d.minute == 30) == value
    # Timezones closer to UTC cannot, including one which is only as far from
    # UTC at the very limit of the range.
    for closer in (dt.timezone(offset * 13 / 14), _FarFromUTCAtTheLimits()):
        with pytest.raises(Unsatisfiable):
            check_can_generate_examples(
                datetimes(**{bound: value}, timezones=st.just(closer))
            )


@given(
    datetimes(
        dt.datetime.min.replace(tzinfo=UTC),
        dt.datetime.max.replace(tzinfo=UTC),
        timezones=st.sampled_from(
            [dt.timezone(dt.timedelta(hours=h)) for h in (-10, 10)]
        ),
    )
)
def test_extreme_aware_bounds_are_clamped_per_timezone(d):
    # Each of these timezones can represent only some moments between the
    # bounds; the rest of each bound's range is clamped away harmlessly.
    pass


class EternalFold(dt.tzinfo):
    """A pathological timezone in which every wall time is ambiguous, with a
    utcoffset of +2h at fold=0 and +1h at fold=1."""

    def utcoffset(self, value):
        return dt.timedelta(hours=2 - value.fold)

    def tzname(self, value):
        return "Weird"

    def dst(self, value):
        return dt.timedelta(0)


def test_pathological_timezone_may_leave_no_valid_fold():
    # With an interval of more than a day we draw local wall times; every wall
    # time in EternalFold is ambiguous, so draws adjacent to a bound whose fold
    # would fall out of bounds are rejected.
    tz = EternalFold()
    lo = dt.datetime(2000, 1, 1, 1, 10, fold=1, tzinfo=tz)
    hi = dt.datetime(2000, 1, 3, 2, 20, tzinfo=tz)
    assert_all_examples(
        datetimes(lo, hi, timezones=st.just(tz)),
        lambda d: _instant(lo) <= _instant(d) <= _instant(hi),
        settings=settings(max_examples=300),
    )


def test_pathological_timezone_inverted_bounds_draw_via_utc():
    tz = EternalFold()
    lo = dt.datetime(2000, 1, 1, 2, 0, tzinfo=tz)
    hi = dt.datetime(2000, 1, 1, 1, 30, fold=1, tzinfo=tz)
    # ...so lo is an earlier moment than hi, but a later wall-clock time!
    assert _instant(lo) < _instant(hi)
    assert lo.replace(tzinfo=None) > hi.replace(tzinfo=None)
    assert_all_examples(
        datetimes(lo, hi, timezones=st.just(tz)),
        lambda d: _instant(lo) <= _instant(d) <= _instant(hi),
    )


def test_pathological_timezone_bounds_unrepresentable_in_utc():
    # Wall-clock-inverted bounds near datetime.min, whose moments precede it.
    tz = EternalFold()
    lo = dt.datetime.min.replace(minute=30, tzinfo=tz)
    hi = dt.datetime.min.replace(minute=15, fold=1, tzinfo=tz)
    assert _instant(lo) < _instant(hi)
    with pytest.raises(Unsatisfiable):
        check_can_generate_examples(datetimes(lo, hi, timezones=st.just(tz)))


def test_pathological_timezone_unrepresentable_moments_are_rejected():
    # Near datetime.max, some of the moments between these bounds have no
    # EternalFold wall time at all; drawing one is rejected, and the rest
    # generate as usual.
    tz = EternalFold()
    lo = dt.datetime.max.replace(hour=23, minute=30, tzinfo=tz)
    hi = dt.datetime.max.replace(hour=23, minute=59, fold=1, tzinfo=tz)
    assert_all_examples(
        datetimes(lo, hi, timezones=st.just(tz)),
        lambda d: _instant(lo) <= _instant(d) <= _instant(hi),
    )


def test_pathological_timezone_single_bound_near_extreme():
    tz = EternalFold()
    hi = (dt.datetime.min + dt.timedelta(minutes=90)).replace(fold=1, tzinfo=tz)
    assert_all_examples(
        datetimes(max_value=hi, timezones=st.just(tz)),
        lambda d: _instant(d) <= _instant(hi),
    )


class _DoubleFallBackTimezone(dt.tzinfo):
    # Falls back an hour at 2020-11-01 06:00 UTC and two further hours at
    # 06:45 UTC, so wall times from 01:00 to 01:45 recur under three offsets;
    # like PEP 495, fold=0 selects the earliest and fold=1 a later one.
    transitions = (
        (dt.datetime(2020, 11, 1, 6, 45), dt.timedelta(hours=-7)),
        (dt.datetime(2020, 11, 1, 6), dt.timedelta(hours=-5)),
        (dt.datetime.min, dt.timedelta(hours=-4)),
    )

    def _offset_at(self, instant):
        return next(off for start, off in self.transitions if instant >= start)

    def fromutc(self, value):
        naive = value.replace(tzinfo=None)
        return value + self._offset_at(naive)

    def utcoffset(self, value):
        naive = value.replace(tzinfo=None)
        candidates = [
            off
            for start, off in self.transitions
            if self._offset_at(naive - off) == off
        ]
        return candidates[0 if value.fold else -1]

    def dst(self, value):
        return dt.timedelta(0)

    def tzname(self, value):
        return "Fall"


def test_tricky_draw_rejects_out_of_bounds_fold():
    # The lower bound is a thrice-ambiguous wall time taken in a later fold,
    # and the second fall-back is in bounds with its window clamped against
    # that bound - so a drawn wall time with fold=0 takes the earliest
    # offset, an instant before the bounds, and must be rejected.
    tz = _DoubleFallBackTimezone()
    lo = dt.datetime(2020, 11, 1, 1, 30, fold=1, tzinfo=tz)
    hi = dt.datetime(2020, 11, 3, 12, tzinfo=tz)
    strategy = unwrap_strategies(datetimes(lo, hi, timezones=st.just(tz)))
    data = ConjectureData.for_choices((True, 0, 0, 2020, 11, 1, 1, 30, 0, 500000, 0))
    with pytest.raises(StopTest):
        strategy.do_draw(data)
