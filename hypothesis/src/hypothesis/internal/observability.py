# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Observability tools to spit out analysis-ready tables, one row per test case."""

import base64
import dataclasses
import json
import math
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from enum import IntFlag
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    Optional,
    TypeAlias,
    Union,
    cast,
)

from hypothesis.configuration import storage_directory
from hypothesis.internal.conjecture.choice import (
    BooleanConstraints,
    BytesConstraints,
    ChoiceConstraintsT,
    ChoiceNode,
    ChoiceT,
    ChoiceTypeT,
    FloatConstraints,
    IntegerConstraints,
    StringConstraints,
)
from hypothesis.internal.escalation import InterestingOrigin
from hypothesis.internal.floats import float_to_int
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.utils.deprecation import note_deprecation

if TYPE_CHECKING:
    from hypothesis.internal.branches import Branch
    from hypothesis.internal.conjecture.data import ConjectureData, Spans, Status


Observation: TypeAlias = Union["InfoObservation", "TestCaseObservation"]
CallbackThreadT: TypeAlias = Callable[[Observation], None]
# for all_threads=True, we pass the thread id as well.
CallbackAllThreadsT: TypeAlias = Callable[[Observation, int], None]
CallbackT: TypeAlias = CallbackThreadT | CallbackAllThreadsT

# thread_id: list[callback]
_callbacks: dict[int | None, list[CallbackThreadT]] = {}
# callbacks where all_threads=True was set
_callbacks_all_threads: list[CallbackAllThreadsT] = []


_WROTE_TO: set[Path] = set()
_deliver_to_file_queues: dict[Path, tuple[Lock, deque[bytes]]] = {}
_deliver_to_file_queues_lock = Lock()
_evicted_old_observations = False


def _evict_old_observations(observed_dir: Path) -> None:
    # Remove files more than a week old, to cap the size on disk
    max_age = (date.today() - timedelta(days=8)).isoformat()
    for p in observed_dir.glob("*.jsonl"):
        if p.stem < max_age:
            p.unlink(missing_ok=True)


def deliver_to_file(observation: Observation) -> None:  # pragma: no cover
    """
    The default |observability| callback, which writes each observation to a
    `jsonlines <https://jsonlines.org/>`_ file in the ``.hypothesis/observed``
    directory.

    This callback is thread-safe. Like any observability callback, it may be
    invoked concurrently from every thread which runs tests; custom callbacks
    are responsible for their own thread-safety.
    """
    global _evicted_old_observations
    from hypothesis.strategies._internal.utils import to_jsonable

    kind = "testcases" if observation.type == "test_case" else "info"
    observed_dir = storage_directory("observed")
    if not _evicted_old_observations:
        _evicted_old_observations = True
        _evict_old_observations(observed_dir.path)
    observed_dir.create_if_missing()
    observation_p = observed_dir.path / f"{date.today().isoformat()}_{kind}.jsonl"
    _WROTE_TO.add(observation_p)

    observation_bytes = (
        json.dumps(to_jsonable(observation, avoid_realization=False)) + "\n"
    ).encode()

    if (state := _deliver_to_file_queues.get(observation_p)) is None:
        with _deliver_to_file_queues_lock:
            state = _deliver_to_file_queues.setdefault(observation_p, (Lock(), deque()))
    lock, queue = state

    # We want this to be cheap in both single-threaded and contended
    # multithreaded setups, without a dedicated writer thread. So each caller
    # enqueues its observation, and then writes out the queue if nobody else is
    # currently doing so. Re-checking the queue after releasing the lock means
    # that an observation enqueued just as the previous writer finished is
    # never left behind.
    queue.append(observation_bytes)
    while queue and lock.acquire(blocking=False):
        try:
            with observation_p.open(mode="ab") as f:
                while queue:
                    f.write(queue.popleft())
        finally:
            lock.release()


