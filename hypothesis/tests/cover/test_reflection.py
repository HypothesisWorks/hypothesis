# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import hashlib
import inspect
import subprocess
import sys
from copy import deepcopy
from datetime import time
from functools import partial, wraps
from inspect import (
    Parameter,
    Signature,
    isasyncgenfunction,
    iscoroutinefunction,
    isgeneratorfunction,
    signature,
)
from textwrap import dedent
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, Mock, NonCallableMagicMock, NonCallableMock

import pytest
from pytest import raises

from hypothesis import assume, example, given, strategies as st
from hypothesis.errors import HypothesisWarning
from hypothesis.internal import lambda_sources, reflection
from hypothesis.internal.reflection import (
    convert_keyword_arguments,
    convert_positional_arguments,
    define_function_signature,
    function_digest,
    get_pretty_function_description,
    get_signature,
    is_first_param_referenced_in_function,
    is_identity_function,
    is_mock,
    proxies,
    repr_call,
    required_args,
    source_exec_as_module,
)
from hypothesis.strategies._internal.lazy import LazyStrategy

if TYPE_CHECKING:
    from decimal import Decimal


def do_conversion_test(f, args, kwargs):
    result = f(*args, **kwargs)

    cargs, ckwargs = convert_keyword_arguments(f, args, kwargs)
    assert result == f(*cargs, **ckwargs)

    cargs2, ckwargs2 = convert_positional_arguments(f, args, kwargs)
    assert result == f(*cargs2, **ckwargs2)


def test_simple_conversion():
    def foo(a, b, c):
        return (a, b, c)

    assert convert_keyword_arguments(foo, (1, 2, 3), {}) == ((1, 2, 3), {})
    assert convert_keyword_arguments(foo, (), {"a": 3, "b": 2, "c": 1}) == (
        (3, 2, 1),
        {},
    )

    do_conversion_test(foo, (1, 0), {"c": 2})
    do_conversion_test(foo, (1,), {"c": 2, "b": "foo"})


def test_leaves_unknown_kwargs_in_dict():
    def bar(x, **kwargs):
        pass

    assert convert_keyword_arguments(bar, (1,), {"foo": "hi"}) == ((1,), {"foo": "hi"})
    assert convert_keyword_arguments(bar, (), {"x": 1, "foo": "hi"}) == (
        (1,),
        {"foo": "hi"},
    )
    do_conversion_test(bar, (1,), {})
    do_conversion_test(bar, (), {"x": 1, "y": 1})


def test_errors_on_bad_kwargs():
    def bar():
        pass

    with raises(TypeError):
        convert_keyword_arguments(bar, (), {"foo": 1})


def test_passes_varargs_correctly():
    def foo(*args):
        pass

    assert convert_keyword_arguments(foo, (1, 2, 3), {}) == ((1, 2, 3), {})

    do_conversion_test(foo, (1, 2, 3), {})


def test_errors_if_keyword_precedes_positional():
    def foo(x, y):
        pass

    with raises(TypeError):
        convert_keyword_arguments(foo, (1,), {"x": 2})


def test_errors_if_not_enough_args():
    def foo(a, b, c, d=1):
        pass

    with raises(TypeError):
        convert_keyword_arguments(foo, (1, 2), {"d": 4})


def test_errors_on_extra_kwargs():
    def foo(a):
        pass

    with raises(TypeError, match="keyword"):
        convert_keyword_arguments(foo, (1,), {"b": 1})

    with raises(TypeError, match="keyword"):
        convert_keyword_arguments(foo, (1,), {"b": 1, "c": 2})


def test_positional_errors_if_too_many_args():
    def foo(a):
        pass

    with raises(TypeError, match="too many positional arguments"):
        convert_positional_arguments(foo, (1, 2), {})


def test_positional_errors_if_too_few_args():
    def foo(a, b, c):
        pass

    with raises(TypeError):
        convert_positional_arguments(foo, (1, 2), {})


def test_positional_does_not_error_if_extra_args_are_kwargs():
    def foo(a, b, c):
        pass

    convert_positional_arguments(foo, (1, 2), {"c": 3})


def test_positional_errors_if_given_bad_kwargs():
    def foo(a):
        pass

    with raises(TypeError, match="missing a required argument: 'a'"):
        convert_positional_arguments(foo, (), {"b": 1})


