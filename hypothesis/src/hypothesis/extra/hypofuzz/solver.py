# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Use a solver-based Hypothesis backend to get past branches which mutation
alone is unlikely to hit.

Currently this means hypothesis-crosshair, if it is installed.  We treat the
solver as a slow but clever source of choice sequences, rather than as an
alternative way to run the test: everything it proposes is put on the usual
replay queue, and so goes through our normal coverage tracking, stability
checks, corpus, and shrinking.
"""

import signal
import threading
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from datetime import timedelta
from random import Random
from typing import Any, ClassVar

from hypothesis import HealthCheck, Phase, Verbosity, settings
from hypothesis._settings import local_settings
from hypothesis.errors import FlakyBackendFailure
from hypothesis.extra.hypofuzz.bayes import Ewma
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import ChoicesT
from hypothesis.extra.hypofuzz.utils import perf_counter
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.engine import ConjectureRunner, RunIsComplete
from hypothesis.internal.conjecture.providers import (
    AVAILABLE_PROVIDERS,
    PrimitiveProvider,
)
from hypothesis.internal.escalation import abort_exceptions_to_reraise

BACKEND = "crosshair"
# We let the solver spend this many times as long on one path as we expect an
# input to take, with a minimum because hypothesis-crosshair needs some time
# however fast the test, and let a session overrun by this many such paths
# before we hurry it up, and again before we interrupt it. These are generous,
# because cutting the solver short wastes what it has done.
PATH_TIMEOUT = 4
MIN_PATH_TIMEOUT = 1.0
HARD_LIMIT_GRACE = 5
# We stop using the solver for a test after this many sessions in a row which
# ended with an error, or with the engine giving up on the solver. A solver
# which merely finds nothing is used less and less, as our estimate of its
# rate falls.
MAX_FAILED_SESSIONS = 3


def solver_available() -> bool:
    if BACKEND not in AVAILABLE_PROVIDERS or Solver.broken:
        return False
    # we can only bound the duration of a session with an interval timer, see
    # _time_limit.
    if (
        not hasattr(signal, "setitimer")
        or threading.current_thread() is not threading.main_thread()
    ):
        return False
    try:
        import hypothesis_crosshair_provider  # noqa: F401
    except ImportError:
        return False
    return True


def _is_concrete(choices: ChoicesT) -> bool:
    return all(type(choice) in (int, float, bool, str, bytes) for choice in choices)


def _hurry_solver() -> None:
    """Have the solver give up on its current test case at the next chance it
    gets."""
    from crosshair.statespace import optional_context_statespace

    space = optional_context_statespace()
    if space is not None:
        space.abort()


class _SessionOver(BaseException):
    pass


@contextmanager
def _time_limit(seconds: float, *, patience: float) -> Generator[list[str], None, None]:
    """Stop the solver in this (the main) thread after ``seconds``.

    The solver's own timeouts are per path and per query, and it can spend
    minutes on the many queries needed to realize the choices for one test
    case. So we first hurry it up, which it can clean up after and carry on
    from. If it is still going ``patience`` seconds later we raise
    _SessionOver, which works whatever it is doing but can leave it half torn
    down - and again every ten times that, in case something caught the
    exception, but not while the solver may still be unwinding from the last.
    """
    fired: list[str] = []

    def handler(signum: int, frame: Any) -> None:
        if not fired:
            fired.append("hurried")
            _hurry_solver()
        elif len(fired) % 10 == 1:
            fired.append("interrupted")
            raise _SessionOver
        else:
            fired.append("waited")

    previous = signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, seconds, patience)
    try:
        yield fired
    finally:
        # the timer can fire while we're turning it off
        while True:
            try:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous)
                break
            except _SessionOver:  # pragma: no cover
                pass


class Solver:
    """Runs time-boxed solver sessions against a single test.

    The engine, and so the solver's provider, is kept across sessions: each
    session carries on exploring from where the last one stopped, and we only
    pay once to replay each input from our corpus into it.
    """

    # We had to interrupt the solver, and it keeps state for the whole process
    # which that can corrupt, so nothing in this process should use it again.
    broken: ClassVar[bool] = False

    def __init__(
        self, test_fn: Callable[[ConjectureData], None], random: Random
    ) -> None:
        self.test_fn = test_fn
        self.random = random
        self.runner: ConjectureRunner | None = None
        # the solver has explored every path it can; more sessions are pointless.
        self.exhausted = False
        # how many sessions in a row have failed, see MAX_FAILED_SESSIONS
        self.failed_sessions = 0
        self.explore_time = 0.0
        # How long it takes the solver to replay an input it is warm-started
        # with, and to explore a new one; and how long a session takes to
        # return after the last input.
        self.replay_cost = Ewma()
        self.time_per_input = Ewma()
        self.shutdown = Ewma()
        # the corpus inputs which the solver has been warm-started with
        self.replayed: set[Choices] = set()

    @property
    def usable(self) -> bool:
        """Whether there is any point in another session."""
        return not (
            self.exhausted or self.broken or self.failed_sessions >= MAX_FAILED_SESSIONS
        )

    def expect_inputs_to_take(self, seconds: float) -> None:
        """Guess how long the solver takes for each input, until we know."""
        if not self.replay_cost.observed:
            self.replay_cost.seconds = seconds

    @property
    def seconds_per_input(self) -> float:
        """How long we expect the solver to take to explore one new input,
        which until we've seen it do so is as long as it takes to replay one."""
        if self.time_per_input.observed:
            return self.time_per_input.seconds
        return self.replay_cost.seconds

    def switch_cost(self, warm_start: int) -> float:
        """How much of a session we expect to spend on something other than
        exploring, if it is warm-started with this many inputs. Replaying
        them is the price of exploring from the paths we already know, and
        generates nothing itself."""
        return warm_start * self.replay_cost.seconds + self.shutdown.seconds

    def explore(
        self,
        *,
        timeout: float,
        warm_start: Sequence[ChoicesT] = (),
        probe: bool = False,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> list[ChoicesT]:
        """Return inputs from the solver which take new paths through the
        test, after replaying the ``warm_start`` inputs so that it knows the
        paths they take. A ``probe`` stops after that replay: it's for finding
        out what replaying costs. We ask ``should_stop`` between test cases,
        so that a long session doesn't keep its caller from anything urgent."""
        assert self.usable
        if self.runner is None:
            try:
                self.runner = ConjectureRunner(
                    self.test_fn,
                    settings=settings(
                        backend=BACKEND,
                        database=None,
                        # we stop when we run out of time, or the solver out of
                        # paths.
                        max_examples=10**9,
                        phases=[Phase.generate],
                        suppress_health_check=list(HealthCheck),
                        verbosity=Verbosity.quiet,
                    ),
                    random=self.random,
                )
            except Exception:
                # the solver's provider is imported here, which can fail
                self.failed_sessions += 1
                return []
        runner = self.runner
        assert isinstance(runner.provider, PrimitiveProvider)
        path_timeout = max(
            MIN_PATH_TIMEOUT,
            PATH_TIMEOUT * max(self.replay_cost.seconds, self.seconds_per_input),
        )
        # This doesn't put a deadline on the test, which is up to test_fn's
        # settings, but hypothesis-crosshair allows each path twice this long.
        session = settings(
            runner.settings, deadline=timedelta(seconds=path_timeout / 2)
        )

        # When the session started, and then when the solver finished each
        # test case. We run them ourselves rather than with runner.run(),
        # which would first run the simplest input without the solver, and go
        # on generating without it once the solver was done.
        times = [perf_counter()]
        finished: list[ConjectureData] = []
        grace = HARD_LIMIT_GRACE * path_timeout
        fired: list[str] = []
        errored = False
        try:
            with (
                local_settings(session),
                _time_limit(timeout + grace, patience=grace) as fired,
            ):
                # Stopping between test cases leaves the solver in a state
                # which the next session can carry on from.
                while not (
                    runner.using_hypothesis_backend
                    or runner.interesting_test_cases
                    or perf_counter() - times[0] > timeout
                    or (probe and len(finished) >= len(warm_start))
                    or should_stop()
                ):
                    if len(finished) < len(warm_start):
                        # the solver replays this in its next test case
                        runner.provider.replay_choices(warm_start[len(finished)])
                    data = runner.new_conjecture_data([])
                    runner.test_function(data)
                    finished.append(data)
                    times.append(perf_counter())
        except (_SessionOver, RunIsComplete, FlakyBackendFailure):
            # A failure which only the solver can see is no use to us, and we
            # carry on fuzzing as we would after any other flaky failure.
            pass
        except (KeyboardInterrupt, SystemExit):
            raise
        except abort_exceptions_to_reraise():
            raise
        except BaseException:
            # An error in the solver or the engine rather than in the test,
            # which test_fn reports as a failure; or the test skipped itself.
            # Either way that's for fuzzing to find, if it's there to be found.
            errored = True
        end = perf_counter()

        replayed = min(len(warm_start), len(finished))
        explored = len(finished) - replayed
        if replayed:
            self.replay_cost.update((times[replayed] - times[0]) / replayed)
        if explored:
            self.time_per_input.update((times[-1] - times[replayed]) / explored)
        self.explore_time += times[-1] - times[replayed]
        # The engine stops using the solver when the solver says that it has
        # nothing left to explore, which it only does once it has confirmed any
        # failure it found - or when too many of its test cases are discarded.
        gave_up = runner.using_hypothesis_backend
        self.exhausted = gave_up and getattr(runner.provider, "exhausted", True)
        if "interrupted" in fired:
            Solver.broken = True
        if Solver.broken or errored or (gave_up and not self.exhausted):
            # The engine won't use this solver again, or we can't trust its
            # state, so we start afresh next time. The time we lost counts
            # against what the solver finds.
            self.failed_sessions += 1
            self.runner = None
            self.replayed.clear()
            self.explore_time += end - times[-1]
        else:
            self.failed_sessions = 0
            self.shutdown.update(end - times[-1])
            self.replayed.update(Choices(choices) for choices in warm_start[:replayed])
        # The solver explores a new path instead of replaying an input whose
        # path it has finished with, so any test case can find something.
        known = {Choices(choices) for choices in warm_start}
        return [
            data.choices
            for data in finished
            if data.choices
            and _is_concrete(data.choices)
            and Choices(data.choices) not in known
        ]