class Coverage(IntFlag):
    """
    Which coverage information to collect, for |ObservabilityConfig|.
    ``False`` and ``True`` are shorthand for ``NONE`` and ``LINES``, and
    ``LINES | BRANCHES`` collects both.

    ``BRANCHES`` collects the set of branches taken by each test case, as
    ``observation.metadata.coverage_branches``. That set is designed to be
    cheap to collect for every test case, and is not included when an
    observation is serialized.
    """

    NONE = 0
    LINES = 1
    BRANCHES = 2


@dataclass(slots=True, frozen=True)
class ObservabilityConfig:
    """
    Fine-grained configuration for the |settings.observability| setting.

    .. warning::

        This class is not yet stable, and may change in a minor release
        without a deprecation period. For example, the boolean attributes
        may generalize to enums - distinguishing line and branch coverage, or
        choice values from choice nodes. ``settings(observability=True)`` is
        stable, and is the best way to enable observability unless you need
        the options here.

    Parameters
    ----------

    coverage : bool
        Whether to include the ``coverage`` field in test case observations.
        Defaults to ``True``. Coverage collection may be slow on Python 3.11
        and earlier.
    choices : bool
        Whether to include the ``metadata.choice_nodes`` and
        ``metadata.choice_spans`` fields in test case observations. Defaults
        to ``False``, as they can be a substantial amount of data.
    callbacks : tuple[Callable, ...]
        The callbacks to deliver each observation to. Defaults to
        ``(deliver_to_file,)``, which writes observations to the
        ``.hypothesis/observed`` directory.

        Callbacks are invoked synchronously, on the thread which ran the test
        case. If tests run on more than one thread, a callback may therefore
        be invoked concurrently from several threads, and is responsible for
        its own thread-safety - as |deliver_to_file| is.
    """

    coverage: bool | Coverage = True
    choices: bool = False
    callbacks: tuple[CallbackThreadT, ...] = (deliver_to_file,)

    def __post_init__(self) -> None:
        # accept any iterable of callbacks, e.g. a list
        object.__setattr__(self, "callbacks", tuple(self.callbacks))

    def __or__(self, other: "ObservabilityConfig | None") -> "ObservabilityConfig":
        """
        The union of two configs collects the union of what either config
        collects, and delivers to the callbacks of both.
        """
        if other is None:
            return self
        if not isinstance(other, ObservabilityConfig):
            return NotImplemented
        return ObservabilityConfig(
            coverage=Coverage(self.coverage) | Coverage(other.coverage),
            choices=self.choices or other.choices,
            callbacks=self.callbacks
            + tuple(f for f in other.callbacks if f not in self.callbacks),
        )

    __ror__ = __or__

    @classmethod
    def current(cls) -> "ObservabilityConfig | None":
        """
        The observability configuration in effect for newly-created test cases,
        or ``None`` if observability is disabled.

        This is |settings.observability|, unioned with a config derived from
        the legacy callback registry and the ``OBSERVABILITY_COLLECT_COVERAGE``
        and ``OBSERVABILITY_CHOICES`` globals, if any legacy callbacks are
        registered.
        """
        from hypothesis._settings import settings

        config = settings().observability
        if _callbacks or _callbacks_all_threads:
            legacy = cls(
                coverage=OBSERVABILITY_COLLECT_COVERAGE,
                choices=OBSERVABILITY_CHOICES,
                callbacks=(),
            )
            config = legacy | config
        return config


@dataclass(slots=True, frozen=False)
class PredicateCounts:
    satisfied: int = 0
    unsatisfied: int = 0

    def update_count(self, *, condition: bool) -> None:
        if condition:
            self.satisfied += 1
        else:
            self.unsatisfied += 1


