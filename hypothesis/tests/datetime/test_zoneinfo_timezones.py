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
import operator
import platform
import zoneinfo
from collections import Counter
from functools import partial

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.control import BuildContext
from hypothesis.errors import InvalidArgument
from hypothesis.internal.conjecture.choice import Impossible
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.strategies._internal.datetime import (
    _ambiguous,
    _instant,
    _interesting_instants,
    _probe_transitions,
    _timezone_key_strategies,
    _transitions,
    datetime_does_not_exist,
)
from hypothesis.strategies._internal.lazy import unwrap_strategies

from tests.common.debug import (
    assert_all_examples,
    assert_no_examples,
    find_any,
    minimal,
)


def can_generate(strategy, value):
    # Whether replaying the choices which the strategy says would generate this
    # value, does generate exactly this value.
    choices = strategy._invert(value)
    if isinstance(choices, Impossible):
        return False
    data = ConjectureData.for_choices(choices)
    with BuildContext(data, wrapped_test=lambda: None):
        replayed = data.draw(strategy)
    assert replayed.tzinfo is value.tzinfo
    assert replayed.replace(tzinfo=None) == value.replace(tzinfo=None)
    assert replayed.fold == value.fold
    return True


def is_canonical(value):
    # Whether this is how value.tzinfo represents its moment: neither an
    # imaginary wall time, nor an unambiguous one with a redundant fold=1.
    roundtrip = value.astimezone(dt.timezone.utc).astimezone(value.tzinfo)
    return (roundtrip.replace(tzinfo=None), roundtrip.fold) == (
        value.replace(tzinfo=None),
        value.fold,
    )


NEW_YORK = zoneinfo.ZoneInfo("America/New_York")


# The UTC instants of a few offset changes: a typical fold and gap; a zone
# with negative DST; a half-hour DST shift; and a whole day which was skipped.
TRANSITIONS = [
    ("America/New_York", dt.datetime(2020, 11, 1, 6)),
    ("America/New_York", dt.datetime(2020, 3, 8, 7)),
    ("Europe/Dublin", dt.datetime(2020, 10, 25, 1)),
    ("Europe/Dublin", dt.datetime(2020, 3, 29, 1)),
    ("Australia/Lord_Howe", dt.datetime(2020, 4, 4, 15)),
    ("Australia/Lord_Howe", dt.datetime(2020, 10, 3, 15, 30)),
    ("Pacific/Apia", dt.datetime(2011, 12, 30, 10)),
]
OTHER_TIMEZONES = [
    dt.timezone.utc,
    dt.timezone(dt.timedelta(hours=-5)),
    dt.timezone(dt.timedelta(hours=14)),
    zoneinfo.ZoneInfo("Pacific/Kiritimati"),
]


HOUR = dt.timedelta(hours=1)
NEARBY = st.one_of(
    st.sampled_from([-1, 0, 1]).map(dt.timedelta.resolution.__mul__),
    st.integers(-6, 6).map((HOUR / 2).__mul__),
    st.timedeltas(-3 * HOUR, 3 * HOUR),
    st.timedeltas(-27 * HOUR, 27 * HOUR),
)


@st.composite
def wall_times_near(draw, instant, tz):
    # An aware datetime in tz, with either fold, whose wall time is near
    # that of the given UTC instant - and may therefore be imaginary.
    wall = instant.replace(tzinfo=dt.timezone.utc).astimezone(tz) + draw(NEARBY)
    return wall.replace(fold=draw(st.integers(0, 1)))


def test_utc_is_minimal():
    assert minimal(st.timezones()) is zoneinfo.ZoneInfo("UTC")


@settings(max_examples=25)
@given(
    st.datetimes(timezones=st.timezones())
    .filter(partial(operator.le, dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)))
    .filter(partial(operator.ge, dt.datetime(2020, 4, 1, tzinfo=dt.timezone.utc)))
)
def test_aware_datetimes_filter_rewriting_narrows_arbitrary_timezones(value):
    # A three-month window in a twenty-thousand-year range would fail the
    # filter_too_much health check without rewriting.
    assert dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc) <= value
    assert value <= dt.datetime(2020, 4, 1, tzinfo=dt.timezone.utc)


