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
import itertools
import math
import sys
import time
import warnings
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from random import Random
from threading import RLock
from typing import ClassVar

import pytest

from hypothesis import (
    HealthCheck,
    Verbosity,
    assume,
    errors,
    example,
    given,
    settings,
    strategies as st,
)
from hypothesis.control import current_build_context
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.errors import (
    BackendCannotProceed,
    Flaky,
    FlakyBackendFailure,
    HypothesisException,
    HypothesisWarning,
    InvalidArgument,
    Unsatisfiable,
)
from hypothesis.internal.branches import Tracer
from hypothesis.internal.compat import WINDOWS, int_to_bytes
from hypothesis.internal.conjecture.data import ConjectureData, PrimitiveProvider
from hypothesis.internal.conjecture.engine import ConjectureRunner
from hypothesis.internal.conjecture.provider_conformance import (
    constraints_strategy,
    float_constraints,
    integer_constraints,
    run_conformance_test,
    string_constraints,
)
from hypothesis.internal.conjecture.providers import (
    AVAILABLE_PROVIDERS,
    COLLECTION_DEFAULT_MAX_SIZE,
    BytestringProvider,
    with_register_backend,
)
from hypothesis.internal.floats import SIGNALING_NAN, clamp, next_down
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.internal.observability import (
    ObservabilityConfig,
    Observation,
    _callbacks,
)

from tests.common.debug import check_can_generate_examples, minimal
from tests.common.utils import (
    capture_observations,
    capture_out,
    checks_deprecated_behaviour,
)
from tests.conjecture.common import nodes


class PrngProvider(PrimitiveProvider):
    # A test-only implementation of the PrimitiveProvider interface, which uses
    # a very simple PRNG to choose each value. Dumb but efficient, and entirely
    # independent of our real backend

    def __init__(self, conjecturedata: "ConjectureData | None", /) -> None:
        super().__init__(conjecturedata)
        self.prng = Random(0)

    def draw_boolean(
        self,
        p: float = 0.5,
    ) -> bool:
        return self.prng.random() < p

    def draw_integer(
        self,
        min_value: int | None = None,
        max_value: int | None = None,
        *,
        weights: dict[int, float] | None = None,
        shrink_towards: int = 0,
    ) -> int:
        # shrink_towards is fully ignored here. It would be nice to implement
        # weights, but it's tricky to fully conform it to our
        # provider_conformance test.
        assert isinstance(shrink_towards, int)
        assert weights is None or isinstance(weights, dict)

        if min_value is None and max_value is None:
            min_value = -(2**127)
            max_value = 2**127 - 1
        elif min_value is None:
            min_value = max_value - 2**64
        elif max_value is None:
            max_value = min_value + 2**64
        return self.prng.randint(min_value, max_value)

    def draw_float(
        self,
        *,
        min_value: float = -math.inf,
        max_value: float = math.inf,
        allow_nan: bool = True,
        smallest_nonzero_magnitude: float,
    ) -> float:
        if allow_nan and self.prng.random() < 1 / 32:
            nans = [math.nan, -math.nan, SIGNALING_NAN, -SIGNALING_NAN]
            return self.prng.choice(nans)

        # small chance of inf values, if they are in bounds
        if min_value <= math.inf <= max_value and self.prng.random() < 1 / 32:
            return math.inf
        if min_value <= -math.inf <= max_value and self.prng.random() < 1 / 32:
            return -math.inf

        # get rid of infs, they cause nans if we pass them to prng.uniform
        min_value_bound = min_value
        max_value_bound = max_value
        if min_value in [-math.inf, math.inf]:
            min_value_bound = math.copysign(1, min_value) * sys.float_info.max
            # being too close to the bounds causes prng.uniform to only return
            # inf.
            min_value_bound /= 2
        if max_value in [-math.inf, math.inf]:
            max_value_bound = math.copysign(1, max_value) * sys.float_info.max
            max_value_bound /= 2

        value = self.prng.uniform(min_value_bound, max_value_bound)
        # random.uniform can in fact provide out of bounds values, e.g.
        #   random.uniform(-8.98846567431158e+307, 8.98846567431158e+307)
        # can produce math.inf, which is strictly greater than 8.98846567431158e+307
        value = clamp(min_value, value, max_value)
        if value and abs(value) < smallest_nonzero_magnitude:
            return (
                smallest_nonzero_magnitude
                if min_value <= smallest_nonzero_magnitude <= max_value
                else -smallest_nonzero_magnitude
            )
        return value

    def draw_string(
        self,
        intervals: IntervalSet,
        *,
        min_size: int = 0,
        max_size: int = COLLECTION_DEFAULT_MAX_SIZE,
    ) -> str:
        size = self.prng.randint(
            min_size, max(min_size, min(100 if max_size is None else max_size, 100))
        )
        if len(intervals) == 0:
            return ""
        return "".join(map(chr, self.prng.choices(intervals, k=size)))

    def draw_bytes(
        self,
        min_size: int = 0,
        max_size: int = COLLECTION_DEFAULT_MAX_SIZE,
    ) -> bytes:
        # cap max size for performance
        max_size = 100 if max_size is None else min(max_size, 100)
        size = self.prng.randint(min_size, max_size)
        return self.prng.randbytes(size)