def _choice_to_json(choice: ChoiceT | None) -> Any:
    if choice is None:
        return None
    # see the note on the same check in to_jsonable for why we cast large
    # integers to floats.
    if (
        isinstance(choice, int)
        and not isinstance(choice, bool)
        and abs(choice) >= 2**63
    ):
        return ["integer", str(choice)]
    elif isinstance(choice, bytes):
        return ["bytes", base64.b64encode(choice).decode()]
    elif isinstance(choice, float) and math.isnan(choice):
        # handle nonstandard nan bit patterns. We don't need to do this for -0.0
        # vs 0.0 since json doesn't normalize -0.0 to 0.0.
        return ["float", float_to_int(choice)]
    return choice


def choices_to_json(choices: tuple[ChoiceT, ...]) -> list[Any]:
    return [_choice_to_json(choice) for choice in choices]


def _constraints_to_json(
    choice_type: ChoiceTypeT, constraints: ChoiceConstraintsT
) -> dict[str, Any]:
    constraints = constraints.copy()
    if choice_type == "integer":
        constraints = cast(IntegerConstraints, constraints)
        return {
            "min_value": _choice_to_json(constraints["min_value"]),
            "max_value": _choice_to_json(constraints["max_value"]),
            "weights": (
                None
                if constraints["weights"] is None
                # wrap up in a list, instead of a dict, because json dicts
                # require string keys
                else [
                    (_choice_to_json(k), v) for k, v in constraints["weights"].items()
                ]
            ),
            "shrink_towards": _choice_to_json(constraints["shrink_towards"]),
        }
    elif choice_type == "float":
        constraints = cast(FloatConstraints, constraints)
        return {
            "min_value": _choice_to_json(constraints["min_value"]),
            "max_value": _choice_to_json(constraints["max_value"]),
            "allow_nan": constraints["allow_nan"],
            "smallest_nonzero_magnitude": constraints["smallest_nonzero_magnitude"],
        }
    elif choice_type == "string":
        constraints = cast(StringConstraints, constraints)
        assert isinstance(constraints["intervals"], IntervalSet)
        return {
            "intervals": constraints["intervals"].intervals,
            "min_size": _choice_to_json(constraints["min_size"]),
            "max_size": _choice_to_json(constraints["max_size"]),
        }
    elif choice_type == "bytes":
        constraints = cast(BytesConstraints, constraints)
        return {
            "min_size": _choice_to_json(constraints["min_size"]),
            "max_size": _choice_to_json(constraints["max_size"]),
        }
    elif choice_type == "boolean":
        constraints = cast(BooleanConstraints, constraints)
        return {
            "p": constraints["p"],
        }
    else:
        raise NotImplementedError(f"unknown choice type {choice_type}")


def nodes_to_json(nodes: tuple[ChoiceNode, ...]) -> list[dict[str, Any]]:
    return [
        {
            "type": node.type,
            "value": _choice_to_json(node.value),
            "constraints": _constraints_to_json(node.type, node.constraints),
            "was_forced": node.was_forced,
        }
        for node in nodes
    ]


@dataclass(slots=True, frozen=True)
class ObservationMetadata:
    traceback: str | None
    reproduction_decorator: str | None
    notes: list[str]
    predicates: dict[str, PredicateCounts]
    backend: dict[str, Any]
    sys_argv: list[str]
    os_getpid: int
    imported_at: float
    data_status: "Status"
    phase: str
    interesting_origin: InterestingOrigin | None
    status_reason_location: str | None
    choice_nodes: tuple[ChoiceNode, ...] | None
    choice_spans: Optional["Spans"]
    # only in memory: see Coverage.BRANCHES
    coverage_branches: frozenset["Branch"] | None = None

    def to_json(self) -> dict[str, Any]:
        data = {
            "traceback": self.traceback,
            "reproduction_decorator": self.reproduction_decorator,
            "notes": self.notes,
            "predicates": self.predicates,
            "backend": self.backend,
            "sys.argv": self.sys_argv,
            "os.getpid()": self.os_getpid,
            "imported_at": self.imported_at,
            "data_status": self.data_status,
            "phase": self.phase,
            "interesting_origin": self.interesting_origin,
            "status_reason_location": self.status_reason_location,
            "choice_nodes": (
                None if self.choice_nodes is None else nodes_to_json(self.choice_nodes)
            ),
            "choice_spans": (
                None
                if self.choice_spans is None
                else [
                    (
                        # span.label is an int, but cast to string to avoid conversion
                        # to float (and loss of precision) for large label values.
                        #
                        # The value of this label is opaque to consumers anyway, so its
                        # type shouldn't matter as long as it's consistent.
                        str(span.label),
                        span.start,
                        span.end,
                        span.discarded,
                    )
                    for span in self.choice_spans
                ]
            ),
        }
        # check that we didn't forget one. coverage_branches is deliberately
        # left out: it is large, and only useful in memory.
        assert len(data) == len(dataclasses.fields(self)) - 1
        return data


