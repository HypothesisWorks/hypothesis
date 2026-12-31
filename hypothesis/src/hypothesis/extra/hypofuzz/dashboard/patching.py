# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import threading
from collections import defaultdict
from collections.abc import Container, Sequence
from pathlib import Path
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any, Literal

from starlette.concurrency import run_in_threadpool

from hypothesis import __version__
from hypothesis.extra._patching import (
    get_patch_for,
    get_source,
    make_patch as _make_patch,
)
from hypothesis.extra.hypofuzz.database import Observation

if TYPE_CHECKING:
    from typing import TypeAlias

ObservationTypeT: "TypeAlias" = Literal["covering", "failing"]
PatchTypeT: "TypeAlias" = Literal["covering", "failing", "all"]

VIA = {"covering": "covering example", "failing": "discovered failure"}
# the types of example in each type of patch
PATCH_TYPES: dict[PatchTypeT, tuple[ObservationTypeT, ...]] = {
    "covering": ("covering",),
    "failing": ("failing",),
    "all": ("failing", "covering"),
}

# Guards everything below which we keep for each test, because we load tests,
# compute patches, and respond to requests in different threads.
_lock = threading.Lock()
# Held while computing the changes to a function, so that a second request for them
# waits instead of computing them again.
_compute_lock = threading.Lock()
# nodeid: function. Several nodeids can share a function, if it's parametrized or
# inherited, and then they also share a patch.
FUNCTIONS: dict[str, Any] = {}
# function: {observation_type: {key: representation}}. The key is (nodeid,
# representation) for covering examples, and (nodeid, status_reason) for failing
# examples so that we only keep the latest for each distinct failure.
EXAMPLES: dict[Any, dict[ObservationTypeT, dict[Any, str]]] = defaultdict(
    lambda: {"covering": {}, "failing": {}}
)
# nodeid: the types of patch which it has. Computing a patch takes longer the more
# examples there are, up to several seconds, and we may add hundreds of examples for
# each time that someone looks at the patch - so in the background we only find out
# whether there is a patch at all, from a single example, and we compute the whole
# thing when asked for it.
AVAILABLE: dict[str, set[ObservationTypeT]] = defaultdict(set)
# (function, patch_type): ((source, examples), triple), so that we only recompute the
# changes to functions with new examples, or which someone has edited.
TRIPLES: dict[tuple[Any, PatchTypeT], tuple[Any, tuple[str, str, str] | None]] = {}
_queue: Queue[tuple[Any, str, Observation, ObservationTypeT]] = Queue()
_thread: threading.Thread | None = None


def add_patch(
    *,
    test_function: Any,
    nodeid: str,
    observation: Observation,
    observation_type: ObservationTypeT,
) -> None:
    representation = observation.representation
    key = (
        nodeid,
        (
            representation
            if observation_type == "covering"
            else observation.status_reason
        ),
    )
    with _lock:
        FUNCTIONS[nodeid] = test_function
        EXAMPLES[test_function][observation_type][key] = representation
    _queue.put((test_function, nodeid, observation, observation_type))


def discard_examples(
    nodeid: str, observation_type: ObservationTypeT, *, keep: Container[str]
) -> None:
    """Forget any examples of this test and type which aren't in ``keep``: the
    representations of covering examples, or status_reasons of failing examples."""
    with _lock:
        if nodeid not in FUNCTIONS:
            return
        examples = EXAMPLES[FUNCTIONS[nodeid]][observation_type]
        for key in list(examples):
            if key[0] == nodeid and key[1] not in keep:
                del examples[key]
        if not any(key[0] == nodeid for key in examples):
            AVAILABLE[nodeid].discard(observation_type)


def _get_triple(
    function: Any, examples: Sequence[tuple[str, str]], patch_type: PatchTypeT
) -> tuple[str, str, str] | None:
    # The covering examples in a patch replace those from any earlier patch, because
    # HypoFuzz finds a set of covering examples without running the explicit ones.
    strip_via = () if patch_type == "failing" else (VIA["covering"],)
    return get_patch_for(function, examples, strip_via=strip_via)