COMPARISONS = [operator.lt, operator.le, operator.eq, operator.ge, operator.gt]


def test_aware_datetimes_filter_rewriting_follows_comparison_semantics():
    # Datetimes which share a tzinfo object are compared by wall-clock time,
    # ignoring the fold, while we narrow our bounds as instants.  These differ
    # for wall times near a DST transition, and 1-2am repeats on this day:
    def at(hour, minute, fold=0):
        return dt.datetime(2020, 11, 1, hour, minute, fold=fold, tzinfo=NEW_YORK)

    base = unwrap_strategies(st.datetimes(timezones=st.just(NEW_YORK)))
    # a later instant than the bound, despite the earlier wall-clock reading
    assert not can_generate(base.filter(partial(operator.le, at(1, 40))), at(1, 0, 1))
    # and an earlier instant than the bound, with a later wall-clock reading.
    assert can_generate(base.filter(partial(operator.lt, at(1, 30, 1))), at(1, 40))
    assert can_generate(base.filter(partial(operator.ge, at(1, 30))), at(1, 0, 1))
    assert can_generate(base.filter(partial(operator.le, at(1, 30, 1))), at(1, 30))
    # Equality ignores the fold too, but only for the same tzinfo object,
    for fold in (0, 1):
        assert can_generate(
            base.filter(partial(operator.eq, at(1, 30))), at(1, 30, fold)
        )
    # and otherwise is never true of an ambiguous time - even at the same instant.
    utc_bound = dt.datetime(2020, 11, 1, 5, 30, tzinfo=dt.timezone.utc)
    assert utc_bound.astimezone(NEW_YORK) != utc_bound
    assert not can_generate(
        base.filter(partial(operator.eq, utc_bound)), utc_bound.astimezone(NEW_YORK)
    )


@given(
    st.datetimes(timezones=st.just(NEW_YORK))
    .filter(partial(operator.le, dt.datetime(2020, 11, 1, 1, 40, tzinfo=NEW_YORK)))
    .filter(partial(operator.ge, dt.datetime(2020, 11, 2, 3, tzinfo=NEW_YORK)))
)
def test_aware_datetimes_filter_rewriting_retains_inexact_predicates(value):
    assert dt.datetime(2020, 11, 1, 1, 40, tzinfo=NEW_YORK) <= value
    assert value <= dt.datetime(2020, 11, 2, 3, tzinfo=NEW_YORK)


@settings(max_examples=500)
@given(st.data())
def test_aware_datetimes_filter_rewriting_generates_exactly_satisfying_values(data):
    key, transition = data.draw(st.sampled_from(TRANSITIONS))
    tzs = [zoneinfo.ZoneInfo(key), *OTHER_TIMEZONES]
    bound = data.draw(wall_times_near(transition, data.draw(st.sampled_from(tzs))))
    value = data.draw(
        wall_times_near(
            bound.astimezone(dt.timezone.utc), data.draw(st.sampled_from(tzs))
        )
    )
    predicate = partial(data.draw(st.sampled_from(COMPARISONS)), bound)
    strategy = unwrap_strategies(st.datetimes(timezones=st.sampled_from(tzs)))
    strategy = strategy.filter(predicate)
    if not predicate(value):
        assert not can_generate(strategy, value)
    elif is_canonical(value):
        assert can_generate(strategy, value)


@pytest.mark.parametrize("extreme", [dt.datetime.min, dt.datetime.max])
@pytest.mark.parametrize("func", COMPARISONS)
@pytest.mark.parametrize(
    "bound_tz", [dt.timezone.utc, NEW_YORK, zoneinfo.ZoneInfo("Pacific/Apia")]
)
def test_aware_datetimes_filter_rewriting_at_the_representable_extremes(
    extreme, func, bound_tz
):
    predicate = partial(func, extreme.replace(tzinfo=bound_tz))
    timezones = st.sampled_from([dt.timezone.utc, NEW_YORK])
    strategy = unwrap_strategies(st.datetimes(timezones=timezones)).filter(predicate)
    for tz in (dt.timezone.utc, NEW_YORK):
        for delta in (0 * HOUR, HOUR, 12 * HOUR, 30 * HOUR, 400 * HOUR):
            wall = extreme + delta if extreme is dt.datetime.min else extreme - delta
            value = wall.replace(tzinfo=tz)
            assert can_generate(strategy, value) == predicate(value)