_temp_register_backend_lock = RLock()


# same as with_register_backend, but adds a lock for our threading tests.
@contextmanager
def temp_register_backend(name, provider_cls):
    with _temp_register_backend_lock, with_register_backend(name, provider_cls):
        yield


@pytest.mark.parametrize(
    "strategy",
    [
        st.booleans(),
        st.integers(0, 3),
        st.floats(0, 1),
        st.text(max_size=3),
        st.binary(max_size=3),
    ],
    ids=repr,
)
def test_find_with_backend_then_convert_to_buffer_shrink_and_replay(strategy):
    db = InMemoryExampleDatabase()
    assert not db.data

    with temp_register_backend("prng", PrngProvider):

        @settings(database=db, backend="prng")
        @given(strategy)
        def test(value):
            if isinstance(value, float):
                assert value >= 0.5
            else:
                assert value

        with pytest.raises(AssertionError):
            test()

    assert db.data
    buffers = {x for x in db.data[next(iter(db.data))] if x}
    assert buffers, db.data


def test_backend_can_shrink_integers():
    with temp_register_backend("prng", PrngProvider):
        n = minimal(
            st.integers(),
            lambda n: n >= 123456,
            settings=settings(backend="prng", database=None),
        )

    assert n == 123456


def test_backend_can_shrink_bytes():
    with temp_register_backend("prng", PrngProvider):
        b = minimal(
            # this test doubles as coverage for popping draw_bytes ir nodes,
            # and that path is only taken with fixed size for the moment. can
            # be removed when we support variable length binary at the ir level.
            st.binary(min_size=2, max_size=2),
            lambda b: len(b) >= 2 and b[1] >= 10,
            settings=settings(backend="prng", database=None),
        )

    assert b == int_to_bytes(10, size=2)


def test_backend_can_shrink_strings():
    with temp_register_backend("prng", PrngProvider):
        s = minimal(
            st.text(),
            lambda s: len(s) >= 10,
            settings=settings(backend="prng", database=None),
        )

    assert len(s) == 10


def test_backend_can_shrink_booleans():
    with temp_register_backend("prng", PrngProvider):
        b = minimal(
            st.booleans(), lambda b: b, settings=settings(backend="prng", database=None)
        )

    assert b


def test_backend_can_shrink_floats():
    with temp_register_backend("prng", PrngProvider):
        f = minimal(
            st.floats(),
            lambda f: f >= 100.5,
            settings=settings(backend="prng", database=None),
        )

    assert f == 101.0


# mostly a shoehorned coverage test until the shrinker is migrated to the ir
# and calls cached_test_function with backends consistently.
@given(nodes())
def test_new_conjecture_data_with_backend(node):
    def test(data):
        getattr(data, f"draw_{node.type}")(**node.constraints)

    with temp_register_backend("prng", PrngProvider):
        runner = ConjectureRunner(test, settings=settings(backend="prng"))
        runner.cached_test_function([node.value])


# trivial provider for tests which don't care about drawn distributions.
class TrivialProvider(PrimitiveProvider):
    def draw_integer(self, *args, **constraints):
        return 1

    def draw_boolean(self, *args, **constraints):
        return True

    def draw_float(self, *args, **constraints):
        return 1.0

    def draw_bytes(self, *args, **constraints):
        return b""

    def draw_string(self, *args, **constraints):
        return ""


class InvalidLifetime(TrivialProvider):

    lifetime = "forever and a day"


def test_invalid_lifetime():
    with (
        temp_register_backend("invalid_lifetime", InvalidLifetime),
        pytest.raises(InvalidArgument),
    ):
        ConjectureRunner(lambda: True, settings=settings(backend="invalid_lifetime"))


function_lifetime_init_count = 0