@dataclass(slots=True, frozen=True)
class BaseObservation:
    type: Literal["test_case", "info", "alert", "error"]
    property: str
    run_start: float


InfoObservationType = Literal["info", "alert", "error"]
TestCaseStatus = Literal["gave_up", "passed", "failed"]


@dataclass(slots=True, frozen=True)
class InfoObservation(BaseObservation):
    type: InfoObservationType
    title: str
    content: str | dict


@dataclass(slots=True, frozen=True)
class TestCaseObservation(BaseObservation):
    __test__ = False  # no! bad pytest!

    type: Literal["test_case"]
    status: TestCaseStatus
    status_reason: str
    representation: str
    arguments: dict
    how_generated: str
    features: dict
    coverage: dict[str, list[int]] | None
    timing: dict[str, float]
    metadata: ObservationMetadata


def add_observability_callback(f: CallbackT, /, *, all_threads: bool = False) -> None:
    """
    Adds ``f`` as a callback for |observability|. ``f``
    should accept one argument, which is an observation. Whenever Hypothesis
    produces a new observation, it calls each callback with that observation.

    If Hypothesis tests are being run from multiple threads, callbacks are tracked
    per-thread. In other words, ``add_observability_callback(f)`` only adds ``f``
    as an observability callback for observations produced on that thread.

    If ``all_threads=True`` is passed, ``f`` will instead be registered as a
    callback for all threads. This means it will be called for observations
    generated by all threads, not just the thread which registered ``f`` as a
    callback. In this case, ``f`` will be passed two arguments: the first is the
    observation, and the second is the integer thread id from
    :func:`python:threading.get_ident` where that observation was generated.

    We recommend against registering ``f`` as a callback for both ``all_threads=True``
    and the default ``all_threads=False``, due to unclear semantics with
    |remove_observability_callback|.
    """
    if all_threads:
        _callbacks_all_threads.append(cast(CallbackAllThreadsT, f))
        return

    thread_id = threading.get_ident()
    if thread_id not in _callbacks:
        _callbacks[thread_id] = []

    _callbacks[thread_id].append(cast(CallbackThreadT, f))


def remove_observability_callback(f: CallbackT, /) -> None:
    """
    Removes ``f`` from the |observability| callbacks.

    If ``f`` is not in the list of observability callbacks, silently do nothing.

    If running under multiple threads, ``f`` will only be removed from the
    callbacks for this thread.
    """
    if f in _callbacks_all_threads:
        _callbacks_all_threads.remove(f)

    thread_id = threading.get_ident()
    if thread_id not in _callbacks:
        return

    callbacks = _callbacks[thread_id]
    if f in callbacks:
        callbacks.remove(f)

    if not callbacks:
        del _callbacks[thread_id]


def observability_enabled() -> bool:
    """
    Returns whether or not Hypothesis considers |observability|
    to be enabled, either via |settings.observability| or by a registered
    observability callback.

    Callers might use this method to determine whether they should compute an
    expensive representation that is only used under observability, for instance
    by |alternative backends|.
    """
    from hypothesis._settings import settings

    return (
        bool(_callbacks)
        or bool(_callbacks_all_threads)
        or settings().observability is not None
    )