def test_can_generate_non_utc():
    find_any(
        st.datetimes(timezones=st.timezones()).filter(lambda d: d.tzinfo.key != "UTC")
    )


@given(st.data(), st.datetimes(), st.datetimes())
def test_datetimes_stay_within_naive_bounds(data, lo, hi):
    if lo > hi:
        lo, hi = hi, lo
    out = data.draw(st.datetimes(lo, hi, timezones=st.timezones()))
    assert lo <= out.replace(tzinfo=None) <= hi


@given(
    st.data(),
    st.datetimes(timezones=st.timezones()),
    st.datetimes(timezones=st.timezones()),
)
def test_datetimes_stay_within_aware_bounds(data, lo, hi):
    if _instant(lo) > _instant(hi):
        lo, hi = hi, lo
    # timezones defaults to st.timezones() when the bounds are aware
    out = data.draw(st.datetimes(lo, hi))
    assert isinstance(out.tzinfo, zoneinfo.ZoneInfo)
    assert _instant(lo) <= _instant(out) <= _instant(hi)


@given(
    st.datetimes(
        min_value=dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc), allow_imaginary=False
    )
)
def test_allow_imaginary_is_not_an_error_for_aware_bounds(d):
    pass


# America/New_York fell back from 02:00 EDT to 01:00 EST on 2020-11-01, and
# Europe/Dublin - which has a negative DST offset - from 02:00 UTC+1 to 01:00 GMT
# on 2020-10-25; in both, wall times between 01:00 and 02:00 are ambiguous.
FALL_BACK_DAYS = [
    ("America/New_York", dt.date(2020, 11, 1)),
    ("Europe/Dublin", dt.date(2020, 10, 25)),
]


def at(day, hour, minute=0, *, key, fold=0):
    tzinfo = zoneinfo.ZoneInfo(key)
    return dt.datetime.combine(day, dt.time(hour, minute, fold=fold), tzinfo=tzinfo)


@pytest.mark.parametrize("key, day", FALL_BACK_DAYS)
def test_bounds_at_either_side_of_a_fold(key, day):
    lo = at(day, 1, 30, key=key, fold=1)
    hi = at(day, 3, key=key)
    # Wall times up to an hour after lo are ambiguous: with fold=0 they would
    # be moments before it, so the strategy must constrain the fold to 1.
    assert_all_examples(
        st.datetimes(lo, hi, timezones=st.just(lo.tzinfo)),
        lambda d: _instant(lo) <= _instant(d) <= _instant(hi),
    )
    lo2 = at(day, 0, key=key)
    hi2 = at(day, 1, 45, key=key, fold=0)
    assert_all_examples(
        st.datetimes(lo2, hi2, timezones=st.just(lo.tzinfo)),
        lambda d: _instant(lo2) <= _instant(d) <= _instant(hi2),
    )


@pytest.mark.parametrize("key, day", FALL_BACK_DAYS)
def test_fold_bound_with_long_interval(key, day):
    # Intervals of more than a day are drawn as local wall times, rejecting
    # the rare draw of an ambiguous time beside a bound with the out-of-bounds
    # fold - rather than the draw-in-UTC approach for shorter intervals.
    lo = at(day, 1, 30, key=key, fold=1)
    hi = at(day + dt.timedelta(days=3), 3, key=key)
    assert_all_examples(
        st.datetimes(lo, hi, timezones=st.just(lo.tzinfo)),
        lambda d: _instant(lo) <= _instant(d) <= _instant(hi),
        settings=settings(max_examples=300),
    )