def _format_patch(
    triples: Sequence[tuple[str, str, str] | None], patch_type: PatchTypeT
) -> str | None:
    changes = [triple for triple in triples if triple is not None]
    if not changes:
        return None
    patch = _make_patch(
        changes,
        msg=f"add {' and '.join(PATCH_TYPES[patch_type])} examples",
        author=f"HypoFuzz {__version__} <no-reply@hypofuzz.com>",
    )
    # there's nothing to change if the source already has all of these examples
    return patch if "\n@@ " in patch else None


def _check_for_patch(
    test_function: Any,
    nodeid: str,
    observation: Observation,
    observation_type: ObservationTypeT,
) -> None:
    with _lock:
        if observation_type in AVAILABLE[nodeid]:
            return
    examples = [(observation.representation, VIA[observation_type])]
    triple = _get_triple(test_function, examples, observation_type)
    if _format_patch([triple], observation_type) is not None:
        with _lock:
            # it might have been discarded while it was in the queue
            if any(
                key[0] == nodeid for key in EXAMPLES[test_function][observation_type]
            ):
                AVAILABLE[nodeid].add(observation_type)


def _worker() -> None:
    # TODO We might optimize this by checking each function ahead of time for known
    # reasons why a patch would fail, for instance using st.data in the signature,
    # and then early-returning here before calling get_patch_for.
    while True:
        try:
            item = _queue.get(timeout=1.0)
        except Empty:
            continue
        _check_for_patch(*item)
        _queue.task_done()


def check_pending_patches() -> None:
    """Find out which tests in the queue have patches, from this thread.

    This is for when there is no patching thread to do it in the background.
    """
    while True:
        try:
            item = _queue.get_nowait()
        except Empty:
            break
        _check_for_patch(*item)
        _queue.task_done()


def start_patching_thread() -> None:
    global _thread
    assert _thread is None

    _thread = threading.Thread(target=_worker, daemon=True)
    _thread.start()


def _whole_triple(function: Any, patch_type: PatchTypeT) -> tuple[str, str, str] | None:
    key = (function, patch_type)
    with _compute_lock:
        with _lock:
            # Put simpler examples first, using their length as a heuristic, and then
            # sort alphabetically so the order doesn't depend on when we found them.
            examples = [
                (example, VIA[observation_type])
                for observation_type in PATCH_TYPES[patch_type]
                for example in sorted(
                    set(EXAMPLES[function][observation_type].values()),
                    key=lambda e: (len(e), e),
                )
            ]
        state = (get_source(function), examples)
        if key not in TRIPLES or TRIPLES[key][0] != state:
            TRIPLES[key] = (state, _get_triple(function, examples, patch_type))
        return TRIPLES[key][1]


def make_patch(patch_type: PatchTypeT, nodeid: str | None = None) -> str | None:
    """A single patch for every test, or for only the test ``nodeid``."""
    with _lock:
        functions = [
            function
            for function in EXAMPLES
            if nodeid is None or function is FUNCTIONS.get(nodeid)
        ]
    triples = [_whole_triple(function, patch_type) for function in functions]
    if nodeid is None:
        # `git apply` would refuse the whole patch if it included these
        triples = [t for t in triples if t and not Path(t[0]).is_absolute()]
    return _format_patch(triples, patch_type)


def available_patches() -> dict[str, list[ObservationTypeT]]:
    """The types of patch for each test which has any, by nodeid."""
    with _lock:
        return {
            # in the order that we display them
            nodeid: [t for t in PATCH_TYPES["all"] if t in types]
            for nodeid, types in AVAILABLE.items()
            if types
        }


async def patch_for_request(patch_type: PatchTypeT, nodeid: str | None) -> str | None:
    if _thread is None:
        # we might be somewhere without threads, see inprocess.py
        return make_patch(patch_type, nodeid)
    return await run_in_threadpool(make_patch, patch_type, nodeid)