class LifetimeTestFunction(TrivialProvider):
    lifetime = "test_function"

    def __init__(self, conjecturedata):
        super().__init__(conjecturedata)
        # hacky, but no easy alternative.
        global function_lifetime_init_count
        function_lifetime_init_count += 1


def test_function_lifetime():
    with temp_register_backend("lifetime_function", LifetimeTestFunction):

        @given(st.integers())
        @settings(backend="lifetime_function")
        def test_function(n):
            pass

        assert function_lifetime_init_count == 0
        test_function()
        assert function_lifetime_init_count == 1
        test_function()
        assert function_lifetime_init_count == 2


test_case_lifetime_init_count = 0


class LifetimeTestCase(TrivialProvider):
    lifetime = "test_case"

    def __init__(self, conjecturedata):
        super().__init__(conjecturedata)
        global test_case_lifetime_init_count
        test_case_lifetime_init_count += 1


def test_case_lifetime():
    test_function_count = 0

    with temp_register_backend("lifetime_case", LifetimeTestCase):

        @given(st.integers())
        @settings(backend="lifetime_case", database=InMemoryExampleDatabase())
        def test_function(n):
            nonlocal test_function_count
            test_function_count += 1

        assert test_case_lifetime_init_count == 0
        test_function()

        # we create a new provider each time we *try* to generate an input to the
        # test function, but this could be filtered out, discarded as duplicate,
        # etc. We also sometimes try predetermined inputs to the test function,
        # such as the simplest test case, which does not entail creating
        # providers. These two facts combined mean that the number of inits could be
        # anywhere reasonably close to the number of function calls.
        assert (
            test_function_count - 10
            <= test_case_lifetime_init_count
            <= test_function_count + 10
        )


def test_flaky_with_backend():
    with temp_register_backend("trivial", TrivialProvider), capture_observations():

        calls = 0

        @given(st.integers())
        @settings(backend="trivial", database=None)
        def test_function(n):
            nonlocal calls
            calls += 1
            assert n != calls % 2

        with pytest.raises(Flaky):
            test_function()


class BadRealizeProvider(TrivialProvider):
    def realize(self, value, *, for_failure=False):
        return None


def test_bad_realize():
    with temp_register_backend("bad_realize", BadRealizeProvider):

        @given(st.integers())
        @settings(backend="bad_realize")
        def test_function(n):
            pass

        with pytest.raises(
            HypothesisException,
            match=r"expected .* from BadRealizeProvider.realize",
        ):
            test_function()


class RealizeProvider(TrivialProvider):
    # self-documenting constant
    REALIZED = 42
    avoid_realization = True

    def realize(self, value, *, for_failure=False):
        if isinstance(value, int):
            return self.REALIZED
        return value


def test_realize():
    with temp_register_backend("realize", RealizeProvider):
        values = []

        @given(st.integers())
        @settings(backend="realize")
        def test_function(n):
            values.append(current_build_context().data.provider.realize(n))

        test_function()

        # first draw is 0 from the simplest test case
        assert values[0] == 0
        assert all(n == RealizeProvider.REALIZED for n in values[1:])


def test_realize_dependent_draw():
    with temp_register_backend("realize", RealizeProvider):

        @given(st.data())
        @settings(backend="realize")
        def test_function(data):
            n1 = data.draw(st.integers())
            n2 = data.draw(st.integers(n1, n1 + 10))
            assert n1 <= n2

        test_function()


@pytest.mark.parametrize("verbosity", [Verbosity.verbose, Verbosity.debug])
def test_realization_with_verbosity(verbosity):
    with temp_register_backend("realize", RealizeProvider):

        @given(st.floats())
        @settings(backend="realize", verbosity=verbosity)
        def test_function(f):
            pass

        with capture_out() as out:
            test_function()
        assert "Test case: test_function(\n    f=<symbolic>,\n)" in out.getvalue()


@pytest.mark.parametrize("verbosity", [Verbosity.verbose, Verbosity.debug])
def test_realization_with_verbosity_draw(verbosity):
    with temp_register_backend("realize", RealizeProvider):

        @given(st.data())
        @settings(backend="realize", verbosity=verbosity)
        def test_function(data):
            data.draw(st.integers())

        with capture_out() as out:
            test_function()
        assert "Test case: test_function(\n    data=data(...),\n)" in out.getvalue()
        assert "Draw 1: <symbolic>" in out.getvalue()