def test_positional_errors_if_given_duplicate_kwargs():
    def foo(a):
        pass

    with raises(TypeError, match="multiple values"):
        convert_positional_arguments(foo, (2,), {"a": 1})


def test_names_of_functions_are_pretty():
    assert (
        get_pretty_function_description(test_names_of_functions_are_pretty)
        == "test_names_of_functions_are_pretty"
    )


class Foo:
    @classmethod
    def bar(cls):
        pass

    def baz(cls):
        pass

    def __repr__(self):
        return "SoNotFoo()"


def test_class_names_are_not_included_in_class_method_prettiness():
    assert get_pretty_function_description(Foo.bar) == "bar"


def test_repr_is_included_in_bound_method_prettiness():
    assert get_pretty_function_description(Foo().baz) == "SoNotFoo().baz"


def test_class_is_not_included_in_unbound_method():
    assert get_pretty_function_description(Foo.baz) == "baz"


class PrettyPrintable:
    def _repr_pretty_(self, p, cycle):
        p.text("a pretty instance")


def test_uses_the_objects_own_pretty_printer():
    assert get_pretty_function_description(PrettyPrintable()) == "a pretty instance"


def test_class_does_not_borrow_the_pretty_printer_of_its_instances():
    assert get_pretty_function_description(PrettyPrintable) == "PrettyPrintable"


def test_ignores_non_callable_pretty_printer():
    def f():
        pass

    f._repr_pretty_ = "not callable"
    assert get_pretty_function_description(f) == "f"


def test_does_not_error_on_confused_sources():
    def ed(f, *args):
        return f

    x = ed(
        lambda x, y: (x * y).conjugate() == x.conjugate() * y.conjugate(),
        complex,
        complex,
    )

    get_pretty_function_description(x)


def test_digests_are_reasonably_unique():
    assert function_digest(test_simple_conversion) != function_digest(
        test_does_not_error_on_confused_sources
    )


def test_digest_returns_the_same_value_for_two_calls():
    assert function_digest(test_simple_conversion) == function_digest(
        test_simple_conversion
    )


@pytest.mark.skipif(sys.version_info < (3, 15), reason="Python 3.15 ForwardRef repr")
@pytest.mark.parametrize(
    "parameter_annotation, return_annotation",
    [
        ("dict[str, Decimal]", "None"),
        ("list[tuple[int, Decimal]]", "None"),
        ("Callable[[Decimal], int]", "None"),
        ("int", "list[Decimal]"),
    ],
)
def test_derandomized_examples_with_nested_forward_refs(
    parameter_annotation, return_annotation
):
    code = dedent(
        f"""\
        from collections.abc import Callable
        from hypothesis import given, settings, strategies as st
        from hypothesis.internal.reflection import function_digest

        seen = []

        @settings(derandomize=True, database=None, max_examples=20)
        @given(st.integers())
        def test(x: {parameter_annotation}) -> {return_annotation}:
            seen.append(x)

        test()
        print(function_digest(test.hypothesis.inner_test).hex())
        print(seen)
        """
    )
    command = [sys.executable, "-c", code]
    assert subprocess.check_output(command) == subprocess.check_output(command)


@pytest.mark.skipif(sys.version_info < (3, 15), reason="Python 3.15 ForwardRef repr")
def test_digest_keeps_ordinary_signature():
    def f(x: list[int], y: Decimal, z: str = "default") -> None:
        pass

    expected = hashlib.sha384(reflection._clean_source(inspect.getsource(f)))
    expected.update(repr(get_signature(f)).encode())
    assert function_digest(f) == expected.digest()


@pytest.mark.skipif(sys.version_info < (3, 15), reason="Python 3.15 ForwardRef repr")
def test_digest_distinguishes_unresolved_annotations():
    ns1, ns2 = {}, {}
    exec("def f(x: list[Decimal]): pass", ns1)
    exec("def f(x: list[Fraction]): pass", ns2)
    assert function_digest(ns1["f"]) != function_digest(ns2["f"])


def test_can_digest_a_built_in_function():
    import math

    assert function_digest(math.isnan) != function_digest(range)


def test_can_digest_a_unicode_lambda():
    function_digest(lambda x: "☃" in str(x))


def test_can_digest_a_function_with_no_name():
    def foo(x, y):
        pass

    function_digest(partial(foo, 1))