def test_fold_bound_with_long_interval_generates_both_folds():
    # Wall times throughout a fold are in bounds, in the fold on the inner side
    # of a bound inside it - including those beyond the bound's own wall time.
    utc = dt.timezone.utc
    upper = st.datetimes(
        dt.datetime(2020, 10, 31, 5, tzinfo=utc),
        dt.datetime(2020, 11, 1, 6, 10, tzinfo=utc),  # 01:10 EST
        timezones=st.just(NEW_YORK),
    )
    find_any(upper, lambda d: (d.day, d.hour, d.fold) == (1, 1, 0) and d.minute > 10)
    assert can_generate(upper, dt.datetime(2020, 11, 1, 1, 59, tzinfo=NEW_YORK))
    assert can_generate(upper, dt.datetime(2020, 11, 1, 1, 10, fold=1, tzinfo=NEW_YORK))
    assert not can_generate(
        upper, dt.datetime(2020, 11, 1, 1, 11, fold=1, tzinfo=NEW_YORK)
    )
    lower = st.datetimes(
        dt.datetime(2020, 11, 1, 5, 50, tzinfo=utc),  # 01:50 EDT
        dt.datetime(2020, 11, 2, 12, tzinfo=utc),
        timezones=st.just(NEW_YORK),
    )
    find_any(lower, lambda d: (d.day, d.hour, d.fold) == (1, 1, 1) and d.minute < 50)
    assert can_generate(lower, dt.datetime(2020, 11, 1, 1, 0, fold=1, tzinfo=NEW_YORK))
    assert can_generate(lower, dt.datetime(2020, 11, 1, 1, 50, tzinfo=NEW_YORK))
    assert not can_generate(lower, dt.datetime(2020, 11, 1, 1, 49, tzinfo=NEW_YORK))


@settings(max_examples=500)
@given(st.data())
def test_aware_bounds_near_transitions_generate_exactly_the_moments_between(data):
    key, transition = data.draw(st.sampled_from(TRANSITIONS))
    tzs = st.sampled_from([zoneinfo.ZoneInfo(key), *OTHER_TIMEZONES])
    lo = data.draw(wall_times_near(transition, data.draw(tzs)))
    hi = data.draw(wall_times_near(transition, data.draw(tzs)))
    if data.draw(st.booleans()):
        # more than a day apart, so we draw wall times rather than in UTC
        days = dt.timedelta(days=data.draw(st.integers(2, 3)))
        lo, hi = data.draw(st.sampled_from([(lo - days, hi), (lo, hi + days)]))
    if _instant(lo) > _instant(hi):
        lo, hi = hi, lo
    strategy = st.datetimes(lo, hi, timezones=tzs)
    in_bounds = unwrap_strategies(strategy).in_bounds
    assert in_bounds(data.draw(strategy))
    near = data.draw(st.sampled_from([lo, hi])).astimezone(dt.timezone.utc)
    value = data.draw(wall_times_near(near, data.draw(tzs)))
    if not in_bounds(value):
        assert not can_generate(strategy, value)
    elif is_canonical(value):
        assert can_generate(strategy, value)


@pytest.mark.parametrize("key, day", FALL_BACK_DAYS)
def test_bounds_inside_a_fold(key, day):
    lo = at(day, 1, 55, key=key, fold=0)
    hi = at(day, 1, 5, key=key, fold=1)
    # ...so lo is an earlier moment than hi, but a later wall-clock time!
    assert _instant(lo) < _instant(hi)
    assert lo.replace(tzinfo=None) > hi.replace(tzinfo=None)
    strategy = st.datetimes(lo, hi, timezones=st.just(lo.tzinfo))
    assert_all_examples(strategy, lambda d: _instant(lo) <= _instant(d) <= _instant(hi))
    find_any(strategy, lambda d: d.fold == 0)
    find_any(strategy, lambda d: d.fold == 1)


@pytest.mark.parametrize("key, day", FALL_BACK_DAYS)
def test_fold_inverted_bounds_are_invalid(key, day):
    # fold=1 is the later moment, so these bounds are ordered by wall clock time, but not
    # by UTC (_instant) time. This ordering should be rejected.
    lo = at(day, 1, 45, key=key, fold=1)
    hi = at(day, 1, 50, key=key, fold=0)
    assert lo.replace(tzinfo=None) < hi.replace(tzinfo=None)
    assert _instant(hi) < _instant(lo)
    with pytest.raises(InvalidArgument):
        st.datetimes(lo, hi, timezones=st.just(lo.tzinfo)).validate()


