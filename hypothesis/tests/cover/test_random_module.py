# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import gc
import random
import sys

import pytest

from hypothesis import (
    Phase,
    core,
    find,
    given,
    register_random,
    settings,
    strategies as st,
)
from hypothesis.control import _random_state_changed
from hypothesis.errors import HypothesisWarning, InvalidArgument
from hypothesis.internal import entropy
from hypothesis.internal.compat import GRAALPY, PYPY
from hypothesis.internal.entropy import deterministic_PRNG

from tests.common.utils import (
    Why,
    skipif_threading,
    xfail_if_gil_disabled,
    xfail_on_crosshair,
)


def gc_collect():
    # CPython uses reference counting, so objects (without circular refs)
    # are collected immediately on `del`, breaking weak references.
    # Python implementations with other garbage collection strategies may
    # or may not, so we use this function in tests before counting the
    # surviving references to ensure that they're deterministic.
    if PYPY or GRAALPY:
        gc.collect()


def test_can_seed_random():
    @settings(phases=(Phase.generate, Phase.shrink))
    @given(st.random_module())
    def test(r):
        raise AssertionError

    with pytest.raises(AssertionError) as err:
        test()
    assert "RandomSeeder(0)" in "\n".join(err.value.__notes__)


@given(st.random_module(), st.random_module())
def test_seed_random_twice(r, r2):
    assert repr(r) == repr(r2)


# ideally we would actually raise the global random warning here, but random_module
# calls seed_all and restore_all inside the deprecate_random_in_strategy context
# manager, which never sees the global random interference.
#
# But it can sometimes see it under multithreading depending on timing. Until
# we fix this to also warn in this case, just skip on threading.
@skipif_threading
@given(st.random_module())
def test_does_not_fail_health_check_if_randomness_is_used(r):
    random.getrandbits(128)


def test_cannot_register_non_Random():
    with pytest.raises(InvalidArgument):
        register_random("not a Random instance")


@skipif_threading
def test_registering_a_Random_is_idempotent():
    gc_collect()
    n_registered = len(entropy.RANDOMS_TO_MANAGE)
    # on 3.14+, python introduced the LOAD_FAST_BORROW opcode, which does
    # not increment the refcount. Passing a bare r to register_random here on 3.14+
    # would use LOAD_FAST_BORROW and entropy.py would see a non-increasing refcount
    # and hard-error. On 3.13 and earlier, this is a warning instead.
    #
    # For compatibility with both versions, this test forces a refcount increment
    # with a redundant container.
    container = [random.Random()]
    r = container[0]
    register_random(r)
    register_random(r)
    assert len(entropy.RANDOMS_TO_MANAGE) == n_registered + 1
    del container
    del r
    gc_collect()
    assert len(entropy.RANDOMS_TO_MANAGE) == n_registered


class RandomSubclass(random.Random):
    pass


# Subclasses are seeded with r.seed() rather than restored to a cached state.
@pytest.mark.parametrize("cls", [random.Random, RandomSubclass])
def test_manages_registered_Random_instance(cls):
    r = cls()
    register_random(r)
    state = r.getstate()
    result = []

    @given(st.integers())
    def inner(x):
        v = r.random()
        if result:
            assert v == result[0]
        else:
            result.append(v)

    inner()
    assert state == r.getstate()


def test_registered_Random_is_seeded_by_random_module_strategy():
    r = random.Random()
    register_random(r)
    state = r.getstate()
    results = set()
    count = 0

    @given(st.integers())
    def inner(x):
        nonlocal count
        results.add(r.random())
        count += 1

    inner()
    assert count > len(results) * 0.9, "too few unique random numbers"
    assert state == r.getstate()


@given(st.random_module())
@skipif_threading  # writing to global random state
def test_will_actually_use_the_random_seed(rnd):
    a = random.randint(0, 100)
    b = random.randint(0, 100)
    random.seed(rnd.seed)
    assert a == random.randint(0, 100)
    assert b == random.randint(0, 100)


def test_given_does_not_pollute_state():
    with deterministic_PRNG():

        @given(st.random_module())
        def test(r):
            pass

        test()
        state_a = random.getstate()
        state_a2 = core.threadlocal._hypothesis_global_random.getstate()

        test()
        state_b = random.getstate()
        state_b2 = core.threadlocal._hypothesis_global_random.getstate()

        assert state_a == state_b
        assert state_a2 != state_b2


@skipif_threading  # modifying global random state
def test_each_example_starts_from_the_same_global_random_state():
    expected = random.Random(0).random()
    state = random.getstate()

    @given(st.integers())
    def inner(x):
        assert random.random() == expected

    inner()
    assert random.getstate() == state


@skipif_threading  # modifying global random state
@xfail_on_crosshair(Why.nested_given)
def test_nested_given_does_not_disturb_outer_random_state():
    @given(st.integers())
    def inner(x):
        random.random()

    @given(st.integers())
    @settings(max_examples=5)
    def outer(x):
        random.random()
        state = random.getstate()
        inner()
        assert random.getstate() == state

    outer()