def test_arg_string_is_in_order():
    def foo(c, a, b, f, a1):
        pass

    assert repr_call(foo, (1, 2, 3, 4, 5), {}) == "foo(c=1, a=2, b=3, f=4, a1=5)"
    assert (
        repr_call(foo, (1, 2), {"b": 3, "f": 4, "a1": 5})
        == "foo(c=1, a=2, b=3, f=4, a1=5)"
    )


def test_varkwargs_are_sorted_and_after_real_kwargs():
    def foo(d, e, f, **kwargs):
        pass

    assert (
        repr_call(foo, (), {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6})
        == "foo(d=4, e=5, f=6, a=1, b=2, c=3)"
    )


def test_varargs_come_without_equals():
    def foo(a, *args):
        pass

    assert repr_call(foo, (1, 2, 3, 4), {}) == "foo(2, 3, 4, a=1)"


def test_can_mix_varargs_and_varkwargs():
    def foo(*args, **kwargs):
        pass

    assert repr_call(foo, (1, 2, 3), {"c": 7}) == "foo(1, 2, 3, c=7)"


def test_arg_string_does_not_include_unprovided_defaults():
    def foo(a, b, c=9, d=10):
        pass

    assert repr_call(foo, (1,), {"b": 1, "d": 11}) == "foo(a=1, b=1, d=11)"


def universal_acceptor(*args, **kwargs):
    return args, kwargs


def has_one_arg(hello):
    pass


def has_two_args(hello, world):
    pass


def has_a_default(x, y, z=1):
    pass


def has_varargs(*args):
    pass


def has_kwargs(**kwargs):
    pass


@pytest.mark.parametrize("f", [has_one_arg, has_two_args, has_varargs, has_kwargs])
def test_copying_preserves_signature(f):
    af = get_signature(f)
    t = define_function_signature("foo", "docstring", af)(universal_acceptor)
    at = get_signature(t)
    assert af == at


def test_name_does_not_clash_with_function_names():
    def f():
        pass

    @define_function_signature("f", "A docstring for f", signature(f))
    def g():
        pass

    g()


def test_copying_sets_name():
    f = define_function_signature(
        "hello_world", "A docstring for hello_world", signature(has_two_args)
    )(universal_acceptor)
    assert f.__name__ == "hello_world"


def test_copying_sets_docstring():
    f = define_function_signature(
        "foo", "A docstring for foo", signature(has_two_args)
    )(universal_acceptor)
    assert f.__doc__ == "A docstring for foo"


def test_uses_defaults():
    f = define_function_signature(
        "foo", "A docstring for foo", signature(has_a_default)
    )(universal_acceptor)
    assert f(3, 2) == ((3, 2, 1), {})


def test_uses_varargs():
    f = define_function_signature("foo", "A docstring for foo", signature(has_varargs))(
        universal_acceptor
    )
    assert f(1, 2) == ((1, 2), {})


DEFINE_FOO_FUNCTION = """
def foo(x):
    return x
"""


def test_exec_as_module_execs():
    m = source_exec_as_module(DEFINE_FOO_FUNCTION)
    assert m.foo(1) == 1


def test_exec_as_module_caches():
    assert source_exec_as_module(DEFINE_FOO_FUNCTION) is source_exec_as_module(
        DEFINE_FOO_FUNCTION
    )


def test_exec_leaves_sys_path_unchanged():
    old_path = deepcopy(sys.path)
    source_exec_as_module("hello_world = 42")
    assert sys.path == old_path


def test_define_function_signature_works_with_conflicts():
    def accepts_everything(*args, **kwargs):
        pass

    define_function_signature(
        "hello",
        "A docstring for hello",
        Signature(parameters=[Parameter("f", Parameter.POSITIONAL_OR_KEYWORD)]),
    )(accepts_everything)(1)

    define_function_signature(
        "hello",
        "A docstring for hello",
        Signature(parameters=[Parameter("f", Parameter.VAR_POSITIONAL)]),
    )(accepts_everything)(1)

    define_function_signature(
        "hello",
        "A docstring for hello",
        Signature(parameters=[Parameter("f", Parameter.VAR_KEYWORD)]),
    )(accepts_everything)()

    define_function_signature(
        "hello",
        "A docstring for hello",
        Signature(
            parameters=[
                Parameter("f", Parameter.POSITIONAL_OR_KEYWORD),
                Parameter("f_3", Parameter.POSITIONAL_OR_KEYWORD),
                Parameter("f_1", Parameter.VAR_POSITIONAL),
                Parameter("f_2", Parameter.VAR_KEYWORD),
            ]
        ),
    )(accepts_everything)(1, 2)