def test_realization_with_observability():
    with temp_register_backend("realize", RealizeProvider):

        @given(st.data())
        @settings(backend="realize")
        def test_function(data):
            data.draw(st.integers())

        with capture_observations() as observations:
            test_function()

    test_cases = [tc for tc in observations if tc.type == "test_case"]
    assert {tc.representation for tc in test_cases} == {
        # from the first, simplest example
        "test_function(\n    data=data(...),\n)\nDraw 1: 0",
        # from all other examples
        f"test_function(\n    data=data(...),\n)\nDraw 1: {RealizeProvider.REALIZED}",
    }


class ObservableProvider(TrivialProvider):
    def observe_test_case(self):
        return {"msg_key": "some message", "data_key": [1, "2", {}]}

    def observe_information_messages(self, *, lifetime):
        if lifetime == "test_case":
            yield {"type": "info", "title": "trivial-data", "content": {"k2": "v2"}}
        else:
            assert lifetime == "test_function"
            yield {"type": "alert", "title": "Trivial alert", "content": "message here"}
            yield {"type": "info", "title": "trivial-data", "content": {"k2": "v2"}}


def test_custom_observations_from_backend():
    with temp_register_backend("observable", ObservableProvider):

        @given(st.booleans())
        @settings(backend="observable", database=None)
        def test_function(_):
            pass

        with capture_observations() as ls:
            test_function()

    assert len(ls) >= 3
    cases = [t.metadata.backend for t in ls if t.type == "test_case"]
    assert {"msg_key": "some message", "data_key": [1, "2", {}]} in cases

    infos = [
        {k: v for k, v in dataclasses.asdict(t).items() if k in ("title", "content")}
        for t in ls
        if t.type != "test_case"
    ]
    assert {"title": "Trivial alert", "content": "message here"} in infos
    assert {"title": "trivial-data", "content": {"k2": "v2"}} in infos


class NeverProceedsObservable(ObservableProvider):
    def realize(self, value, *, for_failure=False):
        raise BackendCannotProceed


def test_custom_observations_cannot_realize():
    with temp_register_backend("never_proceeds", NeverProceedsObservable):

        @given(st.integers())
        @settings(backend="never_proceeds", database=None)
        def test_function(_):
            pass

        with capture_observations() as ls:
            test_function()

    assert "<backend failed to realize symbolic arguments>" in repr(ls)


def test_backend_realize_cannot_proceed_increments_invalid():
    def test(data):
        data.draw_integer()

    with with_register_backend("never_proceeds", NeverProceedsObservable):
        runner = ConjectureRunner(
            test,
            settings=settings(backend="never_proceeds", database=None),
        )
        assert runner.invalid_test_cases == 0
        runner.cached_test_function([1])
        assert runner.invalid_test_cases == 1


def test_backend_realize_cannot_proceed_exception_increments_invalid():
    # test the alternative code path where the test is interesting and we realize
    # the values with for_failure=True
    def test(data):
        data.draw_integer()
        raise ValueError

    with with_register_backend("never_proceeds", NeverProceedsObservable):
        runner = ConjectureRunner(
            test,
            settings=settings(backend="never_proceeds", database=None),
        )
        assert runner.invalid_test_cases == 0
        runner.cached_test_function([1])
        assert runner.invalid_test_cases == 1


class FallibleProvider(TrivialProvider):
    def __init__(self, conjecturedata: "ConjectureData", /) -> None:
        super().__init__(conjecturedata)
        self._it = itertools.cycle([1, 1, "discard_test_case", "other"])

    def draw_integer(self, *args, **constraints):
        x = next(self._it)
        if isinstance(x, str):
            raise BackendCannotProceed(x)
        return x


def test_falls_back_to_default_backend():
    with temp_register_backend("fallible", FallibleProvider):
        seen_other_ints = False

        @given(st.integers())
        @settings(backend="fallible", database=None, max_examples=100)
        def test_function(x):
            nonlocal seen_other_ints
            seen_other_ints |= x != 1

        test_function()
        assert seen_other_ints  # must have swapped backends then


def test_can_raise_unsatisfiable_after_falling_back():
    with temp_register_backend("fallible", FallibleProvider):

        @given(st.integers())
        @settings(
            backend="fallible",
            database=None,
            max_examples=100,
            suppress_health_check=[HealthCheck.filter_too_much],
        )
        def test_function(x):
            assume(x == "unsatisfiable")

        with pytest.raises(Unsatisfiable):
            test_function()


class ExhaustibleProvider(TrivialProvider):
    scope = "exhausted"

    def __init__(self, conjecturedata: "ConjectureData", /) -> None:
        super().__init__(conjecturedata)
        self._calls = 0

    def draw_integer(self, *args, **constraints):
        self._calls += 1
        if self._calls > 20:
            # This is complete nonsense of course, so we'll see Hypothesis complain
            # that we found a problem after the backend reported verification.
            raise BackendCannotProceed(self.scope)
        return self._calls