@skipif_threading  # modifying global random state
def test_find_does_not_pollute_state():
    with deterministic_PRNG():
        find(st.random_module(), lambda r: True)
        state_a = random.getstate()
        state_a2 = core.threadlocal._hypothesis_global_random.getstate()

        find(st.random_module(), lambda r: True)
        state_b = random.getstate()
        state_b2 = core.threadlocal._hypothesis_global_random.getstate()

        assert state_a == state_b
        assert state_a2 != state_b2


@skipif_threading  # we assume we're the only writer to entropy.RANDOMS_TO_MANAGE
def test_evil_prng_registration_nonsense():
    # my guess is that other tests may register randoms that are then marked for
    # deletion (but not actually gc'd yet). Therefore, depending on the order tests
    # are run, RANDOMS_TO_MANAGE may start with more entries than after a gc. To
    # force a clean slate for this test, unconditionally gc.
    gc.collect()
    # The first test to call deterministic_PRNG registers a new random instance.
    # If that's this test, it will throw off our n_registered count in the middle.
    # start with a no-op to ensure this registration has occurred.
    with deterministic_PRNG():
        pass

    n_registered = len(entropy.RANDOMS_TO_MANAGE)
    # put inside a list to increment ref count and avoid our warning/error about no
    # referrers
    c1, c2, c3 = [random.Random(1)], [random.Random(2)], [random.Random(3)]
    r1, r2, r3 = c1[0], c2[0], c3[0]
    s2 = r2.getstate()

    # We're going to be totally evil here: register two randoms, then
    # drop one and add another, and finally check that we reset only
    # the states that we collected before we started
    register_random(r1)
    k = max(entropy.RANDOMS_TO_MANAGE)  # get a handle to check if r1 still exists
    register_random(r2)
    assert len(entropy.RANDOMS_TO_MANAGE) == n_registered + 2

    with deterministic_PRNG():
        del r1
        del c1
        gc_collect()
        assert k not in entropy.RANDOMS_TO_MANAGE, "r1 has been garbage-collected"
        assert len(entropy.RANDOMS_TO_MANAGE) == n_registered + 1

        r2.seed(4)
        register_random(r3)
        r3.seed(4)
        s4 = r3.getstate()

    # Implicit check, no exception was raised in __exit__
    assert r2.getstate() == s2, "reset previously registered random state"
    assert r3.getstate() == s4, "retained state when registered within the context"


@pytest.mark.skipif(
    PYPY, reason="We can't guard against bad no-reference patterns in pypy."
)
def test_passing_unreferenced_instance_raises():
    with pytest.raises(ReferenceError):
        register_random(random.Random(0))


@xfail_if_gil_disabled
@pytest.mark.skipif(
    PYPY, reason="We can't guard against bad no-reference patterns in pypy."
)
def test_passing_unreferenced_instance_within_function_scope_raises():
    def f():
        register_random(random.Random(0))

    with pytest.raises(ReferenceError):
        f()

    # we have two error paths for register_random: one which warns and one which
    # errors. We use an alias to bump the refcount while not adding a gc referrer,
    # which covers the warning path.
    def f():
        r = random.Random(0)
        _r2 = r
        register_random(r)

    with pytest.warns(
        HypothesisWarning,
        match="It looks like `register_random` was passed an object that could be"
        " garbage collected",
    ):
        f()


@xfail_if_gil_disabled
@pytest.mark.skipif(
    PYPY, reason="We can't guard against bad no-reference patterns in pypy."
)
@pytest.mark.skipif(
    sys.version_info[:2] < (3, 14),
    reason="warns instead of raises on 3.13 or earlier due to gc changes",
)
def test_passing_referenced_instance_within_function_scope_raises():
    def f():
        r = random.Random(0)
        register_random(r)

    with pytest.raises(
        ReferenceError,
        match=r"`register_random` was passed .* which will be garbage collected",
    ):
        f()


@pytest.mark.skipif(
    PYPY, reason="We can't guard against bad no-reference patterns in pypy."
)
@skipif_threading  # we assume we're the only writer to entropy.RANDOMS_TO_MANAGE
def test_register_random_within_nested_function_scope():
    n_registered = len(entropy.RANDOMS_TO_MANAGE)

    def f():
        # put inside a list to increment ref count and avoid our warning/error about no
        # referrers
        container = [random.Random()]
        r = container[0]
        register_random(r)
        assert len(entropy.RANDOMS_TO_MANAGE) == n_registered + 1

    f()
    gc_collect()
    assert len(entropy.RANDOMS_TO_MANAGE) == n_registered


def test_random_state_changed_notices_any_use_of_the_generator():
    r = random.Random(0)
    before = r.getstate()
    assert not _random_state_changed(before, r.getstate())

    r.random()
    assert _random_state_changed(before, r.getstate())

    # same index after 624 draws, but new words
    before = r.getstate()
    for _ in range(624):
        r.getrandbits(32)
    assert before[1][-1] == r.getstate()[1][-1]
    assert _random_state_changed(before, r.getstate())

    # a kept gauss() value only changes gauss_next
    r.gauss()
    before = r.getstate()
    r.gauss()
    assert before[1] == r.getstate()[1]
    assert _random_state_changed(before, r.getstate())

    before = r.getstate()
    r.seed(1)
    assert _random_state_changed(before, r.getstate())