def test_define_function_signature_validates_function_name():
    define_function_signature("hello_world", None, Signature())
    with raises(ValueError):
        define_function_signature("hello world", None, Signature())


class Container:
    def funcy(self):
        pass


def test_can_proxy_functions_with_mixed_args_and_varargs():
    def foo(a, *args):
        return (a, args)

    @proxies(foo)
    def bar(*args, **kwargs):
        return foo(*args, **kwargs)

    assert bar(1, 2) == (1, (2,))


def test_can_delegate_to_a_function_with_no_positional_args():
    def foo(a, b):
        return (a, b)

    @proxies(foo)
    def bar(**kwargs):
        return foo(**kwargs)

    assert bar(2, 1) == (2, 1)


@pytest.mark.parametrize(
    "func,args,expected",
    [
        (lambda: None, (), None),
        (lambda a: a**2, (2,), 4),
        (lambda *a: a, [1, 2, 3], (1, 2, 3)),
    ],
)
def test_can_proxy_lambdas(func, args, expected):
    @proxies(func)
    def wrapped(*args, **kwargs):
        return func(*args, **kwargs)

    assert wrapped.__name__ == "<lambda>"
    assert wrapped(*args) == expected


def test_can_proxy_async_functions():
    async def foo(a):
        return a

    @proxies(foo)
    async def bar(*args, **kwargs):
        return await foo(*args, **kwargs)

    assert iscoroutinefunction(bar)
    coro = bar(1)
    with pytest.raises(StopIteration) as stop:
        coro.send(None)
    assert stop.value.value == 1


def test_can_proxy_generator_functions():
    def foo(a):
        yield a
        return a + 1

    @proxies(foo)
    def bar(*args, **kwargs):
        return (yield from foo(*args, **kwargs))

    assert isgeneratorfunction(bar)
    gen = bar(1)
    assert next(gen) == 1
    with pytest.raises(StopIteration) as stop:
        next(gen)
    assert stop.value.value == 2


def test_can_proxy_async_generator_functions():
    async def foo(a):
        yield a

    @proxies(foo)
    async def bar(*args, **kwargs):
        async for value in foo(*args, **kwargs):
            yield value

    assert isasyncgenfunction(bar)
    agen = bar(1)
    with pytest.raises(StopIteration) as stop:
        agen.__anext__().send(None)
    assert stop.value.value == 1
    with pytest.raises(StopAsyncIteration):
        agen.__anext__().send(None)


def test_closing_proxied_generator_closes_the_inner_generator():
    closed = []

    def foo(a):
        yield a

    @proxies(foo)
    def bar(a):
        try:
            yield a
        finally:
            closed.append(a)

    gen = bar(1)
    assert next(gen) == 1
    gen.close()
    assert closed == [1]


def test_closing_proxied_async_generator_closes_the_inner_generator():
    closed = []

    async def foo(a):
        yield a

    @proxies(foo)
    async def bar(a):
        try:
            yield a
        finally:
            closed.append(a)

    agen = bar(1)
    with pytest.raises(StopIteration) as stop:
        agen.__anext__().send(None)
    assert stop.value.value == 1
    with pytest.raises(StopIteration):
        agen.aclose().send(None)
    assert closed == [1]


class Snowman:
    def __repr__(self):
        return "☃"


class BittySnowman:
    def __repr__(self):
        return "☃"


def test_can_handle_unicode_repr():
    def foo(x):
        pass

    assert repr_call(foo, [Snowman()], {}) == "foo(x=☃)"
    assert repr_call(foo, [], {"x": Snowman()}) == "foo(x=☃)"


class NoRepr:
    pass


def test_can_handle_repr_on_type():
    def foo(x):
        pass

    assert repr_call(foo, [Snowman], {}) == "foo(x=Snowman)"
    assert repr_call(foo, [NoRepr], {}) == "foo(x=NoRepr)"


def test_can_handle_repr_of_none():
    def foo(x):
        pass

    assert repr_call(foo, [None], {}) == "foo(x=None)"
    assert repr_call(foo, [], {"x": None}) == "foo(x=None)"