class UnsoundVerifierProvider(ExhaustibleProvider):
    scope = "verified"


@pytest.mark.parametrize("provider", [ExhaustibleProvider, UnsoundVerifierProvider])
def test_notes_incorrect_verification(provider):
    msg = "backend='p' claimed to verify this test passes - please send them a bug report!"
    with temp_register_backend("p", provider):

        @given(st.integers())
        @settings(backend="p", database=None, max_examples=100)
        def test_function(x):
            assert x >= 0  # True from this backend, false in general!

        with pytest.raises(AssertionError) as ctx:
            test_function()
        assert (msg in ctx.value.__notes__) == (provider is UnsoundVerifierProvider)


def test_invalid_provider_kw():
    with pytest.raises(InvalidArgument, match="got an instance instead"):
        ConjectureData(
            random=None,
            provider=TrivialProvider(None),
            provider_kw={"one": "two"},
        )


def test_available_providers_deprecation():
    with pytest.warns(errors.HypothesisDeprecationWarning):
        from hypothesis.internal.conjecture.data import AVAILABLE_PROVIDERS  # noqa

    with pytest.raises(ImportError):
        from hypothesis.internal.conjecture.data import does_not_exist  # noqa


@pytest.mark.parametrize("backend", AVAILABLE_PROVIDERS.keys())
@pytest.mark.parametrize(
    "strategy", [st.integers(), st.text(), st.floats(), st.booleans(), st.binary()]
)
def test_can_generate_from_all_available_providers(backend, strategy):
    if backend == "hypofuzz":
        # its dependencies are only installed by the hypothesis[fuzz] extra
        pytest.importorskip("hypothesis.extra.hypofuzz.provider")
        if not Tracer.can_trace():
            pytest.skip("HypoFuzz needs to collect coverage")

    # note: database=InMemoryExampleDatabase() is for compatibility with HypoFuzz
    # here.
    @given(strategy)
    @settings(backend=backend, database=InMemoryExampleDatabase())
    def f(x):
        raise ValueError

    with (
        pytest.raises(ValueError),
        (
            pytest.warns(
                HypothesisWarning, match="/dev/urandom is not available on windows"
            )
            if backend == "hypothesis-urandom" and WINDOWS
            else nullcontext()
        ),
    ):
        f()


def test_saves_on_fatal_error_with_backend():
    with temp_register_backend("trivial", TrivialProvider):
        db = InMemoryExampleDatabase()

        @given(st.integers())
        @settings(backend="trivial", database=db)
        def test_function(n):
            raise BaseException("marker")

        with pytest.raises(BaseException, match="marker"):
            test_function()

        assert len(db.data) == 1


class SoundnessTestProvider(TrivialProvider):
    def __init__(self, conjecturedata):
        super().__init__(conjecturedata)
        self.n = 0

    def draw_integer(self, **constraints):
        self.n += 1
        if self.n == 1:
            return 1

        raise BackendCannotProceed("verified")


def test_raising_verified_after_failure_is_sound():
    # see https://github.com/pschanely/hypothesis-crosshair/issues/31#issuecomment-2852940574

    with temp_register_backend("soundness_test", SoundnessTestProvider):

        @given(st.integers())
        @settings(backend="soundness_test", database=None)
        def f(n):
            assert n != 1

        with pytest.raises(AssertionError) as e:
            f()
        # full message as of writing: "backend='soundness_test' claimed to
        # verify this test passes - please send them a bug report!"
        assert all("backend" not in note for note in e.value.__notes__)


def test_replay_choices():
    # trivial covering test
    provider = TrivialProvider(None)
    provider.replay_choices([1])


class ObservationProvider(TrivialProvider):
    def __init__(self, conjecturedata: "ConjectureData", /) -> None:
        super().__init__(conjecturedata)
        # calls to per_test_case_context_manager and the observability callback
        # alternate, starting with per_test_case_context_manager
        self.expected = "per_test_case_context_manager"

    @property
    def observability(self):
        return ObservabilityConfig(coverage=False, callbacks=(self.observe,))

    @contextmanager
    def per_test_case_context_manager(self):
        assert self.expected == "per_test_case_context_manager"
        self.expected = "observe"
        yield

    def observe(self, observation: Observation) -> None:
        assert self.expected == "observe"
        self.expected = "per_test_case_context_manager"

    def on_observation(self, observation):
        raise AssertionError("not called when observability is defined")


