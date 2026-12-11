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
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import timedelta
from random import Random
from typing import Any

from hypothesis import HealthCheck, Phase, Verbosity, given, settings
from hypothesis.control import current_build_context
from hypothesis.core import StateForActualGivenExecution, process_arguments_to_given
from hypothesis.extra.hypofuzz.bayes import SwitchCost
from hypothesis.extra.hypofuzz.database import ChoicesT
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.engine import ConjectureRunner
from hypothesis.internal.conjecture.providers import (
    AVAILABLE_PROVIDERS,
    PrimitiveProvider,
)
from hypothesis.internal.escalation import InterestingOrigin
from hypothesis.internal.reflection import get_signature

BACKEND = "crosshair"
PATH_TIMEOUT = timedelta(seconds=1)


def solver_available() -> bool:
    if BACKEND not in AVAILABLE_PROVIDERS:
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


_MATCHED = InterestingOrigin(AssertionError, __file__, 0, (), ())


class _SessionOver(BaseException):
    pass


@contextmanager
def _time_limit(seconds: float) -> Generator[list[bool], None, None]:
    """Raise _SessionOver in this (the main) thread after ``seconds``.

    The solver's own timeouts are per path and per query, and it can spend
    minutes on the many queries needed to realize the choices for one test
    case. We can't interrupt it from inside our test function, and so use a
    signal - repeating, in case something catches the exception and carries on.
    """

    expired: list[bool] = []

    def handler(signum: int, frame: Any) -> None:
        expired.append(True)
        raise _SessionOver

    previous = signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, seconds, 1.0)
    try:
        yield expired
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class Solver:
    """Runs time-boxed solver sessions against a single test.

    The provider instance is kept across sessions, so that each session
    continues exploring from where the last one stopped instead of solving for
    the same paths again.
    """

    def __init__(self, random: Random) -> None:
        self.random = random
        self.provider: PrimitiveProvider | type[PrimitiveProvider] | None = None
        # the solver has explored every path it can; more sessions are pointless.
        self.exhausted = False
        self.sessions = 0
        # the time spent in explore() and in search() respectively
        self.explore_time = 0.0
        self.search_time = 0.0
        # how long a session takes to reach its first input from the solver
        self.startup = SwitchCost()

    def run(
        self,
        test_fn: Callable[[ConjectureData], None],
        *,
        max_examples: int,
        timeout: float,
        warm_start: tuple[ChoicesT, ...] = (),
        provider: PrimitiveProvider | type[PrimitiveProvider] | None = None,
    ) -> tuple[list[ChoicesT], ConjectureRunner, bool, float]:
        start = time.perf_counter()
        started: list[ConjectureData] = []

        def execute(data: ConjectureData) -> None:
            # The engine legitimately uses the Hypothesis backend to run the
            # simplest input, and to replay failures. Generating from scratch
            # with it means that the solver has given up.
            generating = not data.prefix
            if generating:
                if runner.using_hypothesis_backend:
                    raise _SessionOver
                if not started:
                    self.startup.update(time.perf_counter() - start)
                started.append(data)
            test_fn(data)

        runner = ConjectureRunner(
            execute,
            settings=settings(
                backend=BACKEND,
                database=None,
                # This doesn't enforce a deadline on the test, because that's
                # done by test_fn's settings, but hypothesis-crosshair derives
                # its per-path and solver timeouts from it. Our sessions are
                # short, so paths should be too.
                deadline=PATH_TIMEOUT / 2,
                max_examples=max_examples,
                phases=[Phase.generate],
                suppress_health_check=list(HealthCheck),
                verbosity=Verbosity.quiet,
            ),
            random=self.random,
        )
        if provider is not None:
            runner.provider = provider
        assert not isinstance(runner.provider, type)
        for choices in warm_start:
            runner.provider.replay_choices(choices)
        try:
            with _time_limit(timeout) as expired:
                runner.run()
        except _SessionOver:
            pass
        # if we interrupted the solver at an arbitrary point, we can't trust the
        # provider's state, and start afresh next time.
        interrupted = bool(expired)

        found = [
            data.choices
            for data in started
            if data.frozen and data.choices and _is_concrete(data.choices)
        ]
        return found, runner, interrupted, time.perf_counter() - start

    def explore(
        self,
        test_fn: Callable[[ConjectureData], None],
        *,
        max_examples: int = 50,
        timeout: float = 10.0,
        warm_start: tuple[ChoicesT, ...] = (),
    ) -> list[ChoicesT]:
        """Ask the solver for inputs which take new paths through the test."""
        if self.exhausted:
            return []
        self.sessions += 1
        found, runner, interrupted, elapsed = self.run(
            test_fn,
            max_examples=max_examples,
            timeout=timeout,
            warm_start=warm_start,
            provider=self.provider,
        )
        self.explore_time += elapsed
        self.provider = None if interrupted else runner.provider
        if runner.using_hypothesis_backend or getattr(
            self.provider, "exhausted", False
        ):
            self.exhausted = True
        return found

    def search(
        self,
        strategies: dict[str, Any],
        example: dict[str, Any],
        *,
        max_examples: int = 100,
        timeout: float = 5.0,
    ) -> ChoicesT | None:
        """Search for a choice sequence which makes ``strategies`` draw
        ``example``, for values which the strategies could not invert."""

        @given(**strategies)
        def matches_example(**kwargs: Any) -> None:
            # we can't just fail an assertion, because errors raised from
            # Hypothesis' own files are treated as internal errors.
            if all(kwargs[name] == value for name, value in example.items()):
                current_build_context().data.mark_interesting(_MATCHED)

        _, _, stuff = process_arguments_to_given(
            matches_example,
            (),
            {},
            strategies,
            get_signature(matches_example).parameters,  # type: ignore
        )
        state = StateForActualGivenExecution(
            stuff,
            matches_example.hypothesis.inner_test,  # type: ignore
            settings(database=None, deadline=None, verbosity=Verbosity.quiet),
            self.random,
            matches_example,
        )
        start = time.perf_counter()
        try:
            _, runner, _, _ = self.run(
                state._execute_once_for_engine,
                max_examples=max_examples,
                timeout=timeout,
            )
        except Exception:
            # e.g. comparing against the example raised, or the solver did.
            return None
        finally:
            self.search_time += time.perf_counter() - start
        for result in runner.interesting_test_cases.values():
            return result.choices
        return None