@contextmanager
def with_observability_callback(
    f: Callable[[Observation], None], /, *, all_threads: bool = False
) -> Generator[None, None, None]:
    """
    A simple context manager which calls |add_observability_callback| on ``f``
    when it enters and |remove_observability_callback| on ``f`` when it exits.
    """
    add_observability_callback(f, all_threads=all_threads)
    try:
        yield
    finally:
        remove_observability_callback(f)


def deliver_observation(
    observation: Observation, config: ObservabilityConfig | None = None
) -> None:
    thread_id = threading.get_ident()
    thread_callbacks = _callbacks.get(thread_id, [])

    for callback in thread_callbacks:
        callback(observation)

    for callback_all in _callbacks_all_threads:
        callback_all(observation, thread_id)

    if config is not None:
        # a callback which is also registered globally, such as a provider
        # passing its on_observation to add_observability_callback, should
        # still only receive each observation once.
        registered: list[object] = [*thread_callbacks, *_callbacks_all_threads]
        for callback in config.callbacks:
            if callback not in registered:
                callback(observation)


class _TestcaseCallbacks:
    def __bool__(self):
        self._note_deprecation()
        return bool(_callbacks)

    def _note_deprecation(self):
        note_deprecation(
            "hypothesis.internal.observability.TESTCASE_CALLBACKS is deprecated. "
            "Replace TESTCASE_CALLBACKS.append with add_observability_callback, "
            "TESTCASE_CALLBACKS.remove with remove_observability_callback, and "
            "bool(TESTCASE_CALLBACKS) with observability_enabled().",
            since="2025-08-01",
            has_codemod=False,
        )

    def append(self, f):
        self._note_deprecation()
        add_observability_callback(f)

    def remove(self, f):
        self._note_deprecation()
        remove_observability_callback(f)


#: .. warning::
#:
#:   Deprecated in favor of |add_observability_callback|,
#:   |remove_observability_callback|, and |observability_enabled|.
#:
#:   |TESTCASE_CALLBACKS| remains a thin compatibility
#:   shim which forwards ``.append``, ``.remove``, and ``bool()`` to those
#:   three methods. It is not an attempt to be fully compatible with the previous
#:   ``TESTCASE_CALLBACKS = []``, so iteration or other usages will not work
#:   anymore. Please update to using the new methods instead.
#:
#:   |TESTCASE_CALLBACKS| will eventually be removed.
TESTCASE_CALLBACKS = _TestcaseCallbacks()