@temp_register_backend("observation", ObservationProvider)
def test_observability_callback_alternates():
    @given(st.integers())
    @settings(backend="observation")
    def f(n):
        pass

    f()


@temp_register_backend("observation", ObservationProvider)
def test_observability_callback_alternates_on_failure():
    @given(st.integers())
    @settings(backend="observation")
    def f(n):
        # Hypothesis tries n == 0 first, and if that fails then we don't exercise
        # any provider-specific paths.
        if n == 1:
            raise ValueError("unique identifier")

    with pytest.raises(ValueError, match="unique identifier"):
        f()


class ConfigObservationProvider(TrivialProvider):
    observations: ClassVar[list[Observation]] = []
    observability = ObservabilityConfig(
        coverage=False, choices=True, callbacks=(observations.append,)
    )


@temp_register_backend("observation_config", ConfigObservationProvider)
def test_provider_observability_config():
    @given(st.integers())
    @settings(backend="observation_config", max_examples=5)
    def f(n):
        pass

    ConfigObservationProvider.observations.clear()
    f()

    observations = ConfigObservationProvider.observations
    assert observations
    assert all(o.type == "test_case" for o in observations)
    # the provider asked for choices but not coverage, even though
    # observability is not otherwise enabled
    assert all(o.metadata.choice_nodes is not None for o in observations)
    assert all(o.coverage is None for o in observations)


@temp_register_backend("observation_config", ConfigObservationProvider)
def test_provider_observability_config_merges_with_list_of_callbacks():
    observations = []

    @given(st.integers())
    @settings(
        backend="observation_config",
        max_examples=5,
        observability=ObservabilityConfig(callbacks=[observations.append]),
    )
    def f(n):
        pass

    ConfigObservationProvider.observations.clear()
    f()

    assert observations
    assert ConfigObservationProvider.observations


class DeprecatedCallbackProvider(TrivialProvider):
    add_observability_callback = True
    observations: ClassVar[list[Observation]] = []

    def on_observation(self, observation: Observation) -> None:
        type(self).observations.append(observation)


@temp_register_backend("deprecated_observation", DeprecatedCallbackProvider)
@checks_deprecated_behaviour
def test_add_observability_callback_deprecated():
    @given(st.integers())
    @settings(backend="deprecated_observation", max_examples=2)
    def f(n):
        pass

    DeprecatedCallbackProvider.observations.clear()
    f()
    assert DeprecatedCallbackProvider.observations


@temp_register_backend("observation", TrivialProvider)
def test_no_observability_by_default():
    @given(st.integers())
    @settings(backend="observation")
    def f(n):
        assert _callbacks == {}

    f()


class AvoidRealizationPrngProvider(PrngProvider):
    avoid_realization = True


@pytest.mark.parametrize(
    "provider, provider_kw",
    [
        (BytestringProvider, {"bytestring": st.binary()}),
        # PrngProvider has lifetime "test_function", covering the other half of
        # the lifetime-dependent logic in run_conformance_test. The remaining
        # providers are conformance-tested in tests/nocover/.
        (PrngProvider, None),
        (AvoidRealizationPrngProvider, None),
    ],
)
def test_provider_conformance(provider, provider_kw):
    with warnings.catch_warnings():
        # emitted by available_timezones() from st.timezone_keys() with tzdata
        # installed. see https://github.com/python/cpython/issues/137841.
        # Once cpython fixes this, we can remove this.
        warnings.simplefilter("ignore", EncodingWarning)
        run_conformance_test(
            provider,
            provider_kw=provider_kw,
            settings=settings(max_examples=20, stateful_step_count=20),
        )


class ProviderException(Exception):
    pass


class SuppressedProviderException(ProviderException):
    pass


class DiscardedProviderException(ProviderException):
    pass