def test_kwargs_appear_in_arg_string():
    def varargs(*args, **kwargs):
        pass

    assert "x=1" in repr_call(varargs, (), {"x": 1})


def test_is_mock_with_negative_cases():
    assert not is_mock(None)
    assert not is_mock(1234)
    assert not is_mock(is_mock)
    assert not is_mock(BittySnowman())
    assert not is_mock("foobar")
    assert not is_mock(Mock(spec=BittySnowman))
    assert not is_mock(MagicMock(spec=BittySnowman))


def test_is_mock_with_positive_cases():
    assert is_mock(Mock())
    assert is_mock(MagicMock())
    assert is_mock(NonCallableMock())
    assert is_mock(NonCallableMagicMock())


class Target:
    def __init__(self, a, b):
        pass

    def method(self, a, b):
        pass


@pytest.mark.parametrize("target", [Target, Target(1, 2).method])
@pytest.mark.parametrize(
    "args,kwargs,expected",
    [
        ((), {}, set("ab")),
        ((1,), {}, set("b")),
        ((1, 2), {}, set()),
        ((), {"a": 1}, set("b")),
        ((), {"b": 2}, set("a")),
        ((), {"a": 1, "b": 2}, set()),
    ],
)
def test_required_args(target, args, kwargs, expected):
    # Mostly checking that `self` (and only self) is correctly excluded
    assert required_args(target, args, kwargs) == expected


def test_can_handle_unicode_identifier_in_same_line_as_lambda_def():
    # fmt: off
    pi = "π"; is_str_pi = lambda x: x == pi  # noqa: E702
    # fmt: on
    assert get_pretty_function_description(is_str_pi) == "lambda x: x == pi"


def test_too_many_posargs_fails():
    with pytest.raises(TypeError):
        st.times(time.min, time.max, st.none(), st.none()).validate()


def test_overlapping_posarg_kwarg_fails():
    with pytest.raises(TypeError):
        st.times(time.min, time.max, st.none(), timezones=st.just(None)).validate()


def test_inline_given_handles_self():
    # Regression test for https://github.com/HypothesisWorks/hypothesis/issues/961
    class Cls:
        def method(self, **kwargs):
            assert isinstance(self, Cls)
            assert kwargs["k"] is sentinel

    sentinel = object()
    given(k=st.just(sentinel))(Cls().method)()


def logged(f):
    @wraps(f)
    def wrapper(*a, **kw):
        return f(*a, **kw)

    return wrapper


class Bar:
    @logged
    def __init__(self, i: int):
        pass


@given(st.builds(Bar))
def test_issue_2495_regression(_):
    """See https://github.com/HypothesisWorks/hypothesis/issues/2495"""


def test_param_is_called_within_func():
    def f(any_name):
        any_name()

    assert is_first_param_referenced_in_function(f)


def test_param_is_called_within_subfunc():
    def f(any_name):
        def f2():
            any_name()

    assert is_first_param_referenced_in_function(f)


def test_param_is_not_called_within_func():
    def f(any_name):
        pass

    assert not is_first_param_referenced_in_function(f)


def test_param_called_within_defaults_on_error():
    # Create a function object for which we cannot retrieve the source.
    f = compile("lambda: ...", "_.py", "eval")
    assert is_first_param_referenced_in_function(f)


def _prep_source(*pairs):
    return [
        pytest.param(
            dedent(x).strip(), dedent(y).strip().encode(), id=f"case-{i}", marks=marks
        )
        for i, (x, y, *marks) in enumerate(pairs)
    ]


@pytest.mark.parametrize(
    "src, clean",
    _prep_source(
        ("", ""),
        ("def test(): pass", "def test(): pass"),
        ("def invalid syntax", "def invalid syntax"),
        ("def also invalid(", "def also invalid("),
        (
            """
            @example(1)
            @given(st.integers())
            def test(x):
                # line comment
                assert x  # end-of-line comment


                "Had some blank lines above"
            """,
            """
            def test(x):
                assert x
                "Had some blank lines above"
            """,
        ),
        (
            """
            @dec
            async def f():
                pass
            """,
            """
            async def f():
                pass
            """,
        ),
    ),
)
def test_clean_source(src, clean):
    assert reflection._clean_source(src).splitlines() == clean.splitlines()


