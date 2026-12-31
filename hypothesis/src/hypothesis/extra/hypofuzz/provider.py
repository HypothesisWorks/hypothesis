# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import dataclasses
import math
import time
from base64 import b64encode
from collections import Counter, deque
from collections.abc import Callable, Generator, Sequence, Set
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, IntEnum
from random import Random
from typing import Any, TypeVar, cast

from sortedcontainers import SortedList

from hypothesis import settings
from hypothesis.control import current_build_context
from hypothesis.database import BackgroundWriteDatabase
from hypothesis.extra.hypofuzz.bayes import BehaviorRate
from hypothesis.extra.hypofuzz.corpus import (
    Behavior,
    Choices,
    Corpus,
    target_scores,
)
from hypothesis.extra.hypofuzz.database import (
    ChoicesT,
    DatabaseEvent,
    DatabaseEventKey,
    FailureState,
    HypofuzzDatabase,
    Observation,
    Phase,
    Report,
    Stability,
    StatusCounts,
    test_keys_key,
)
from hypothesis.extra.hypofuzz.detection import in_hypofuzz_run
from hypothesis.extra.hypofuzz.utils import (
    environment,
    lerp,
    perf_counter,
    process_uuid,
    wall_time,
)
from hypothesis.internal.branches import TOOL_ID, Branch, Tracer
from hypothesis.internal.conjecture.choice import (
    ChoiceConstraintsT,
    ChoicesHolesT,
    ChoiceT,
    ChoiceTypeT,
    choices_size,
)
from hypothesis.internal.conjecture.data import ConjectureData, Status
from hypothesis.internal.conjecture.providers import (
    COLLECTION_DEFAULT_MAX_SIZE,
    PrimitiveProvider,
)
from hypothesis.internal.escalation import current_pytest_item
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.internal.observability import (
    Coverage,
    InfoObservation,
    ObservabilityConfig,
    TestCaseObservation,
)
from hypothesis.internal.pytest_helpers import inner_test_digest
from hypothesis.internal.reflection import (
    get_pretty_function_description,
)

T = TypeVar("T")

assert time.get_clock_info("perf_counter").monotonic, (
    "HypoFuzz relies on perf_counter being monotonic. This is guaranteed on "
    "CPython. Please open an issue if you hit this assertion."
)


def _should_save_timed_report(elapsed_time: float, last_saved_at: float) -> bool:
    # linear interpolation from 1 report/s at the start to 1 report/60s after
    # 5 minutes have passed
    increment = lerp(1, 60, min(last_saved_at / (60 * 5), 1))
    # A "timed report" is one that we expect to be discarded from the database
    # on the next saved report, but which serves as an incremental progress
    # marker for the dashboard.
    return elapsed_time > last_saved_at + increment


# How long in seconds after finding a failure we keep trying it, once it no longer
# reproduces.
FIXED_FAILURE_EXPIRY = 8 * 24 * 60 * 60


class QueuePriority(IntEnum):
    # We stop once we reproduce a failure, so start with any that we have to shrink.
    FAILURE_UNSHRUNK = 0
    FAILURE_SHRUNK = 1
    FAILURE_FIXED = 2
    # we actually want STABILITY to have higher priority than COVERING, so that
    # corpus inputs which find new covered are re-executed immediately, without
    # waiting for a scan of replaying the full corpus once and enqueuing all their
    # stability re-executions.
    #
    # Failures still take priority over stability re-executions, however.
    STABILITY = 3
    # COVERING_REPLAY is a corpus element from the initial database load. COVERING
    # is a corpus element from another worker.
    COVERING_REPLAY = 4
    COVERING = 5
    # INHERITED is a corpus element or failure from another version of this test. We
    # don't know whether it's of any use, unlike everything above.
    INHERITED = 6


# How many other versions of a test to replay inputs from. We rarely need more than one,
# because that has usually inherited whatever was useful from those before it.
MAX_INHERITED_VERSIONS = 5


class InputSource(Enum):
    """How we made an input which didn't come from the queue."""

    # every choice drawn afresh
    BLACKBOX = "blackbox"
    # an edit to an input from the corpus
    MUTATION = "mutation"


FAILURE_PRIORITIES = {
    FailureState.SHRUNK: QueuePriority.FAILURE_SHRUNK,
    FailureState.UNSHRUNK: QueuePriority.FAILURE_UNSHRUNK,
    FailureState.FIXED: QueuePriority.FAILURE_FIXED,
}


@dataclass
class State:
    choices: ChoicesHolesT
    priority: QueuePriority | None
    # None if this input is from the queue, was chosen by Hypothesis, or was made
    # before we had a corpus to mutate or to improve on a target
    source: InputSource | None
    # for measuring how long this takes, and for when it happened
    start_time: float
    timestamp: float
    save_rolling_observation: bool
    # whether to re-execute this observation for stability, or save it with
    # stability=None
    rolling_observation_stability: bool

    # Draws the choices which don't come from `choices`. Hypothesis replays
    # those itself, and only asks us for the others.
    fresh_provider: PrimitiveProvider

    branches: frozenset[Branch] | None = None
    observation: Observation | None = None
    extra_queue_data: Any | None = None


