# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import heapq
import math
import multiprocessing
import os
import platform
import sys
import time
from bisect import bisect_right
from collections.abc import Callable, Sequence
from enum import Enum
from functools import cache
from multiprocessing.process import BaseProcess
from typing import Any, TypeVar
from uuid import uuid4

T = TypeVar("T")

FUZZJSON_INF = "hypofuzz-inf-a928fa52"
FUZZJSON_NINF = "hypofuzz-ninf-a928fa52"
FUZZJSON_NAN = "hypofuzz-nan-a928fa52"


@cache
def _uuid_for(pid: int) -> str:
    return uuid4().hex


def process_uuid() -> str:
    # Not a constant, because forked workers would all inherit the same one.
    return _uuid_for(os.getpid())


@cache
def environment() -> str:
    """What a failure might be specific to, and so where we have to look for it."""
    version = ".".join(map(str, sys.version_info[:2]))
    return f"{platform.python_implementation()} {version} on {platform.system()}"


def new_process(**kwargs: Any) -> BaseProcess:
    # We collect tests again in each process. A fork of this one would have already
    # imported them, but would run conftest.py again, so that they might not have the
    # same database as the settings profile does by then.
    return multiprocessing.get_context("spawn").Process(**kwargs)


def convert_to_fuzzjson(value: Any) -> Any:
    # converts a dict intended for json.dumps into "fuzzjson", which is json but
    # with ±math.inf and math.nan replaced by unique, stable strings, so the json
    # object can be parsed by JSON.parse in javascript instead of the slower
    # JSON5.parse.

    if isinstance(value, dict):
        return {key: convert_to_fuzzjson(value) for key, value in value.items()}
    elif isinstance(value, float):
        if value == math.inf:
            return FUZZJSON_INF
        elif value == -math.inf:
            return FUZZJSON_NINF
        elif math.isnan(value):
            return FUZZJSON_NAN
        return value
    elif isinstance(value, list):
        return [convert_to_fuzzjson(item) for item in value]
    elif isinstance(value, (bool, int, str, type(None))):
        return value
    elif isinstance(value, Enum):
        return convert_to_fuzzjson(value.value)
    else:
        raise ValueError(f"unknown type {type(value)} ({value!r})")


def lerp(a: float, b: float, t: float) -> float:
    return (1 - t) * a + t * b


def k_way_merge(
    lists: Sequence[Sequence[T]], key: Callable[[T], Any] | None = None
) -> list[T]:
    # merges k sorted lists in O(nlg(k)) time, where n is the total number of
    # elements.
    #
    # NOTE: this implementation is *not* a stable sort, since the heap key
    #   (key(l[0]), i, 0)
    # falls back to i when key(l[0]) is equal.
    result: list[T] = []
    heap: list[tuple[Any, int, int]] = []
    lists = [l for l in lists if l]
    for i, l in enumerate(lists):
        heapq.heappush(heap, (key(l[0]) if key is not None else l[0], i, 0))

    while heap:
        _key, list_i, value_i = heapq.heappop(heap)
        val = lists[list_i][value_i]
        result.append(val)

        if value_i + 1 < len(lists[list_i]):
            next_value = lists[list_i][value_i + 1]
            heapq.heappush(
                heap,
                (
                    key(next_value) if key is not None else next_value,
                    list_i,
                    value_i + 1,
                ),
            )

    return result


def fast_bisect_right(
    a: Sequence[Any], x: Any, key: Callable[[Any], Any] | None = None
) -> int:
    # this case isn't really for performance, but just to make the fast case checks
    # below easier.
    if len(a) == 0:
        return 0

    # Fast case for if x is at the end or the beginning of the list. Turns logn
    # into constant time in the best case.
    if x > (a[-1] if key is None else key(a[-1])):
        return len(a)
    if x < (a[0] if key is None else key(a[0])):
        return 0
    return bisect_right(a, x, key=key)


def perf_counter(*, _perf_counter: Callable[[], float] = time.perf_counter) -> float:
    """``time.perf_counter()``, even while a test or fixture has patched it.

    freezegun also patches any module which imported the function by name, but it
    can't find the default value of an argument.
    """
    return _perf_counter()


def wall_time(*, _time: Callable[[], float] = time.time) -> float:
    """``time.time()``, even while a test or fixture has patched it."""
    return _time()
