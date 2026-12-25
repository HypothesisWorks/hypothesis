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
import re
import sys
import time
from random import Random
from types import SimpleNamespace

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.configuration import StorageDirectory
from hypothesis.internal.conjecture import providers
from hypothesis.internal.conjecture.choice import choice_equal
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.providers import CONSTANTS_CACHE
from hypothesis.internal.constants_ast import Constants

from tests.common.debug import find_any
from tests.common.utils import Why, xfail_on_crosshair


# I tried using @given(st.integers()) here, but I think there is a bad interaction
# with CONSTANTS_CACHE when testing it inside of a hypothesis test.
@pytest.mark.parametrize("value", [2**20 - 50, 2**10 - 10, 129387123, -19827321, 0])
def test_can_draw_local_constants_integers(monkeypatch, value):
    # _get_local_constants normally invalidates this cache for us, but we're
    # monkeypatching it.
    CONSTANTS_CACHE.cache.clear()
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(integers={value})
    )
    find_any(st.integers(), lambda v: choice_equal(v, value))


@xfail_on_crosshair(Why.undiscovered)  # I think float_to_int is difficult for crosshair
@pytest.mark.parametrize("value", [1.2938, -1823.0239, 1e999, math.nan])
def test_can_draw_local_constants_floats(monkeypatch, value):
    CONSTANTS_CACHE.cache.clear()
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(floats={value})
    )
    find_any(st.floats(), lambda v: choice_equal(v, value))


@pytest.mark.parametrize("value", [b"abdefgh", b"a" * 50])
def test_can_draw_local_constants_bytes(monkeypatch, value):
    CONSTANTS_CACHE.cache.clear()
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(bytes={value})
    )
    find_any(st.binary(), lambda v: choice_equal(v, value))


@pytest.mark.parametrize("value", ["abdefgh", "a" * 50])
def test_can_draw_local_constants_string(monkeypatch, value):
    CONSTANTS_CACHE.cache.clear()
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(strings={value})
    )
    # we have a bunch of strings in GLOBAL_CONSTANTS, so it might take a while
    # to generate our local constant.
    find_any(
        st.text(),
        lambda v: choice_equal(v, value),
        settings=settings(max_examples=5_000),
    )


@pytest.mark.parametrize(
    "strategy, pattern",
    [
        (st.text(), r"[a-f]{3}-\d{2}"),
        (st.text(max_size=6), r"[a-f]{3}-\d{2}"),
        (st.text(alphabet="abc-0123"), r"[a-f]{3}-\d{2}"),
        (st.text(), r"(['\"])\w{3}\1"),
        (st.binary(), rb"[a-f]{3}-\d{2}"),
    ],
)
def test_can_draw_matches_for_local_patterns(monkeypatch, strategy, pattern):
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(patterns={pattern})
    )
    find_any(strategy, re.compile(pattern).fullmatch, settings(max_examples=5_000))


@pytest.mark.parametrize(
    "strategy, pattern",
    [
        (st.text("abc"), r"\d+"),  # incompatible with the alphabet
        (st.text(), r"(?<=a+)b"),  # parses, but does not compile
        (st.text(), r"a(?!b)b"),  # unsatisfiable
        (st.text(), r"(?:(a)|b)\1"),  # sometimes refers to an unmatched group
        (st.text(max_size=5), r"a{6,}"),  # too large for this strategy
        (st.text(), r"[ab]{1000}"),  # too large to generate
        (st.binary(max_size=5), rb"a{6,}"),
    ],
)
def test_ignores_patterns_we_cannot_match(monkeypatch, strategy, pattern):
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(patterns={pattern})
    )
    random = Random(0)
    for _ in range(200):
        ConjectureData(random=random).draw(strategy)


def test_mutates_matches_for_local_patterns_into_near_misses(monkeypatch):
    pattern = r"ORD-\d{4}-[A-F]{2}"
    monkeypatch.setattr(
        providers, "_get_local_constants", lambda: Constants(patterns={pattern})
    )
    find_any(
        st.text(),
        lambda s: (
            s.startswith("ORD-")
            and s.count("-") == 2
            and re.fullmatch(pattern, s) is None
        ),
        settings(max_examples=10_000),
    )


def test_actual_collection(monkeypatch, tmp_path):
    # covering test for doing some real work collecting constants. We'll fake
    # hypothesis as being the "local" module, just to get some real constant
    # collection going.

    # reset cache checks
    monkeypatch.setattr(providers, "_sys_modules_len", None)
    monkeypatch.setattr(providers, "_seen_modules", set())
    monkeypatch.setattr(providers, "is_local_module_file", lambda f: "hypothesis" in f)
    # Without monkeypatching this, this test only covers all the right lines the
    # first time it's executed, since it falls back to the cache the second time.
    # Reset to a guaranteed-empty storage directory to ensure consistent coverage.
    monkeypatch.setattr(
        "hypothesis.internal.constants_ast.storage_directory",
        lambda *names, **kwargs: StorageDirectory(
            tmp_path.joinpath(*names), home_directory=tmp_path
        ),
    )

    @given(st.integers())
    @settings(max_examples=100)
    def f(n):
        pass

    f()


def test_unhashable_sys_modules_entry(monkeypatch):
    # see https://github.com/HypothesisWorks/hypothesis/issues/4660
    monkeypatch.setattr(providers, "_sys_modules_len", None)
    monkeypatch.setattr(providers, "_seen_modules", set())
    monkeypatch.setitem(sys.modules, "_unhashable_test_mod", SimpleNamespace())

    providers._get_local_constants()


def test_scanning_new_modules_does_not_count_as_draw_time(monkeypatch):
    # Pretend that exactly one module was imported since the last scan, and
    # that looking at it is slow.
    scanned = []

    def slow_is_local_module_file(path):
        scanned.append(path)
        time.sleep(1)
        return False

    unseen = next(m for m in sys.modules.values() if getattr(m, "__file__", None))
    seen = {id(m) for m in sys.modules.values()} - {id(unseen)}
    monkeypatch.setattr(providers, "_seen_modules", seen)
    monkeypatch.setattr(providers, "_sys_modules_len", None)
    monkeypatch.setattr(providers, "is_local_module_file", slow_is_local_module_file)

    data = ConjectureData(random=Random(0))
    while not scanned:
        data.draw(st.integers(), observe_as=f"generate:{len(data.draw_times)}")
    assert unseen.__file__ in scanned
    assert sum(data.draw_times.values()) < 0.5
