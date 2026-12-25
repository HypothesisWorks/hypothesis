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
from collections.abc import Sequence
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any, Literal

from sortedcontainers import SortedList
from starlette.concurrency import run_in_threadpool

from hypothesis import __version__
from hypothesis.extra._patching import get_patch_for, make_patch as _make_patch
from hypothesis.extra.hypofuzz.database import Observation

if TYPE_CHECKING:
    from typing import TypeAlias

# we have a two tiered structure.
# * First, we store the list of test case reprs corresponding to the list of
#   @examples.
# * Each time we add a new such input, we compute the new patch for the entire
#   list.

# nodeid: {
#   "covering": list[observation.representation],
#   "failing": list[observation.representation],
# }
#
# We sort by string length, as a heuristic for putting simpler examples first in
# the patch.
# Guards everything below which we keep for each test, because we load tests,
# compute patches, and respond to requests in different threads.
_lock = threading.Lock()
# Held while computing a whole patch, so that a second request for it waits
# instead of getting the outdated one.
_compute_lock = threading.Lock()
EXAMPLES: dict[str, dict[str, SortedList[str]]] = defaultdict(
    lambda: {"covering": SortedList(key=len), "failing": SortedList(key=len)}
)
PATCHES: dict[str, dict[str, str | None]] = defaultdict(
    lambda: {"covering": None, "failing": None}
)
# Patches which don't have all of our examples yet. Computing one takes longer
# the more examples there are, up to several seconds, and we may add hundreds
# of examples for each time that someone looks at the patch - so in the
# background we only find out whether there is a patch at all, from a single
# example, and we compute the whole thing when asked for it.
OUTDATED: dict[tuple[str, "ObservationTypeT"], Any] = {}
VIA = {"covering": "covering example", "failing": "discovered failure"}
COMMIT_MESSAGE = {
    "covering": "add covering examples",
    "failing": "add failing examples",
}

ObservationTypeT: "TypeAlias" = Literal["covering", "failing"]
_queue: Queue[tuple[Any, str, Observation, ObservationTypeT]] = Queue()
_thread: threading.Thread | None = None


def add_patch(
    *,
    test_function: Any,
    nodeid: str,
    observation: Observation,
    observation_type: ObservationTypeT,
) -> None:
    with _lock:
        EXAMPLES[nodeid][observation_type].add(observation.representation)
        OUTDATED[nodeid, observation_type] = test_function
    _queue.put((test_function, nodeid, observation, observation_type))


def make_patch(
    function: Any, examples: Sequence[str], observation_type: ObservationTypeT
) -> str | None:
    via = VIA[observation_type]
    triple = get_patch_for(function, examples=[(example, via) for example in examples])
    if triple is None:
        return None

    commit_message = COMMIT_MESSAGE[observation_type]
    return _make_patch(
        (triple,),
        msg=commit_message,
        author=f"HypoFuzz {__version__} <no-reply@hypofuzz.com>",
    )


def _check_for_patch(
    test_function: Any,
    nodeid: str,
    observation: Observation,
    observation_type: ObservationTypeT,
) -> None:
    with _lock:
        if PATCHES[nodeid][observation_type] is not None:
            return
    patch = make_patch(test_function, [observation.representation], observation_type)
    with _lock:
        # unless we were asked for the whole patch in the meantime
        if PATCHES[nodeid][observation_type] is None:
            PATCHES[nodeid][observation_type] = patch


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


def _up_to_date_patch(nodeid: str, observation_type: ObservationTypeT) -> str | None:
    with _compute_lock:
        with _lock:
            test_function = OUTDATED.pop((nodeid, observation_type), None)
            examples = list(EXAMPLES[nodeid][observation_type])
        if test_function is not None:
            patch = make_patch(test_function, examples, observation_type)
            with _lock:
                PATCHES[nodeid][observation_type] = patch
        with _lock:
            return PATCHES[nodeid][observation_type]


def failing_patch(nodeid: str) -> str | None:
    return _up_to_date_patch(nodeid, "failing")


def covering_patch(nodeid: str) -> str | None:
    return _up_to_date_patch(nodeid, "covering")


def available_patches() -> list[str]:
    """The nodeids of tests with a patch."""
    with _lock:
        return [nodeid for nodeid, patches in PATCHES.items() if any(patches.values())]


async def patches_for(nodeid: str) -> dict[str, str | None]:
    def compute() -> dict[str, str | None]:
        return {"failing": failing_patch(nodeid), "covering": covering_patch(nodeid)}

    if _thread is None:
        # we might be somewhere without threads, see inprocess.py
        return compute()
    return await run_in_threadpool(compute)