@pytest.mark.parametrize("key, day", FALL_BACK_DAYS)
def test_equal_bounds_at_ambiguous_moment_preserves_fold(key, day):
    dt = at(day, 1, 30, key=key, fold=1)
    assert_all_examples(
        st.datetimes(dt, dt, timezones=st.just(dt.tzinfo)),
        lambda d: _instant(d) == _instant(dt) and d.fold == 1,
    )


@pytest.mark.parametrize("kwargs", [{"no_cache": 1}])
def test_timezones_argument_validation(kwargs):
    with pytest.raises(InvalidArgument):
        st.timezones(**kwargs).validate()


@pytest.mark.parametrize(
    "kwargs",
    [
        # {"allow_alias": 1},
        # {"allow_deprecated": 1},
        {"allow_prefix": 1},
    ],
)
def test_timezone_keys_argument_validation(kwargs):
    with pytest.raises(InvalidArgument):
        st.timezone_keys(**kwargs).validate()


@pytest.mark.xfail(strict=False, reason="newly failing on GitHub Actions")
@pytest.mark.skipif(platform.system() != "Linux", reason="platform-specific")
def test_can_generate_prefixes_if_allowed_and_available():
    """
    This is actually kinda fiddly: we may generate timezone keys with the
    "posix/" or "right/" prefix if-and-only-if they are present on the filesystem.

    This immediately rules out Windows (which uses the tzdata package instead),
    along with OSX (which doesn't seem to have prefixed keys).  We believe that
    they are present on at least most Linux distros, but have not done exhaustive
    testing.

    It's fine to just patch this test out if it fails - passing in the
    Hypothesis CI demonstrates that the feature works on *some* systems.
    """
    find_any(st.timezone_keys(), lambda s: s.startswith("posix/"))
    find_any(st.timezone_keys(), lambda s: s.startswith("right/"))


def test_timezone_keys_are_listed_once_each():
    for strategy in _timezone_key_strategies(allow_prefix=True):
        assert len(set(strategy.elements)) == len(strategy.elements)
        assert strategy.elements[0] == "UTC"


def test_can_disallow_prefixes():
    assert_no_examples(
        st.timezone_keys(allow_prefix=False),
        lambda s: s.startswith(("posix/", "right/")),
    )


UNUSUAL_KEYS = (
    "Africa/Casablanca",
    "Africa/Windhoek",
    "Antarctica/Troll",
    "Australia/Lord_Howe",
    "Europe/Dublin",
    "Europe/Lisbon",
    "Pacific/Apia",
)


@pytest.mark.parametrize(
    "strategy",
    [
        st.timezones().map(lambda z: z.key),
        st.timezone_keys(allow_prefix=False).filter(lambda k: k != "UTC"),
    ],
    ids=["timezones", "filtered_keys"],
)
def test_unusual_timezones_are_generated_often(strategy):
    seen = Counter()

    # The integers stop Hypothesis from running out of distinct test cases.
    @settings(database=None, derandomize=True, max_examples=1000)
    @given(strategy, st.integers())
    def collect(key, _):
        seen[key.removeprefix("posix/").removeprefix("right/")] += 1

    collect()
    # About one in three should be unusual, and each of those zones common.
    assert sum(seen[key] for key in UNUSUAL_KEYS) > seen.total() / 4
    assert all(seen[key] >= 10 for key in UNUSUAL_KEYS), seen.most_common(10)


def test_timezone_keys_can_be_filtered_to_a_single_one():
    strategy = st.timezone_keys(allow_prefix=False)
    assert_all_examples(
        strategy.filter(lambda k: k == "Europe/Zurich"), lambda k: k == "Europe/Zurich"
    )


def test_fixed_offsets_are_simpler_than_other_zones():
    assert minimal(st.timezone_keys(), lambda k: k != "UTC") == "Etc/GMT"


def test_unusual_timezones_are_ordered_last():
    # Africa/Casablanca is unusual, so the next name in the alphabet is simpler.
    def predicate(k):
        return k >= "Africa/Casablanca" and k != "UTC" and not k.startswith("Etc/")

    assert minimal(st.timezone_keys(allow_prefix=False), predicate) == "Africa/Ceuta"