class ContextManagerExceptionProvider(PrngProvider):
    # Occasionally raises internal exceptions from draws, which are handled by
    # per_test_case_context_manager - as e.g. hypothesis-crosshair does.
    def __init__(self, conjecturedata, /):
        super().__init__(conjecturedata)
        self._draw_count = 0

    def _maybe_raise(self):
        self._draw_count += 1
        if self._draw_count % 10 == 2:
            raise BackendCannotProceed("discard_test_case")
        if self._draw_count % 10 == 3:
            raise SuppressedProviderException
        if self._draw_count % 10 == 4:
            raise DiscardedProviderException

    def draw_boolean(self, *args, **kwargs):
        self._maybe_raise()
        return super().draw_boolean(*args, **kwargs)

    def draw_integer(self, *args, **kwargs):
        self._maybe_raise()
        return super().draw_integer(*args, **kwargs)

    @contextmanager
    def per_test_case_context_manager(self):
        try:
            yield
        except SuppressedProviderException:
            pass
        except DiscardedProviderException:
            raise BackendCannotProceed("discard_test_case") from None

    def realize(self, value, *, for_failure=False):
        # decline to realize very large odd integers, as e.g. a symbolic
        # provider might for values its solver cannot concretize.
        if isinstance(value, int) and abs(value) > 2**100 and value % 2:
            raise BackendCannotProceed("discard_test_case")
        return value

    def observe_information_messages(self, *, lifetime):
        yield {"type": "info", "title": "exception-provider", "content": {}}


class ExhaustingProvider(PrngProvider):
    # Declares itself unable to continue after a few test cases, as e.g. a
    # symbolic provider does on exhausting its search space. Seeded per
    # instance so that draws still explore values across instances.
    _instances = itertools.count()

    def __init__(self, conjecturedata, /):
        super().__init__(conjecturedata)
        self.prng = Random(next(self._instances))
        self._case_count = 0

    @contextmanager
    def per_test_case_context_manager(self):
        self._case_count += 1
        if self._case_count > 1:
            raise BackendCannotProceed("exhausted")
        yield


def test_provider_conformance_exhausting_provider():
    run_conformance_test(
        ExhaustingProvider,
        settings=settings(max_examples=10, stateful_step_count=30),
    )


def test_provider_conformance_context_manager_exceptions():
    run_conformance_test(
        ContextManagerExceptionProvider,
        context_manager_exceptions=(ProviderException,),
        settings=settings(max_examples=20, stateful_step_count=30),
        # exercise the incomparable-value and cannot-realize paths
        _realize_objects=st.sampled_from([Decimal("-sNaN"), 2**101 + 1, 0]),
    )


class BrokenInitProvider(PrngProvider):
    def __init__(self, conjecturedata, /):
        raise ValueError("unique identifier")


def test_conformance_provider_init_failure():
    # errors in provider instantiation propagate rather than crashing teardown
    with pytest.raises(ValueError, match="unique identifier"):
        run_conformance_test(
            BrokenInitProvider,
            settings=settings(max_examples=5, stateful_step_count=5),
            check_findability=False,
        )


class CrashingProvider(PrngProvider):
    # Raises an undeclared exception from every draw, and counts context
    # manager entries and exits - which must balance regardless.
    enters = 0
    exits = 0

    def _crash(self, *args, **kwargs):
        raise RuntimeError("unique identifier")

    draw_boolean = draw_integer = draw_float = draw_string = draw_bytes = _crash

    @contextmanager
    def per_test_case_context_manager(self):
        type(self).enters += 1
        try:
            yield
        finally:
            type(self).exits += 1


class DiscardingCrashingProvider(CrashingProvider):
    # Discards test cases which raise, as e.g. hypothesis-crosshair does to
    # verify failures with a concrete replay. That's not suppression, so the
    # original error is still reported.
    @contextmanager
    def per_test_case_context_manager(self):
        with super().per_test_case_context_manager():
            try:
                yield
            except RuntimeError as e:
                raise BackendCannotProceed("discard_test_case") from e


@pytest.mark.parametrize("provider", [CrashingProvider, DiscardingCrashingProvider])
def test_conformance_exits_context_manager_on_unexpected_exception(provider):
    provider.enters = provider.exits = 0
    with pytest.raises(RuntimeError, match="unique identifier"):
        run_conformance_test(
            provider,
            settings=settings(max_examples=15, stateful_step_count=10),
            check_findability=False,
        )
    assert provider.enters == provider.exits > 0


class MisrealizingProvider(PrngProvider):
    # draws conforming values, but realizes them to something else entirely
    def realize(self, value, *, for_failure=False):
        return object()


def test_conformance_checks_realized_draws():
    # fails whichever of the two realization checks the engine reaches first
    with pytest.raises(
        AssertionError, match=r"draw to return a|must be returned as-is"
    ):
        run_conformance_test(
            MisrealizingProvider,
            settings=settings(
                max_examples=20,
                stateful_step_count=10,
                report_multiple_bugs=False,
            ),
            check_findability=False,
        )


class DecliningRealizeProvider(PrngProvider):
    # may legitimately decline to realize any value
    def realize(self, value, *, for_failure=False):
        raise BackendCannotProceed("discard_test_case")