def test_overlong_repr_warns():
    with pytest.warns(HypothesisWarning, match="overly large"):
        repr(LazyStrategy(st.one_of, [st.none()] * 10000, {}))


def identity(x):
    return x


class Identity:
    def __call__(self, x):
        return x

    def instance_identity(self, x):
        return x

    def instance_self(self):
        return self

    @staticmethod
    def static_identity(x):
        return x

    @classmethod
    def class_identity(cls, x):
        return x


@pytest.mark.parametrize(
    "f",
    [
        lambda x: x,
        identity,
        Identity(),
        Identity().instance_identity,
        Identity.static_identity,
        Identity.class_identity,
    ],
)
def test_is_identity(f):
    assert is_identity_function(f)


@example(Identity().instance_self)
@example(lambda x, y: x)
@example(lambda: None)
@given(st.functions(like=identity, returns=st.from_type(type).flatmap(st.from_type)))
def test_is_not_identity(f):
    obj = object()
    try:
        assume(f(obj) is not obj)  # not necessary but ...
    except TypeError:
        pass
    assert not is_identity_function(f)


@pytest.mark.parametrize(
    "f",
    [
        lambda x, y=None: x,  # this one would be fairly easy to recognize
        lambda x, y=None: y or x,  # ... but the general case is impossible
    ],
)
def test_is_unrecognized_identity(f):
    assert not is_identity_function(f)


def test_cache_key_size_is_bounded():
    # Modify co_consts because ("c" * 1000) may not be evaluated at compile time
    f = lambda x="a" * 1000, *, y="b" * 1000: "c"
    f.__code__ = f.__code__.replace(
        co_consts=tuple(c * 1000 if c == "c" else c for c in f.__code__.co_consts)
    )
    assert len(repr(lambda_sources._function_key(f))) > 3000
    assert len(repr(lambda_sources._function_key(f, bounded_size=True))) < 1000


def test_function_key_distinguishes_alpha_renames():
    # these terms are equivalent under the lambda calculus, but their
    # representations are not, so they should be cached differently.
    assert lambda_sources._function_key(lambda x: x) != lambda_sources._function_key(
        lambda y: y
    )


def test_import():
    import time as t

    f = lambda: t.ctime()
    assert get_pretty_function_description(f) == "lambda: t.ctime()"


@pytest.mark.parametrize("nop_on_f", [True, False])
def test_code_normalization(nop_on_f):
    f = lambda x: x
    g = lambda x: x
    h = f if nop_on_f else g
    assert lambda_sources._function_key(f) == lambda_sources._function_key(g)

    # Append a NOP to one of the bytecodes
    NOP_instr = bytes([lambda_sources._op.NOP, 0])
    h.__code__ = h.__code__.replace(co_code=h.__code__.co_code + NOP_instr)
    assert lambda_sources._function_key(f) != lambda_sources._function_key(g)

    # ...and then normalize g to match f (adding or removing a NOP)
    g.__code__ = lambda_sources._normalize_code(f, g)
    assert lambda_sources._function_key(f) == lambda_sources._function_key(g)


@pytest.mark.parametrize(
    "f, source",
    [
        (lambda x=1, *, y=2: (x, y), "lambda x=1, *, y=2: (x, y)"),
        (lambda x=1, *, y: (x, y), "lambda x=1, *, y: (x, y)"),
        (lambda x, *, y=2: (x, y), "lambda x, *, y=2: (x, y)"),
        (lambda x, *, y: (x, y), "lambda x, *, y: (x, y)"),
        (lambda *, y=2: (x, y), "lambda *, y=2: (x, y)"),  # noqa: F821
        (lambda *, y: (x, y), "lambda *, y: (x, y)"),  # noqa: F821
        (lambda x, /, y=1: (x, y), "lambda x, /, y=1: (x, y)"),
        (lambda x, /, y: (x, y), "lambda x, /, y: (x, y)"),
        (lambda x, /: (x, y), "lambda x, /: (x, y)"),  # noqa: F821
        (lambda x=1, /, y=2: (x, y), "lambda x=1, /, y=2: (x, y)"),
        (lambda x=1, /: (x, y), "lambda x=1, /: (x, y)"),  # noqa: F821
    ],
)
def test_lambda_mimicry_with_arg_defaults(f, source):
    assert get_pretty_function_description(f) == source