# (priority, choice sequence, extra_data)
QueueElement = tuple[QueuePriority, ChoicesT, Any | None]


def bucket_target_value(v: Any) -> Any:
    # technically, someone could do event("target", not_an_int) and get us
    # confused with a target() call. We could/should track this provenance more
    # carefully in observation.features
    if not isinstance(v, (int, float)):
        return v

    # bucket by (base 2) orders of magnitude.
    sign = math.copysign(1, v)
    bucketed = 0 if v == 0 else math.log2(abs(v))
    return sign * (int(bucketed) if math.isfinite(bucketed) else math.inf)


def bucket_features(features: dict[str, Any]) -> set[str]:
    bucketed = set()
    for k, v in features.items():
        if k.startswith(("invalid because", "Retried draw from ")):
            continue
        if k.endswith(" and had to be retried"):  # from st.recursive
            continue
        if k == "target" or k.startswith("target:"):
            v = bucket_target_value(v)
        bucketed.add(f"event:{k if v == '' else f'{k}:{v}'}")
    return bucketed


class HypofuzzProvider(PrimitiveProvider):
    # the time between rolling observations, in seconds
    ROLLING_OBSERVATION_INTERVAL: float = 1.0
    # A limit on the percentage of time which we spend in re-executing rolling
    # observations for stability, relative to self.elapsed_time. A value of 0.01
    # indicates that we should spend no more than 1% of elapsed time on observation
    # stability re-execution
    OBSERVATION_REEXECUTION_LIMIT: float = 0.02
    # We re-execute inputs with a new combination of known behaviors this many times
    # as often as a re-execution turns out to be unstable - so if that's at least one
    # in ten, we check them all.
    REEXECUTION_FACTOR: float = 10

    def __init__(
        self,
        conjecturedata: ConjectureData | None,
        /,
        database_key: bytes | None = None,
    ) -> None:
        super().__init__(conjecturedata)

        # These two attributes are incremented for every input executed,
        # regardless of origin. This tracks the *total* effort expended by this
        # worker on this test.
        #
        # These attributes are written to reports and used for coverage graph
        # display. They are NOT used for estimator state.
        self.status_counts = StatusCounts()
        self.elapsed_time: float = 0.0
        # These four attributes are incremented only for inputs which weren't from
        # the queue. This tracks the *useful* effort expended by this worker on this
        # test.
        #
        # These four attributes are not written to reports. They are used for
        # estimator state.
        #
        # Invariant: elapsed_time_mutated <= elapsed_time and
        # status_counts_mutated <= status_counts.
        self.status_counts_mutated = StatusCounts()
        self.elapsed_time_mutated: float = 0.0
        self.since_new_behavior: int = 0
        # how many behaviors were first discovered by inputs from each source,
        # where None is anything which wasn't from the queue.
        self.behaviors_by_origin: Counter[QueuePriority | None] = Counter()
        # how quickly each way of making new inputs is discovering behaviors
        self.source_rates = {source: BehaviorRate() for source in InputSource}
        # whether the last input we made was to improve on a target
        self._is_climbing = False

        self.random = Random()
        self.phase: Phase | None = None
        # if this isn't passed, we're being used from Hypothesis rather than by a
        # FuzzTarget, and compute it in _startup.
        self.database_key: bytes | None = database_key
        self.corpus: Corpus | None = None
        self.db: HypofuzzDatabase | None = None
        # the keys for other versions of this test, most recent first, and those which
        # we'll have replayed everything from once we've finished with the queue.
        self.other_keys: Sequence[bytes] = ()
        self._inheriting: set[bytes] = set()

        self._choices_queue: SortedList[QueueElement] = SortedList(
            key=lambda x: (x[0], choices_size(x[1]))
        )
        # on_event runs in the database listener's thread, and SortedList isn't
        # thread-safe, so it hands choices over through here.
        self._inbox: deque[tuple[QueuePriority, ChoicesT]] = deque()
        # we track the choice sequences that we loaded from the database for
        # replay, whether initially or from other workers since then, because we
        # don't want to save observations for these, even if they add new coverage
        # (which they probably will, since they were saved as corpus/failures).
        self._loaded_for_replay: set[Choices] = set()
        # and the failures, so that we only replay each of them once.
        self._received_failures: set[tuple[QueuePriority, Choices]] = set()
        # whether the last test case reproduced a failure which has already been
        # shrunk, so there's nothing more for us to do about it.
        self.reproduced_shrunk_failure = False
        # whether any other worker is running this test, which might be to shrink it
        self.is_shared: Callable[[], bool] = lambda: False

        self._last_timed_report: Report | None = None
        self._last_saved_report_at = -math.inf
        self._last_observed = -math.inf
        # per-test-case state, reset at the beginning of each test case.
        self._state: State | None = None
        self._started = False
        # we use this to ignore the _on_observation observation if we error in
        # startup
        self._errored_in_startup = False
        self.most_recent_observation: TestCaseObservation | None = None
        # how many inputs we've re-executed for stability, and how many of those had
        # different behaviors the second time.
        self.count_reexecuted: int = 0
        self.count_unstable: int = 0
        # used to limit the time spent in re-executing observations for stability.
        self._time_in_observation_stability: float = 0.0

    @property
    def ninputs(self) -> int:
        return sum(self.status_counts.values())

    @property
    def count_queued(self) -> int:
        """How many inputs we have to replay before we generate any."""
        return len(self._inbox) + len(self._choices_queue)

    def _startup(self) -> None:
        db = settings().database
        if db is None:
            self._errored_in_startup = True
            raise ValueError(
                '@settings(backend="hypofuzz") cannot be combined with '
                "@settings(database=None), because fuzzing is substantially less "
                "powerful without the ability to persist choice sequences which "
                "discover new behaviors. "
                "\n\n"
                "If you cannot use a persistent database in this test, you can "
                "also pass @settings(database=InMemoryExampleDatabase()), which "
                "will silence this error (but not persist discovered behaviors "
                "across runs)."
            )
        if not Tracer.can_trace():
            self._errored_in_startup = True
            raise RuntimeError(
                '@settings(backend="hypofuzz") cannot collect the branch coverage '
                "which tells it when an input does something new. This happens "
                "if another tool is using sys.monitoring tool id "
                f"{TOOL_ID}, and before Python 3.12 on PyPy, or if a debugger or "
                "coverage tool is using sys.settrace."
            )
        if in_hypofuzz_run():
            # we wouldn't have collected this test otherwise
            assert db is not None
            db = BackgroundWriteDatabase(db)

        self.db = HypofuzzDatabase(db)

        assert not self._started
        wrapped_test = current_build_context().wrapped_test

        if self.database_key is None:
            self.database_key = inner_test_digest(wrapped_test.hypothesis.inner_test)  # type: ignore

        # TODO this means our nodeid might be different in the
        # @settings(backend="hypofuzz") case (which uses __func__.__name__)
        # and the hypofuzz worker case (which sets the current pytest item and
        # uses the nodeid). Is that ok? It means we can't rely on there being
        # one nodeid across all reports for a database_key. Probably fine, just
        # take the latest for display?
        self.nodeid = getattr(
            current_pytest_item.value, "nodeid", None
        ) or get_pretty_function_description(wrapped_test)

        # on_event ignores anything saved before we set this, so do that before we
        # read from the database.
        self.corpus = Corpus(self.db, self.database_key)

        # restore our saved minimal covering corpus, as well as any failures to
        # replay.
        for state, priority in FAILURE_PRIORITIES.items():
            for choices in self.db.failures(state=state).fetch(self.database_key):
                observation = self.db.failure_observations(state=state).fetch(
                    self.database_key, choices
                )
                if observation is None:
                    continue
                self._enqueue(priority, choices, extra_data=(state, observation, False))
                self._received_failures.add((priority, Choices(choices)))
                self._loaded_for_replay.add(Choices(choices))

        for choices in self.db.corpus.fetch(self.database_key):
            self._enqueue(QueuePriority.COVERING_REPLAY, choices)
            self._loaded_for_replay.add(Choices(choices))

        self._inherit()

        # Report that we've started this fuzz target
        self.db.save(test_keys_key, self.database_key)
        # clear out any fatal failures now that we've successfully started this
        # test
        self.db.fatal_failures.delete(self.database_key)

        if not self._loaded_for_replay:
            # if no worker has ever worked on this test before, save an initial
            # Phase.GENERATE report, so the graph displays a point at (0, 0).
            #
            # This is a hack. We should move this to the dashboard plotting code
            # instead, by adding a virtual (0, 0) point.
            self.phase = Phase.GENERATE
            self._save_report(self._report)
            self.phase = None

        self._started = True

    def _inherit(self) -> None:
        """Replay what we found for other versions of this test, because most edits
        don't make much difference to which inputs are interesting.

        We only do this once for each version. After that, any which are useful are in
        our own corpus. The version that they're from might still be in use, e.g. on
        another branch, so leave everything there as it is.
        """
        assert self.db is not None
        assert self.database_key is not None
        done = self.db.inherited.fetch(self.database_key) | {self.database_key}
        count = 0
        inputs = set()
        for key in self.other_keys:
            if key in done | self._inheriting:
                continue
            if count == MAX_INHERITED_VERSIONS:
                break
            count += 1
            # and we don't need to look at whatever that version has replayed
            self._inheriting |= ({key} | self.db.inherited.fetch(key)) - done
            found = [
                *self.db.failures(state=FailureState.UNSHRUNK).fetch(key),
                *self.db.failures(state=FailureState.SHRUNK).fetch(key),
                *self.db.corpus.fetch(key),
            ]
            inputs |= set(map(Choices, found))
        for choices in inputs - self._loaded_for_replay:
            self._enqueue(QueuePriority.INHERITED, tuple(choices))

    def _enqueue(
        self,
        priority: QueuePriority,
        choices: ChoicesT,
        *,
        extra_data: Any | None = None,
    ) -> None:
        self._choices_queue.add((priority, choices, extra_data))

    def on_event(self, event: DatabaseEvent) -> None:
        # Some worker has found a new covering corpus element, or shrunk a failure.
        # Replay it in this worker.
        #
        # We ignore failures which are yet to be shrunk, because the worker which
        # found one is about to do that. If it's stopped first, then we'll find the
        # failure when we next refresh.
        if event.type == "save":
            if event.key is DatabaseEventKey.CORPUS:
                self._receive(QueuePriority.COVERING, event.value)
            elif event.key is DatabaseEventKey.FAILURE_SHRUNK:
                self._receive(QueuePriority.FAILURE_SHRUNK, event.value)

    def _receive(self, priority: QueuePriority, choices: ChoicesT) -> None:
        if self.corpus is None:
            # we'll load everything from the database if we start this test
            return
        key = Choices(choices)
        if priority is QueuePriority.COVERING:
            # the worker which saved this choice sequence might have been *us*,
            # or we might simply already have this choice sequence in our corpus.
            if key in self.corpus.corpus or key in self._loaded_for_replay:
                return
            self._loaded_for_replay.add(key)
        else:
            if (priority, key) in self._received_failures:
                return
            self._received_failures.add((priority, key))
        self._inbox.append((priority, choices))

    def refresh(self) -> None:
        """Read what other workers have saved from the database, in case we
        missed the event for it."""
        if self.corpus is None:
            return
        assert self.db is not None
        assert self.database_key is not None
        for choices in self.db.corpus.fetch(self.database_key):
            self._receive(QueuePriority.COVERING, choices)
        for state in [FailureState.SHRUNK, FailureState.UNSHRUNK]:
            for choices in self.db.failures(state=state).fetch(self.database_key):
                self._receive(FAILURE_PRIORITIES[state], choices)

    def _enqueue_from_inbox(self) -> None:
        assert self.db is not None
        assert self.database_key is not None
        while self._inbox:
            priority, choices = self._inbox.popleft()
            extra_data = None
            if priority is not QueuePriority.COVERING:
                state = (
                    FailureState.SHRUNK
                    if priority is QueuePriority.FAILURE_SHRUNK
                    else FailureState.UNSHRUNK
                )
                observation = self.db.failure_observations(state=state).fetch(
                    self.database_key, choices
                )
                if observation is None:
                    # look again when we next refresh, unless it has been deleted
                    self._received_failures.discard((priority, Choices(choices)))
                    continue
                extra_data = (state, observation, True)
            self._enqueue(priority, choices, extra_data=extra_data)

    def _start_phase(self, phase: Phase) -> None:
        if phase is self.phase:
            return
        if self.phase is not None:
            # don't save a report the very first time we start any phase
            self._save_report(self._report)
        self.phase = phase

    def _save_report(self, report: Report) -> None:
        assert self.database_key is not None
        assert self.corpus is not None
        assert self.db is not None

        self.db.reports.save(self.database_key, report)
        self._last_saved_report_at = self.elapsed_time

        # A timed report is just a marker of the latest status of the test. It
        # contains no critical transition information.
        #
        # If a timed report is no longer the latest report (because we just saved
        # a new report), it's no longer useful, so delete it from the db.
        if self._last_timed_report:
            self.db.reports.delete(self.database_key, self._last_timed_report)
            self._last_timed_report = None

    @property
    def _report(self) -> Report:
        assert self.phase is not None
        assert self.database_key is not None
        assert self.corpus is not None
        assert self.nodeid is not None

        return Report(
            database_key=b64encode(self.database_key).decode(),
            nodeid=self.nodeid,
            elapsed_time=self.elapsed_time,
            timestamp=wall_time(),
            worker_uuid=process_uuid(),
            status_counts=StatusCounts(self.status_counts),
            behaviors=len(self.corpus.behavior_counts),
            fingerprints=len(self.corpus.fingerprints),
            since_new_behavior=(
                None
                if (self.ninputs == 0 or self.corpus.interesting_examples)
                else self.since_new_behavior
            ),
            phase=self.phase,
        )

    @contextmanager
    def per_test_case_context_manager(self) -> Generator[None, None, None]:
        # Hypothesis collects the branches for us, because we ask for them in
        # self.observability, and we read them from the observation in
        # after_test_case. That is called by _on_observation, since we want to
        # wait until we know a few things about how the execution went.
        self.before_test_case()
        yield

    def _test_case_choices(
        self,
    ) -> tuple[ChoicesHolesT, QueuePriority | None, Any | None]:
        # return the choices for this test case. The choices might come from
        # either _choices_queue, or a mutator.

        assert self.corpus is not None
        self._enqueue_from_inbox()

        while self._choices_queue:
            priority, choices, extra_queue_data = self._choices_queue.pop(0)

            # we checked if we had this choice sequence when we put it into the
            # replay_queue on on_event, but we check again here, since we might have
            # executed it in the interim.
            if Choices(choices) in self.corpus.corpus:
                continue

            self._start_phase(
                Phase.REPLAY
                if priority in (QueuePriority.COVERING_REPLAY, QueuePriority.INHERITED)
                # don't switch out of Phase.REPLAY during stability re-executions
                # TODO also consider not switching out of replay when executing
                # queued failures?
                or (priority is QueuePriority.STABILITY and self.phase is Phase.REPLAY)
                else Phase.GENERATE
            )
            return (choices, priority, extra_queue_data)

        # inherited inputs come last, so we've now replayed them all
        assert self.db is not None
        assert self.database_key is not None
        while self._inheriting:
            self.db.inherited.save(self.database_key, self._inheriting.pop())

        # If the queue was empty, we make a new choice sequence. That might be to
        # improve on the score for a target. If not, it's either an edit to an input
        # from the corpus, or empty, which is to draw everything afresh.
        mutant = self.corpus.climb(self.random)
        self._is_climbing = bool(mutant)
        if not mutant and self._choose_source() is InputSource.MUTATION:
            start = perf_counter()
            mutant = self.corpus.mutant(self.random)
            # for a test with many behaviors, this can take longer than running it
            self.source_rates[InputSource.MUTATION].update(
                behaviors=0, seconds=perf_counter() - start
            )
        self._start_phase(Phase.GENERATE)
        return (mutant, None, None)

    def _choose_source(self) -> InputSource:
        assert self.corpus is not None
        if not self.corpus.fingerprints:
            # there's nothing to mutate yet
            return InputSource.BLACKBOX

        # We expect each source to do as well as they have between them, which is
        # worth one behavior of evidence. The constants only matter until we've
        # spent some time on this test.
        rates = self.source_rates.values()
        prior_seconds = (0.01 + sum(rate.seconds for rate in rates)) / (
            1 + sum(rate.behaviors for rate in rates)
        )
        for rate in rates:
            rate.prior_seconds = prior_seconds
        # Switching between sources is free, unlike switching between tests, so we
        # choose again for every input.
        return max(
            self.source_rates,
            key=lambda source: self.source_rates[source].sample(self.random),
        )

    def _should_save_rolling_observation(
        self, *, priority: QueuePriority | None
    ) -> bool:
        return (
            self.phase is Phase.GENERATE
            and self.elapsed_time
            > self._last_observed + self.ROLLING_OBSERVATION_INTERVAL
            # We only save rolling observations if the queue priority is None, ie the
            # input was generated via mutation. This prevents biasing towards replayed
            # choice sequences.
            and priority is None
        )

    def before_test_case(self) -> None:
        if not self._started:
            self._startup()
        self.reproduced_shrunk_failure = False

        source = None
        data = self._cd or current_build_context().data
        if data.prefix:
            # Hypothesis is replaying choices of its own, as when it runs a known
            # failure. Those are the test case, so ours can wait for the next.
            choices: ChoicesHolesT = tuple(data.prefix)
            priority = extra_queue_data = None
            self._start_phase(Phase.GENERATE)
        else:
            choices, priority, extra_queue_data = self._test_case_choices()
            data.set_prefix(choices, on_misalignment="fresh")
            assert self.corpus is not None
            # Until we have a corpus there's only one way to make an input, and the
            # first one is both slow and finds many behaviors, so it would tell us
            # nothing useful about which source is better.
            # Nor does an input which was only meant to have a better score.
            if priority is None and self.corpus.fingerprints and not self._is_climbing:
                # an empty mutant draws everything afresh, so it's not really one
                source = InputSource.MUTATION if choices else InputSource.BLACKBOX
        # We're aiming for a rolling buffer of the last n observations, downsampling
        # to one per second if we're executing more than one test case per second.
        # Decide whether to save the observation before running, so that runtime
        # doesn't bias our choice of what to observe.
        save_rolling_observation = self._should_save_rolling_observation(
            priority=priority
        )
        # Limit observations to a percentage of total runtime. If a test only
        # gets 1 exec/s, we could otherwise spend 50% of our time in replay.
        rolling_observation_stability = (
            self._time_in_observation_stability
            <= (self.elapsed_time * self.OBSERVATION_REEXECUTION_LIMIT)
            # Sanity check: dont limit under very low runtimes.
            # This is mostly for tests which monkeypatch should_save and have
            # 0 runtime overhead. But it's good in general to not make too many
            # runtime decisions until we have a reasonable sample size.
            or self.elapsed_time < 1
        )
        start = perf_counter()
        self._state = State(
            choices=choices,
            fresh_provider=ConjectureData(random=self.random).provider,
            priority=priority,
            source=source,
            start_time=start,
            timestamp=wall_time(),
            extra_queue_data=extra_queue_data,
            save_rolling_observation=save_rolling_observation,
            rolling_observation_stability=rolling_observation_stability,
        )

    @property
    def observability(self) -> ObservabilityConfig:
        # we need the choice sequence, and the branches which each test case covers.
        return ObservabilityConfig(
            coverage=Coverage.BRANCHES,
            choices=True,
            callbacks=(self._on_observation,),
        )

    def _on_observation(
        self, observation: TestCaseObservation | InfoObservation
    ) -> None:
        assert observation.type == "test_case"
        if self._errored_in_startup:
            # this is the observation for the exception we raised in _startup,
            # or for Hypothesis replaying it under the default backend. We
            # don't want to do anything here (or trigger internal assertions
            # from not finishing startup)
            return

        assert observation.property == self.nodeid
        # HypofuzzProvider doesn't use this anywhere, but we save it so FuzzWorker
        # can access it when saving failures corresponding to test framework skips.
        self.most_recent_observation = observation
        self.after_test_case(observation)

    def downgrade_failure(
        self, choices: ChoicesT, observation: Observation, *, state: FailureState
    ) -> None:
        """
        Called when this worker did not reproduce a failure. We move SHRUNK
        and UNSHRUNK failures to FIXED, and delete FIXED failures if it's been
        more than 8 days.
        """
        expired = observation.run_start + FIXED_FAILURE_EXPIRY < wall_time()
        if (
            observation.metadata.environment not in (None, environment())
            and not expired
        ):
            # This might only fail in the environment where it was found, so leave
            # it for a worker which is running there - unless it's been so long
            # that there might not be any.
            return
        if state is FailureState.UNSHRUNK and self.is_shared():
            # Whoever found this might still be shrinking it, in which case it's only
            # flaky.
            return

        assert self.db is not None
        assert self.database_key is not None

        # this failure didn't reproduce. It's either been fixed, or is flaky.
        # In either case, remove it from the db.

        if state in [FailureState.SHRUNK, FailureState.UNSHRUNK]:
            # We know whether this failure was shrunk or not as of when we
            # took it out of the db (via its priority). But I'm not confident that
            # it's not possible for another worker to move the same choice
            # sequence from unshrunk to shrunk - and failures are rare +
            # deletions cheap. Just try deleting from both.
            for failure_state in [FailureState.SHRUNK, FailureState.UNSHRUNK]:
                self.db.failures(state=failure_state).delete(
                    self.database_key,
                    choices,
                )

            # move it to the FIXED key so we still try it in the future
            self.db.failures(state=FailureState.FIXED).save(
                self.database_key, choices, observation
            )

        if state is FailureState.FIXED and expired:
            # failures are hard to find, and shrunk ones even more so. If a failure
            # does not reproduce, only delete it if it's been more than 8 days,
            # so we don't accidentally delete a useful failure.
            self.db.failures(state=FailureState.FIXED).delete(
                self.database_key,
                choices,
            )

    def _should_check_stability(self, behaviors: Set[Behavior]) -> bool:
        """Whether to re-execute an input which would change our coverage, before
        we add it to the corpus."""
        assert self.corpus is not None
        if not behaviors <= self.corpus.behavior_counts.keys():
            return True
        # This is only a new combination of behaviors, or a smaller input for one.
        # Some tests have very many of those, and adding an unstable one does little
        # harm, so check just enough of them to know whether this test is unstable.
        p_unstable = (self.count_unstable + 1) / (self.count_reexecuted + 1)
        return self.random.random() < p_unstable * self.REEXECUTION_FACTOR

    def _should_save_observation(self, observation: TestCaseObservation) -> bool:
        # don't save observations for choices we loaded from the database
        # corpus or failures. Observations are nondeterministic,
        # (via `run_start`, but also `timing`), and will end up
        # duplicating observations here.
        assert observation.metadata.choice_nodes is not None
        choices = tuple(n.value for n in observation.metadata.choice_nodes)
        return Choices(choices) not in self._loaded_for_replay

    def _save_observation(
        self, observation: TestCaseObservation, *, stability: Stability | None
    ) -> None:
        assert self.db is not None
        assert self.database_key is not None
        self.db.rolling_observations.save(
            self.database_key,
            Observation.from_hypothesis(observation, stability=stability),
            discard_over=300,
        )
        self._last_observed = self.elapsed_time

    def after_test_case(self, observation: TestCaseObservation) -> None:
        if self._state is None:
            # This is possible when the user interrupts the program with ctrl+c,
            # ie raises KeyboardInterrupt.
            # * after_test_case finishes (setting self._state = None).
            # * Hypothesis starts a new test case. It is inside of execute_once,
            #   but hasn't yet called per_test_case_context_manager, which is what
            #   calls before_test_case.
            # * KeyboardInterrupt is raised. Because we're inside the
            #   _execute_once_for_engine try/except, an observation gets delivered.
            #   But because we haven't yet entered per_test_case_context_manager,
            #   self._state is still None.
            #
            # I don't think a principled hypothesis-side fix for this is possible,
            # except maybe specially handling KeyboardInterrupt + observability.
            #
            # For the moment, we'll ignore this case in hypofuzz.
            return

        assert self._state is not None
        self._state.branches = observation.metadata.coverage_branches
        assert self._state.branches is not None
        assert self.corpus is not None
        assert self.database_key is not None
        assert self.db is not None
        assert observation.type == "test_case"
        # because self.observability asks for choices
        assert observation.metadata.choice_nodes is not None

        elapsed_time = perf_counter() - self._state.start_time
        observation = dataclasses.replace(
            observation,
            # run_start is normally relative to StateForActualGivenExecution, which we
            # reuse per FuzzTarget. Overwrite with the current timestamp for use
            # in sorting observations. This is not perfectly reliable in a
            # distributed setting, but is good enough.
            run_start=self._state.timestamp,
            # "arguments" duplicates part of the call repr in "representation".
            # We don't use this for anything, and it can be substantial in size, so
            # drop it.
            arguments={},
        )

        # TODO this is a real type error, we need to unify the Branch namedtuple
        # with the real usages of `behaviors` here
        behaviors: Set[Behavior] = self._state.branches | (  # type: ignore
            # include |event| and |target| as pseudo-branch behaviors.
            bucket_features(observation.features)
        )
        # there are multiple reasons why we might queue for stability. We
        # consolidate them all into a single re-execution.
        queue_for_stability = set()

        status = observation.metadata.data_status
        if self._state.priority in FAILURE_PRIORITIES.values():
            assert self._state.extra_queue_data is not None
            failure_state, failure, from_peer = self._state.extra_queue_data
            if status is Status.INTERESTING:
                if failure_state is FailureState.SHRUNK:
                    # if this fails for some other reason, then that's a new failure.
                    origin = observation.metadata.interesting_origin
                    self.reproduced_shrunk_failure = failure.status_reason == str(
                        origin
                    )
            elif not from_peer:
                # Someone has only just reproduced a failure from a peer, so that
                # we can't doesn't mean that it's fixed.
                self.downgrade_failure(
                    # choices from the queue never have holes in them
                    cast(ChoicesT, self._state.choices),
                    failure,
                    state=failure_state,
                )

        behaviors_before = len(self.corpus.behavior_counts)
        fingerprints_before = len(self.corpus.fingerprints)
        new_behavior = False
        new_fingerprint = False
        coverage_observation = observation
        # only add new behaviors from stable re-executions.
        # TODO if only *some* of the behaviors/fingerprints are stable,
        # we want to add just those, rather than discarding the entire
        # coverage set if anything doesn't match.
        consider_corpus_coverage = False
        if self._state.priority is QueuePriority.STABILITY:
            assert self._state.extra_queue_data is not None
            self.count_reexecuted += 1
            if behaviors != self._state.extra_queue_data["behaviors"]:
                self.count_unstable += 1
            if "covering" in self._state.extra_queue_data["reasons"]:
                if (
                    behaviors == self._state.extra_queue_data["behaviors"]
                    and observation.metadata.data_status is Status.VALID
                ):
                    # make sure to save the observation from the original execution,
                    # not the re-execution. The re-execution is just to make sure the
                    # coverage is not flaky. Everything else should use the original
                    # execution.
                    coverage_observation = self._state.extra_queue_data["observation"]
                    consider_corpus_coverage = True
            if (
                "target" in self._state.extra_queue_data["reasons"]
                and status is Status.VALID
            ):
                original = self._state.extra_queue_data["observation"]
                # A score might be noisy, such as the time that something took, and
                # we don't want to be stuck with one which was only good luck.
                replayed_scores = target_scores(observation)
                self.corpus.consider_targets(
                    {
                        label: min(score, replayed_scores[label])
                        for label, score in target_scores(original).items()
                        if label in replayed_scores
                    },
                    behaviors & self._state.extra_queue_data["behaviors"],
                    observation=original,
                    save_observation=self._should_save_observation(original),
                )
            if "observation" in self._state.extra_queue_data["reasons"]:
                self._save_observation(
                    # Use the observation from the original execution, not this
                    # re-execution. The re-execution is just to check for stability.
                    self._state.extra_queue_data["observation"],
                    stability=(
                        Stability.STABLE
                        if behaviors == self._state.extra_queue_data["behaviors"]
                        else Stability.UNSTABLE
                    ),
                )
                self._time_in_observation_stability += elapsed_time

        else:
            improves_target = self.corpus.would_improve_target(
                behaviors, observation=observation
            )
            if improves_target:
                queue_for_stability.add("target")
            if self.corpus.would_change_coverage(behaviors, observation=observation):
                if (
                    status is Status.VALID
                    # in which case we'll re-execute it regardless
                    and not improves_target
                    and not (
                        self._state.save_rolling_observation
                        and self._state.rolling_observation_stability
                    )
                    and not self._should_check_stability(behaviors)
                ):
                    consider_corpus_coverage = True
                else:
                    # if the replay has the same behaviors and fingerprint,
                    # add to corpus on that iteration. if unstable, enqueue again to
                    # determine stable vs pseudostable vs unstable (due to caching
                    # behavior etc). don't add coverage to the corpus this time around.
                    # We'll do that when re-executing for stability.
                    queue_for_stability.add("covering")

        if consider_corpus_coverage:
            self.corpus.consider_coverage(
                behaviors,
                observation=coverage_observation,
                save_observation=self._should_save_observation(coverage_observation),
            )
            discovered = len(self.corpus.behavior_counts) - behaviors_before
            new_behavior = discovered > 0
            new_fingerprint = fingerprints_before != len(self.corpus.fingerprints)
            if new_behavior:
                # we always re-execute for these, so the queue knows where they're from
                assert self._state.extra_queue_data is not None
                self.behaviors_by_origin[
                    self._state.extra_queue_data["origin"]
                ] += discovered
                source = self._state.extra_queue_data["source"]
                if source is not None:
                    # we counted the time this took when we first ran it
                    self.source_rates[source].update(behaviors=discovered, seconds=0)
                self.since_new_behavior = 0

        # always consider executions for failures in the corpus, regardless of
        # stability status / replaying for stability. We still want to report
        # flaky / unstable failures, unlike flaky / unstable coverage.
        self.corpus.consider_failure(
            observation, save=not self.reproduced_shrunk_failure
        )

        self.elapsed_time += elapsed_time
        self.status_counts[status] += 1
        if self._state.source is not None:
            self.source_rates[self._state.source].update(
                behaviors=0, seconds=elapsed_time
            )
        if self._state.priority is None:
            # this was a "useful" / mutated / not-replayed-from-a-queue input.
            self.elapsed_time_mutated += elapsed_time
            self.status_counts_mutated[status] += 1
            # we only count new behaviors when executing for stability, in which
            # case priority would be QueuePriority.STABILITY. This means that
            # our metrics are one input behind in the stable case, but also that
            # we don't reset to 0 in the unstable case.
            assert not new_behavior
            self.since_new_behavior += 1
            if (
                not consider_corpus_coverage
                and not self.corpus.would_change_coverage(
                    behaviors, observation=observation
                )
                and observation.metadata.data_status >= Status.VALID
            ):
                # * If an input had new or improved coverage, then it was already
                #   considered for coverage, which already updated behavior counts,
                #   or will be once we have re-executed it.
                # * If an input does not have new or improved coverage, then we
                #   still want to update the behavior counts for the observed
                #   behaviors. We do so here.
                assert behaviors <= set(self.corpus.behavior_counts)
                self.corpus.behavior_counts.update(behaviors)

            assert self.elapsed_time_mutated <= self.elapsed_time
            assert self.status_counts_mutated <= self.status_counts

        if new_behavior or new_fingerprint:
            self._save_report(self._report)
        elif _should_save_timed_report(self.elapsed_time, self._last_saved_report_at):
            report = self._report
            self._save_report(report)
            self._last_timed_report = report

        if self._state.save_rolling_observation:
            if self._state.rolling_observation_stability:
                # we don't save the observation yet. we do that once we know whether
                # it's stable or not on the reexecution.
                queue_for_stability.add("observation")
            else:
                # if we aren't re-executing for stability, for instance because
                # we've gone over overhead cap for observation stability, we
                # instead save an observation without re-executing, with an
                # unknown stability status.
                self._save_observation(observation, stability=None)

        if queue_for_stability:
            assert observation.metadata.choice_nodes is not None
            self._enqueue(
                QueuePriority.STABILITY,
                choices=tuple(n.value for n in observation.metadata.choice_nodes),
                extra_data={
                    "observation": observation,
                    "behaviors": behaviors,
                    "reasons": queue_for_stability,
                    "origin": self._state.priority,
                    "source": self._state.source,
                },
            )

        self._state = None

    def _fresh_choice(
        self, choice_type: ChoiceTypeT, constraints: ChoiceConstraintsT
    ) -> ChoiceT:
        assert self._state is not None
        draw = getattr(self._state.fresh_provider, f"draw_{choice_type}")
        return cast(ChoiceT, draw(**constraints))

    def draw_boolean(
        self,
        p: float = 0.5,
    ) -> bool:
        choice = self._fresh_choice("boolean", {"p": p})
        assert isinstance(choice, bool)
        return choice

    def draw_integer(
        self,
        min_value: int | None = None,
        max_value: int | None = None,
        *,
        # weights are for choosing an element index from a bounded range
        weights: dict[int, float] | None = None,
        shrink_towards: int = 0,
    ) -> int:
        choice = self._fresh_choice(
            "integer",
            {
                "min_value": min_value,
                "max_value": max_value,
                "weights": weights,
                "shrink_towards": shrink_towards,
            },
        )
        assert isinstance(choice, int)
        return choice

    def draw_float(
        self,
        *,
        min_value: float = -math.inf,
        max_value: float = math.inf,
        allow_nan: bool = True,
        smallest_nonzero_magnitude: float,
    ) -> float:
        choice = self._fresh_choice(
            "float",
            {
                "min_value": min_value,
                "max_value": max_value,
                "allow_nan": allow_nan,
                "smallest_nonzero_magnitude": smallest_nonzero_magnitude,
            },
        )
        assert isinstance(choice, float)
        return choice

    def draw_string(
        self,
        intervals: IntervalSet,
        *,
        min_size: int = 0,
        max_size: int = COLLECTION_DEFAULT_MAX_SIZE,
    ) -> str:
        choice = self._fresh_choice(
            "string",
            {"intervals": intervals, "min_size": min_size, "max_size": max_size},
        )
        assert isinstance(choice, str)
        return choice

    def draw_bytes(
        self,
        min_size: int = 0,
        max_size: int = COLLECTION_DEFAULT_MAX_SIZE,
    ) -> bytes:
        choice = self._fresh_choice(
            "bytes", {"min_size": min_size, "max_size": max_size}
        )
        assert isinstance(choice, bytes)
        return choice