def make_testcase(
    *,
    run_start: float,
    property: str,
    data: "ConjectureData",
    how_generated: str,
    representation: str = "<unknown>",
    timing: dict[str, float],
    arguments: dict | None = None,
    coverage: dict[str, list[int]] | None = None,
    coverage_branches: frozenset["Branch"] | None = None,
    phase: str | None = None,
    backend_metadata: dict[str, Any] | None = None,
    status: (
        Union[TestCaseStatus, "Status"] | None
    ) = None,  # overrides automatic calculation
    status_reason: str | None = None,  # overrides automatic calculation
    # added to calculated metadata. If keys overlap, the value from this `metadata`
    # is used
    metadata: dict[str, Any] | None = None,
) -> TestCaseObservation:
    from hypothesis.core import reproduction_decorator
    from hypothesis.internal.conjecture.data import Status

    # We should only be sending observability reports for datas that have finished
    # being modified.
    assert data.frozen

    include_choices = bool(data.observability and data.observability.choices)

    if status_reason is not None:
        pass
    elif data.interesting_origin:
        status_reason = str(data.interesting_origin)
    elif phase == "shrink" and data.status == Status.OVERRUN:
        status_reason = "exceeded size of current best test case"
    elif data.status == Status.OVERRUN:
        status_reason = (
            str(data.events.pop("gave up because", ""))
            or "exceeded maximum test case size"
        )
    else:
        status_reason = str(data.events.pop("gave up because", ""))

    status_map: dict[Status, TestCaseStatus] = {
        Status.OVERRUN: "gave_up",
        Status.INVALID: "gave_up",
        Status.VALID: "passed",
        Status.INTERESTING: "failed",
    }

    if status is not None and isinstance(status, Status):
        status = status_map[status]
    if status is None:
        status = status_map[data.status]

    status_reason_location: str | None = None
    if (origin := data.interesting_origin) is not None:
        if origin.filename is not None:
            status_reason_location = f"{origin.filename}:{origin.lineno}"
    elif status != "failed":
        status_reason_location = data.invalid_location

    metadata_fields: dict[str, Any] = {
        "traceback": data.expected_traceback,
        "reproduction_decorator": (
            reproduction_decorator(data.choices) if status == "failed" else None
        ),
        "notes": list(data.notes),
        "predicates": dict(data._observability_predicates),
        "backend": backend_metadata or {},
        "data_status": data.status,
        "phase": phase,
        "interesting_origin": data.interesting_origin,
        "status_reason_location": status_reason_location,
        "choice_nodes": data.nodes if include_choices else None,
        "choice_spans": data.spans if include_choices else None,
        "coverage_branches": coverage_branches,
        **_system_metadata(),
        # unpack last so it takes precedence for duplicate keys
        **(metadata or {}),
    }

    return TestCaseObservation(
        type="test_case",
        status=status,
        status_reason=status_reason,
        representation=representation,
        arguments={
            k.removeprefix("generate:"): v for k, v in (arguments or {}).items()
        },
        how_generated=how_generated,  # iid, mutation, etc.
        features={
            **{
                f"target:{k}".strip(":"): v for k, v in data.target_observations.items()
            },
            **data.events,
        },
        coverage=coverage,
        timing=timing,
        metadata=ObservationMetadata(**metadata_fields),
        run_start=run_start,
        property=property,
    )


_imported_at = time.time()


@lru_cache
def _system_metadata() -> dict[str, Any]:
    return {
        "sys_argv": sys.argv,
        "os_getpid": os.getpid(),
        "imported_at": _imported_at,
    }


#: .. warning::
#:
#:     Superseded by ``ObservabilityConfig(coverage=...)`` and will eventually
#:     be removed. This global now only applies to callbacks registered via
#:     the legacy |add_observability_callback| interface.
#:
#: If ``False``, do not collect coverage information when observability is enabled.
OBSERVABILITY_COLLECT_COVERAGE = (
    "HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY_NOCOVER" not in os.environ
)
#: .. warning::
#:
#:     Superseded by ``ObservabilityConfig(choices=...)`` and will eventually
#:     be removed. This global now only applies to callbacks registered via
#:     the legacy |add_observability_callback| interface.
#:
#: If ``True``, include the ``metadata.choice_nodes`` and ``metadata.choice_spans``
#: keys in test case observations.
OBSERVABILITY_CHOICES = "HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY_CHOICES" in os.environ

# The default for settings.observability, which is only ever enabled by the
# deprecated experimental environment variables. There is deliberately no
# supported environment variable for observability.
envvar_observability: ObservabilityConfig | None = None

if any(
    k.startswith("HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY") for k in os.environ
):  # pragma: no cover
    note_deprecation(
        "The HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY* environment variables are "
        "deprecated. Use settings(observability=...) instead, for example via "
        "a settings profile conditioned on an environment variable of your "
        "choice.",
        since="2026-12-15",
        has_codemod=False,
    )
    if (
        "HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY" in os.environ
        or OBSERVABILITY_COLLECT_COVERAGE is False
    ):
        envvar_observability = ObservabilityConfig(
            coverage=OBSERVABILITY_COLLECT_COVERAGE, choices=OBSERVABILITY_CHOICES
        )