class FailingExitProvider(PrngProvider):
    # raises an undeclared exception when a test case ends cleanly, which must
    # propagate as itself
    @contextmanager
    def per_test_case_context_manager(self):
        yield
        raise RuntimeError("unique identifier")


def test_provider_conformance_declining_realize():
    run_conformance_test(
        DecliningRealizeProvider,
        settings=settings(max_examples=20, stateful_step_count=10),
        check_findability=False,
    )


def test_provider_conformance_avoid_realization_replays():
    # long runs, so that later test cases replay the draws of earlier ones
    run_conformance_test(
        AvoidRealizationPrngProvider,
        settings=settings(max_examples=50, stateful_step_count=50),
        check_findability=False,
    )


def test_conformance_reports_context_manager_exit_errors():
    with pytest.raises(RuntimeError, match="unique identifier"):
        run_conformance_test(
            FailingExitProvider,
            settings=settings(
                max_examples=5, stateful_step_count=5, report_multiple_bugs=False
            ),
            check_findability=False,
        )


class UnfindableBooleanProvider(PrngProvider):
    # Sound - p is advisory away from 0 and 1 - but useless: it returns False
    # for every undetermined boolean.
    def draw_boolean(self, p: float = 0.5) -> bool:
        return p >= 1


def test_conformance_catches_unfindable_values():
    with pytest.raises(AssertionError, match="could not generate"):
        run_conformance_test(
            UnfindableBooleanProvider,
            settings=settings(max_examples=5, stateful_step_count=10),
        )


def test_conformance_findability_opt_out():
    # symbolic or otherwise unusual providers can opt out of the findability
    # checks, leaving just the interface conformance ones.
    run_conformance_test(
        UnfindableBooleanProvider,
        settings=settings(max_examples=5, stateful_step_count=10),
        check_findability=False,
    )


@pytest.mark.parametrize(
    "strategy",
    [
        integer_constraints(use_min_value=True, use_max_value=True, use_weights=True),
        string_constraints(use_min_size=True, use_max_size=True),
        float_constraints(use_min_value=True, use_max_value=True),
        constraints_strategy(
            "integer", strategy_constraints={"integer": {"use_min_value": True}}
        ),
    ],
)
def test_constraints_explicit_arguments(strategy):
    check_can_generate_examples(strategy)


# see https://github.com/HypothesisWorks/hypothesis/issues/4462 and discussion
# in https://github.com/HypothesisWorks/hypothesis/pull/4470
def test_backend_deadline_exceeded_raised_as_flaky_backend_failure():
    with temp_register_backend("trivial", TrivialProvider):

        @given(st.integers())
        @settings(backend="trivial", database=None)
        def f(n):
            if isinstance(current_build_context().data.provider, TrivialProvider):
                time.sleep(1)

        with pytest.raises(FlakyBackendFailure):
            f()


def test_backend_cannot_proceed_raises_on_invalid_scope():
    with pytest.raises(InvalidArgument):
        BackendCannotProceed("not a valid scope")


# even for extremely small probabilities, BytestringProvider always leaves one
# bit open for True/False
@example(1e-99)
@example(next_down(1.0))
@given(st.floats(0, 1, exclude_min=True, exclude_max=True))
def test_bytestring_draw_boolean_can_return_either_value(p):
    for bytestring, expected in [(b"\xff", True), (b"\x00", False)]:
        data = ConjectureData(
            random=None,
            observer=None,
            provider=BytestringProvider,
            provider_kw={"bytestring": bytestring},
        )
        assert data.draw_boolean(p) is expected


def test_hypofuzz_backend_without_its_dependencies_suggests_the_extra(monkeypatch):
    # a None entry in sys.modules makes the import fail, as for a missing dependency
    for name in list(sys.modules):
        if name.startswith("hypothesis.extra.hypofuzz."):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "sortedcontainers", None)

    @given(st.integers())
    @settings(backend="hypofuzz", database=InMemoryExampleDatabase())
    def f(n):
        pass

    with pytest.raises(ModuleNotFoundError, match="sortedcontainers") as err:
        f()
    assert "pip install --upgrade 'hypothesis[fuzz]'" in "".join(err.value.__notes__)


def test_other_backends_without_their_dependencies_do_not_suggest_the_extra():
    with temp_register_backend("missing", "hypothesis_missing_backend.Provider"):

        @given(st.integers())
        @settings(backend="missing", database=None)
        def f(n):
            pass

        with pytest.raises(ModuleNotFoundError) as err:
            f()
    assert not hasattr(err.value, "__notes__")