def test_prefixed_keys_have_the_same_index_as_unprefixed_keys(monkeypatch):
    # There is no posix/localtime, which must not move any other key, because
    # shrinking away a prefix keeps the index.
    monkeypatch.setattr(
        zoneinfo, "available_timezones", lambda: {"Europe/Dublin", "localtime"}
    )
    monkeypatch.setattr(
        "hypothesis.strategies._internal.datetime._valid_key_cacheable",
        lambda tzpath, key: not key.endswith("/localtime"),
    )
    plain, posix, _ = _timezone_key_strategies(allow_prefix=True)
    assert posix._invert("posix/Europe/Dublin") == plain._invert("Europe/Dublin")


def test_probed_transitions_include_known_dst_change():
    # 2007-03-11 02:00 EST sprang forward to 03:00 EDT, i.e. 07:00 UTC
    tz = zoneinfo.ZoneInfo("America/New_York")
    assert dt.datetime(2007, 3, 11, 7) in _transitions(tz)


def test_interesting_instants_beyond_the_scan_range():
    # Recurring DST rules continue indefinitely, so windows wholly beyond
    # the usual scan range are probed directly instead.
    lo, hi = dt.datetime(6000, 1, 1), dt.datetime(6002, 1, 1)
    instants, nearest = _interesting_instants(
        zoneinfo.ZoneInfo("America/New_York"), lo, hi
    )
    assert instants
    assert all(lo <= t <= hi for t in instants)
    assert nearest == 0


def test_generates_imaginary_datetimes():
    tz = zoneinfo.ZoneInfo("America/New_York")
    find_any(st.datetimes(timezones=st.just(tz)), datetime_does_not_exist)


@pytest.mark.parametrize("fold", [0, 1])
def test_generates_ambiguous_datetimes_in_both_folds(fold):
    tz = zoneinfo.ZoneInfo("America/New_York")
    find_any(
        st.datetimes(timezones=st.just(tz)),
        lambda x: x.fold == fold and _ambiguous(x.replace(tzinfo=None), tz),
    )


def test_probing_finds_transitions_a_week_apart():
    # Brazil moved the start of DST forward by one week in October 2000
    found = _probe_transitions(
        zoneinfo.ZoneInfo("America/Noronha"),
        dt.datetime(2000, 9, 1),
        dt.datetime(2000, 11, 1),
    )
    assert found == (dt.datetime(2000, 10, 8, 2), dt.datetime(2000, 10, 15, 1))


def test_probing_a_misaligned_window_still_finds_transitions():
    # Windows whose endpoints are not whole seconds exercise the bisection
    # guard for sub-second intervals straddling a whole second
    transition = dt.datetime(2007, 3, 11, 7)  # 02:00 EST -> 03:00 EDT
    lo = transition - dt.timedelta(seconds=1) + dt.timedelta(microseconds=1)
    for hi in [
        lo + dt.timedelta(seconds=1, microseconds=500000),
        transition + dt.timedelta(hours=1),
    ]:
        found = _probe_transitions(zoneinfo.ZoneInfo("America/New_York"), lo, hi)
        assert len(found) == 1
        assert abs(found[0] - transition) <= dt.timedelta(seconds=1)


def test_tricky_draw_falls_back_for_utc_frame_bounds():
    # Bounds inside the same DST fold have no wall-clock drawing window, so a
    # tricky draw falls back to the ordinary draw-in-UTC-and-convert path.
    tz = zoneinfo.ZoneInfo("America/New_York")
    lo = dt.datetime(2020, 11, 1, 1, 59, tzinfo=tz, fold=0)
    hi = dt.datetime(2020, 11, 1, 1, 1, tzinfo=tz, fold=1)
    strategy = unwrap_strategies(st.datetimes(lo, hi, timezones=st.just(tz)))
    # tricky selector, then the UTC wall time 2020-11-01 05:59:30 and fold
    data = ConjectureData.for_choices((True, 2020, 11, 1, 5, 59, 30, 0, 0))
    value = strategy.do_draw(data)
    assert _instant(lo) <= _instant(value) <= _instant(hi)
