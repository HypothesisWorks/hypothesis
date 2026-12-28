# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""
This module provides :pypi:`pytz` timezones.

.. warning::

    This extra is deprecated, and will be removed in a future version of
    Hypothesis.  Use :func:`hypothesis.strategies.timezones` instead, which
    generates timezones from the stdlib :mod:`zoneinfo` module.

    If you still need :pypi:`pytz` timezones, you can define your own strategy
    with e.g. ``st.sampled_from(pytz.all_timezones).map(pytz.timezone)``, and
    pass it to :func:`~hypothesis.strategies.datetimes` or
    :func:`~hypothesis.strategies.times`.
"""

import datetime as dt

import pytz
from pytz.tzfile import StaticTzInfo  # type: ignore  # considered private by typeshed

from hypothesis import strategies as st
from hypothesis.strategies._internal.utils import cacheable, defines_strategy
from hypothesis.utils.deprecation import note_deprecation

__all__ = ["timezones"]


def timezones() -> st.SearchStrategy[dt.tzinfo]:
    """Any timezone in the Olsen database, as a pytz tzinfo object.

    This strategy minimises to UTC, or the smallest possible fixed
    offset, and is designed for use with :func:`hypothesis.strategies.datetimes`.

    .. warning::
        This strategy is deprecated.
        Use the :func:`hypothesis.strategies.timezones` strategy, which uses
        the stdlib :mod:`zoneinfo` module and avoids `the many footguns in pytz
        <https://blog.ganssle.io/articles/2018/03/pytz-fastest-footgun.html>`__.
    """
    note_deprecation(
        "hypothesis.extra.pytz is deprecated. Use hypothesis.strategies.timezones(), "
        "which generates zoneinfo.ZoneInfo timezones, instead.",
        since="RELEASEDAY",
        has_codemod=False,
    )
    return _timezones()


@cacheable
@defines_strategy()
def _timezones() -> st.SearchStrategy[dt.tzinfo]:
    all_timezones = [pytz.timezone(tz) for tz in pytz.all_timezones]
    # Some timezones have always had a constant offset from UTC.  This makes
    # them simpler than timezones with daylight savings, and the smaller the
    # absolute offset the simpler they are.  Of course, UTC is even simpler!
    static: list = [pytz.UTC]
    static += sorted(
        (t for t in all_timezones if isinstance(t, StaticTzInfo)),
        key=lambda tz: abs(tz.utcoffset(dt.datetime(2000, 1, 1))),
    )
    # Timezones which have changed UTC offset; best ordered by name.
    dynamic = [tz for tz in all_timezones if tz not in static]
    return st.sampled_from(static + dynamic)
