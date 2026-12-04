# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import ast
import builtins
import cmath
import enum
import fractions
import inspect
import json
import math
import re
import socket
import subprocess
import sys
import time
import unittest
import unittest.mock
from collections.abc import KeysView, Sequence, Sized, ValuesView
from decimal import Decimal
from pathlib import Path
from textwrap import dedent
from types import FunctionType, ModuleType
from typing import Any, ForwardRef, Literal, TypeVar, get_args

import attr
import click
import pytest
from example_code import hypothesis as named_callable

import hypothesis
from hypothesis import HealthCheck, assume, settings, strategies as st
from hypothesis.errors import InvalidArgument, Unsatisfiable
from hypothesis.extra import cli, ghostwriter
from hypothesis.strategies import builds, from_type, just, lists, text
from hypothesis.strategies._internal.core import from_regex
from hypothesis.strategies._internal.lazy import LazyStrategy

varied_excepts = pytest.mark.parametrize("ex", [(), ValueError, (TypeError, re.error)])


pytestmark = pytest.mark.skipif(
    settings.get_current_profile_name() == "threading",
    reason="ghostwriter is not thread safe",
)


def get_test_function(source_code, settings_decorator=lambda fn: fn):
    # A helper function to get the dynamically-defined test function.
    # Note that this also tests that the module is syntatically-valid,
    # AND free from undefined names, import problems, and so on.
    namespace = {}
    try:
        exec(source_code, namespace)
    except Exception:
        print(f"************\n{source_code}\n************")
        raise
    tests = [
        v
        for k, v in namespace.items()
        if k.startswith(("test_", "Test")) and not isinstance(v, ModuleType)
    ]
    assert len(tests) == 1, tests
    return settings_decorator(tests[0])


@pytest.mark.parametrize(
    "badness", ["not an exception", BaseException, [ValueError], (Exception, "bad")]
)
def test_invalid_exceptions(badness):
    with pytest.raises(InvalidArgument):
        ghostwriter._check_except(badness)


def test_style_validation():
    ghostwriter._check_style("pytest")
    ghostwriter._check_style("unittest")
    with pytest.raises(InvalidArgument):
        ghostwriter._check_style("not a valid style")


@pytest.mark.parametrize(
    "msg", ["$$ this repr is not Python syntax $$", "$$.filter(_can_hash)"]
)
def test_strategies_with_invalid_syntax_repr_as_nothing(msg):

    class NoRepr:
        def __repr__(self):
            return msg

    s = just(NoRepr())
    assert repr(s) == f"just({msg})"
    assert ghostwriter._valid_syntax_repr(s)[1] == "nothing()"
    assert ghostwriter._valid_syntax_repr(s | just(1))[1] == "nothing()"


def takes_prefixes(
    a: Literal["builtins.marker"],
    b: Literal["__main__.marker"],
    c: Literal["hypothesis.strategies.marker"],
):
    assert (a, b, c) == (
        "builtins.marker",
        "__main__.marker",
        "hypothesis.strategies.marker",
    )


def test_preserves_module_prefixes_in_literals():
    get_test_function(ghostwriter.fuzz(takes_prefixes))()


class FormattedDefault:
    def __repr__(self):
        return '''lambda xs: f"{builtins.len(xs)=} {builtins.dict(𝚒𝚏=1)} {'\xa0'}"'''

    def __call__(self, xs):
        return f"builtins.len(xs)={len(xs)} {{'if': 1}} {chr(160)}"


def takes_formatted_default(callback=FormattedDefault()):
    assert callback([0]) == "builtins.len(xs)=1 {'if': 1} \xa0"


def test_preserves_debug_labels_and_keyword_spelling():
    get_test_function(ghostwriter.fuzz(takes_formatted_default))()


class NestedDebugCallback:
    def __repr__(self):
        return (
            'lambda obj: f"""{builtins.len([])=}|{obj:{(builtins.len([1])'
            ' # nested field\n) = }}|{builtins.len([1, 2])=}"""'
        )

    def __call__(self, obj):
        return eval(repr(self))(obj)


def takes_nested_debug_callback(callback=NestedDebugCallback()):
    class EchoSpec:
        def __format__(self, spec):
            return spec

    obj = EchoSpec()
    assert callback(obj) == NestedDebugCallback()(obj)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires PEP 701")
def test_nested_debug_field_preserves_the_format_spec():
    get_test_function(ghostwriter.fuzz(takes_nested_debug_callback))()


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires PEP 701")
def test_equals_in_fstring_comment():
    source = 'f"""{builtins.len([0])  # expected = 1\n}"""'
    namespace = {}
    exec(ghostwriter._make_test(set(), "result = " + source), namespace)
    assert namespace["result"] == "1"


@pytest.mark.parametrize(
    "source",
    [
        r'''rf"\{ (builtins.len({'x'})) =}"''',
        'f"{ (builtins.len([0])) =:02}"',
        pytest.param(
            'f"""{builtins.len([0])  # a comment\n = }"""',
            marks=pytest.mark.skipif(
                sys.version_info < (3, 12), reason="requires PEP 701"
            ),
        ),
    ],
)
def test_debug_field_keeps_its_display_text(source):
    namespace = {}
    exec(ghostwriter._make_test(set(), "result = " + source), namespace)
    assert namespace["result"] == eval(source, {"builtins": builtins})


def test_debug_field_with_python_311_ast_locations():
    source = 'f"{ (builtins.len([])) = }"'
    tree = ast.parse(source, mode="eval")
    # Python 3.11 gives the field the span of the entire f-string.
    ast.copy_location(tree.body.values[-1], tree.body)
    edits = ghostwriter._SourceEdits(source)
    edits.replace(source.index("builtins."), source.index("len"), "")
    assert eval(edits.render(tree), {}) == " (builtins.len([])) = 0"


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires PEP 701")
@pytest.mark.parametrize("prefix", ["f", "rf"])
@pytest.mark.parametrize("parameters", ["", "len=0, builtins=0"])
def test_debug_line_continuation_preserves_original_quoting(prefix, parameters):
    source = prefix + '"""literal { (\\\n builtins.len([0])) = }"""'
    body = f"def run({parameters}):\n    return {source}\nresult = run()"
    namespace = {}
    exec(ghostwriter._make_test(set(), body), namespace)
    assert namespace["result"] == eval(source, {"builtins": builtins})


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_unicode_line_separator_in_literal(newline):
    body = 'x = "a\u2028abcdefghijklmnop"\ny = "builtins.marker"\nz = builtins.len(x)\n'
    namespace = {}
    exec(ghostwriter._make_test(set(), body.replace("\n", newline)), namespace)
    assert (namespace["y"], namespace["z"]) == ("builtins.marker", 18)


def takes_qualified_defaults(
    other=named_callable,
    by_name=lambda text=1: hypothesis.strategies.text,
    by_alias=lambda st=1: hypothesis.strategies.text,
    by_builtin=lambda len: builtins.len(len),
):
    assert other is named_callable
    assert by_name() is text
    assert by_alias() is text
    assert by_builtin([0]) == 1


def test_qualified_callbacks_keep_their_bindings():
    get_test_function(ghostwriter.fuzz(takes_qualified_defaults))()


def length_of(obj: list[int], len: int = 0) -> int:
    return builtins.len(obj)


def length_with_shadowed_module(obj: list[int], len: int, builtins: int) -> int:
    return length_of(obj, len)


@pytest.mark.parametrize("target", [length_of, length_with_shadowed_module])
def test_parameter_shadows_builtin_call(target):
    get_test_function(ghostwriter.equivalent(len, target))()


def takes_quote_fill(callback=lambda xs: f"{builtins.len(xs):'>3}"):
    assert callback([0]) == "''1"


def test_quote_fill_in_callback():
    get_test_function(ghostwriter.fuzz(takes_quote_fill))()


def test_strategy_cleanup_preserves_user_filter_in_formatted_value():
    obj = unittest.mock.Mock()
    obj.filter.return_value = "filtered"
    source = 'f"{obj.filter(_can_hash)=}"'
    result = eval(
        ghostwriter._clean_strategy_repr(source), {"obj": obj, "_can_hash": hash}
    )
    assert result == "obj.filter(_can_hash)='filtered'"
    obj.filter.assert_called_once_with(hash)


def takes_cleanup_strings(a=".filter(_can_hash)", b="lambda x: <unknown>)"):
    assert a == ".filter(_can_hash)"
    assert b == "lambda x: <unknown>)"


def test_strategy_repr_cleanup_preserves_literal_values():
    get_test_function(ghostwriter.fuzz(takes_cleanup_strings))()


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            'tuples(integers().filter(_can_hash), integers().filter(bool), just(".filter(_can_hash)"))',
            'tuples(integers(), integers().filter(bool), just(".filter(_can_hash)"))',
        ),
        (
            'tuples(just(lambda x: <unknown>), just(lambda x: x), just("<unknown>"))',
            'tuples(just(lambda x: ...), just(lambda x: x), just("<unknown>"))',
        ),
    ],
)
def test_cleanup_only_changes_internal_strategy_expressions(source, expected):
    assert ghostwriter._clean_strategy_repr(source) == expected


class AnEnum(enum.Enum):
    a = "value of AnEnum.a"
    b = "value of AnEnum.b"


def takes_enum(foo=AnEnum.a):
    # This can only fail if we use the default argument to guess
    # that any instance of that enum type should be allowed.
    assert foo != AnEnum.b


def test_ghostwriter_exploits_arguments_with_enum_defaults():
    source_code = ghostwriter.fuzz(takes_enum)
    test = get_test_function(source_code)
    with pytest.raises(AssertionError):
        test()


StringModes = Literal["text", "binary", "lists()", "it's binary", 'say "don\'t text"']


def takes_string_literal(mode: StringModes):
    assert mode in get_args(StringModes)


def test_ghostwriter_preserves_string_literals():
    get_test_function(ghostwriter.fuzz(takes_string_literal))()


def takes_strategy_factory(factory=text):
    assert factory is text


def test_ghostwriter_qualifies_strategy_values():
    get_test_function(ghostwriter.fuzz(takes_strategy_factory))()


def takes_default_binding(callback=lambda text=1: text + 1):
    assert callback() == 2


def takes_comprehension_binding(
    callback=lambda values: [text + "!" for text in values],
):
    assert callback(["a"]) == ["a!"]


@pytest.mark.parametrize("func", [takes_default_binding, takes_comprehension_binding])
def test_ghostwriter_preserves_lambda_bindings(func):
    get_test_function(ghostwriter.fuzz(func))()


def takes_parameter_reference(callback=lambda text=1: text):
    assert callback() == 1, "lambda parameter reference changed"


def test_ghostwriter_preserves_lambda_parameter_reference():
    get_test_function(ghostwriter.fuzz(takes_parameter_reference))()


def takes_comprehension_callback(callback=lambda fs: [text() for text in fs]):
    assert callback([lambda: "ok"]) == ["ok"]


def takes_nested_comprehension(
    callback=lambda fs: [f for text in fs for f in (text, just)],
):
    assert callback([1]) == [1, just]


def takes_subscript_target(callback=lambda box: [None for box[text] in [1]]):
    box = {}
    callback(box)
    assert box == {text: 1}


def takes_assignment_callback(callback=lambda: ((text := 1), text)[1]):
    assert callback() == 1


@pytest.mark.parametrize(
    "target",
    [
        takes_comprehension_callback,
        takes_nested_comprehension,
        takes_subscript_target,
        takes_assignment_callback,
    ],
)
def test_preserves_callback_local_names(target):
    get_test_function(ghostwriter.fuzz(target))()


def takes_global_lambda_reference(callback=lambda: text):
    assert callback() is text


def takes_nested_strategy(
    callback=lambda: (lambda: text if text is not None else None)(),
):
    assert callback() is text


def takes_generator_strategy(callback=lambda: next(text if i else None for i in [1])):
    assert callback() is text


def takes_strategy_comparison(callback=lambda value: text if value is text else None):
    assert callback(text) is text
    assert callback(None) is None


def takes_local_comparison(callback=lambda text=1: text if text == 1 else None):
    assert callback() == 1


def takes_module_reference(
    value: fractions.Fraction, callback=lambda x: (fractions if x else None, fractions)
):
    assert callback(True) == (fractions, fractions)


@pytest.mark.parametrize(
    "target",
    [
        takes_global_lambda_reference,
        takes_nested_strategy,
        takes_generator_strategy,
        takes_strategy_comparison,
        takes_local_comparison,
        takes_module_reference,
    ],
)
def test_ghostwriter_qualifies_global_lambda_reference(target):
    get_test_function(ghostwriter.fuzz(target))()


def select_fractions(fractions):
    return lambda flag: fractions if flag else None


def module_default(value: fractions.Fraction, callback=select_fractions(fractions)):
    return callback(True)


def strategy_default(
    value: fractions.Fraction, callback=select_fractions(st.fractions)
):
    return callback(True)


def test_equivalent_keeps_distinct_callback_bindings():
    test = get_test_function(
        ghostwriter.equivalent(module_default, strategy_default),
        settings(derandomize=True, max_examples=30),
    )
    with unittest.mock.patch(
        f"{__name__}.module_default", wraps=module_default
    ) as calls:
        test()
    assert {call.kwargs["callback"](True) for call in calls.call_args_list} == {
        fractions,
        st.fractions,
    }


def test_discarded_union_member_does_not_supply_an_import():
    imports, source = ghostwriter._valid_syntax_repr(
        just(math.sqrt) | just(cmath.sqrt), qualified=True
    )
    assert source == "st.just(sqrt)"
    assert imports == {("math", "sqrt")}


@pytest.mark.parametrize(
    "source",
    [
        "lambda text=1: text",
        "lambda text=1, /: text",
        "lambda *, text=1: text",
        "lambda *text: text",
        "lambda **text: text",
        "lambda integers=1: integers",
        "lambda text=1: (lambda: text)()",
        "lambda text=1: (lambda f=text: f)()",
        'lambda text=1: f"{text!r}"',
        "lambda text=1: [text for _ in range(1)]",
        "lambda 𝑡𝑒𝑥𝑡=1: text",
    ],
)
def test_ghostwriter_preserves_lambda_parameter_uses(source):
    assert ghostwriter._st_strategy_names(f"just({source})") == f"st.just({source})"


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            "just(lambda: fractions if flag else None)",
            "st.just(lambda: fractions if flag else None)",
        ),
        (
            "just(lambda text=text: text)",
            "st.just(lambda text=st.text: text)",
        ),
        (
            "just(lambda f=(lambda text=1: text): text())",
            "st.just(lambda f=(lambda text=1: text): st.text())",
        ),
        (
            "tuples(just(lambda text=1: text), text())",
            "st.tuples(st.just(lambda text=1: text), st.text())",
        ),
    ],
)
def test_ghostwriter_distinguishes_local_and_global_names(source, expected):
    assert ghostwriter._st_strategy_names(source) == expected


def takes_formatter(formatter=lambda n: f"\t{{{just(n)!r}"):
    assert formatter(1) == "\t{just(1)"


def test_ghostwriter_preserves_escaped_braces_in_fstrings():
    get_test_function(ghostwriter.fuzz(takes_formatter))()


def test_ghostwriter_preserves_unicode_line_separators():
    source = 'tuples(just("\u2028"), text())'
    assert (
        ghostwriter._st_strategy_names(source)
        == 'st.tuples(st.just("\u2028"), st.text())'
    )


@pytest.mark.parametrize("source", ["just(lambda 𝑡𝑒𝑥𝑡: [𝑡𝑒𝑥𝑡])", "just(𝑡𝑒𝑥𝑡)"])
def test_ghostwriter_preserves_unicode_identifiers(source):
    assert ghostwriter._st_strategy_names(source) == f"st.{source}"


def test_ghostwriter_preserves_keyword_names():
    source = 'builds(dict, text=just("text"))'
    assert (
        ghostwriter._st_strategy_names(source)
        == 'st.builds(dict, text=st.just("text"))'
    )


def test_ghostwriter_qualifies_fstring_expressions():
    source = 'rf"π text {{x}} {just(1)!r}"'
    assert ghostwriter._st_strategy_names(source) == 'rf"π text {{x}} {st.just(1)!r}"'


def timsort(seq: Sequence[int]) -> list[int]:
    return sorted(seq)


def non_type_annotation(x: 3):  # type: ignore
    pass


def annotated_any(x: Any):
    pass


space_in_name = type("a name", (type,), {"__init__": lambda self, x: None})


class NotResolvable:
    def __init__(self, unannotated_required):
        pass


def non_resolvable_arg(x: NotResolvable):
    pass


def test_flattens_one_of_repr():
    strat = from_type(int | Sequence[int])
    assert repr(strat).count("one_of(") == 2
    assert ghostwriter._valid_syntax_repr(strat)[1].count("one_of(") == 1


def takes_keys(x: KeysView[int]) -> None:
    pass


def takes_values(x: ValuesView[int]) -> None:
    pass


def takes_match(x: re.Match[bytes]) -> None:
    pass


def takes_pattern(x: re.Pattern[str]) -> None:
    pass


def takes_sized(x: Sized) -> None:
    pass


def takes_frozensets(a: frozenset[int], b: frozenset[int]) -> None:
    pass


@attr.s()
class Foo:
    foo: str = attr.ib()


def takes_attrs_class(x: Foo) -> None:
    pass


@varied_excepts
@pytest.mark.parametrize(
    "func",
    [
        re.compile,
        json.loads,
        json.dump,
        timsort,
        ast.literal_eval,
        non_type_annotation,
        annotated_any,
        space_in_name,
        non_resolvable_arg,
        takes_keys,
        takes_values,
        takes_match,
        takes_pattern,
        takes_sized,
        takes_frozensets,
        takes_attrs_class,
    ],
)
def test_ghostwriter_fuzz(func, ex):
    source_code = ghostwriter.fuzz(func, except_=ex)
    get_test_function(source_code)


def test_socket_module():
    source_code = ghostwriter.magic(socket)
    exec(source_code, {})


def test_binary_op_also_handles_frozensets():
    # Using str.replace in a loop would convert `frozensets()` into
    # `st.frozenst.sets()` instead of `st.frozensets()`; fixed with re.sub.
    source_code = ghostwriter.binary_operation(takes_frozensets)
    exec(source_code, {})


def test_binary_op_with_numpy_arrays_includes_imports():
    # Regression test for issue #4576: binary_operation should include imports
    # for numpy strategies like arrays(), scalar_dtypes(), and array_shapes()
    pytest.importorskip("numpy")
    import numpy as np

    def numpy_add(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        return a + b

    source_code = ghostwriter.binary_operation(
        numpy_add, associative=True, commutative=True, identity=None
    )
    # Check that the necessary imports are present
    assert "from hypothesis.extra.numpy import" in source_code
    assert "arrays" in source_code
    assert "scalar_dtypes" in source_code
    assert "array_shapes" in source_code
    # Most importantly: the code should execute without NameError
    exec(source_code, {})


@varied_excepts
@pytest.mark.parametrize(
    "func", [re.compile, json.loads, json.dump, timsort, ast.literal_eval]
)
def test_ghostwriter_unittest_style(func, ex):
    source_code = ghostwriter.fuzz(func, except_=ex, style="unittest")
    assert issubclass(get_test_function(source_code), unittest.TestCase)


def takes_no_arguments():
    pass


@pytest.mark.parametrize(
    "writer",
    [
        ghostwriter.fuzz,
        lambda f: ghostwriter.equivalent(f, f),
        lambda f: ghostwriter.equivalent(f, f, allow_same_errors=True),
    ],
    ids=["fuzz", "equivalent", "equivalent_errors"],
)
def test_ghostwriter_rejects_functions_without_arguments(writer):
    with pytest.raises(InvalidArgument, match="no arguments to generate"):
        writer(takes_no_arguments)


def no_annotations(foo=None, *, bar=False):
    pass


def test_inference_from_defaults_and_none_booleans_reprs_not_just_and_sampled_from():
    source_code = ghostwriter.fuzz(no_annotations)
    assert "@given(foo=st.none(), bar=st.booleans())" in source_code


def hopefully_hashable(foo: set[Decimal]):
    pass


def test_no_hashability_filter():
    # In from_type, we ordinarily protect users from really weird cases like
    # `Decimal('snan')` - a unhashable value of a hashable type - but in the
    # ghostwriter we instead want to present this to the user for an explicit
    # decision.  They can pass `allow_nan=False`, fix their custom type's
    # hashing logic, or whatever else; simply doing nothing will usually work.
    source_code = ghostwriter.fuzz(hopefully_hashable)
    assert "@given(foo=st.sets(st.decimals()))" in source_code
    assert "_can_hash" not in source_code


@pytest.mark.parametrize(
    "gw,args",
    [
        (ghostwriter.fuzz, ["not callable"]),
        (ghostwriter.idempotent, ["not callable"]),
        (ghostwriter.roundtrip, []),
        (ghostwriter.roundtrip, ["not callable"]),
        (ghostwriter.equivalent, [sorted]),
        (ghostwriter.equivalent, [sorted, "not callable"]),
        (ghostwriter.magic, []),
        (ghostwriter.magic, [42]),
        (ghostwriter.binary_operation, [42]),
    ],
)
def test_invalid_func_inputs(gw, args):
    with pytest.raises(InvalidArgument):
        gw(*args)


class A:
    @classmethod
    def to_json(cls, obj: dict | list) -> str:
        return json.dumps(obj)

    @classmethod
    def from_json(cls, obj: str) -> dict | list:
        return json.loads(obj)

    @staticmethod
    def static_sorter(seq: Sequence[int]) -> list[int]:
        return sorted(seq)


@pytest.mark.parametrize(
    "gw,args",
    [
        (ghostwriter.fuzz, [A.static_sorter]),
        (ghostwriter.idempotent, [A.static_sorter]),
        (ghostwriter.roundtrip, [A.to_json, A.from_json]),
        (ghostwriter.equivalent, [A.to_json, json.dumps]),
    ],
)
def test_class_methods_inputs(gw, args):
    source_code = gw(*args)
    get_test_function(source_code)()


def test_run_ghostwriter_fuzz():
    # Our strategy-guessing code works for all the arguments to sorted,
    # and we handle positional-only arguments in calls correctly too.
    source_code = ghostwriter.fuzz(sorted)
    assert "st.nothing()" not in source_code
    get_test_function(source_code)()


class MyError(UnicodeDecodeError):
    pass


@pytest.mark.parametrize(
    "exceptions,output",
    [
        # Discard subclasses of other exceptions to catch, including non-builtins,
        # and replace OSError aliases with OSError.
        ((Exception, UnicodeError), "Exception"),
        ((UnicodeError, MyError), "UnicodeError"),
        ((IOError,), "OSError"),
        ((IOError, UnicodeError), "(OSError, UnicodeError)"),
    ],
)
def test_exception_deduplication(exceptions, output):
    _, body = ghostwriter._make_test_body(
        lambda x: None,
        ghost="",
        test_body="pass",
        except_=exceptions,
        style="pytest",
        annotate=False,
    )
    assert f"except {output}:" in body


def test_run_ghostwriter_roundtrip():
    # This test covers the whole lifecycle: first, we get the default code.
    # The first argument is unknown, so we fail to draw from st.nothing()
    source_code = ghostwriter.roundtrip(json.dumps, json.loads)
    with pytest.raises(Unsatisfiable):
        get_test_function(source_code)()

    # Replacing that nothing() with a strategy for JSON allows us to discover
    # two possible failures: `nan` is not equal to itself, and if dumps is
    # passed allow_nan=False it is a ValueError to pass a non-finite float.
    source_code = source_code.replace(
        "st.nothing()",
        "st.recursive(st.one_of(st.none(), st.booleans(), st.floats(), st.text()), "
        "lambda v: st.lists(v, max_size=2) | st.dictionaries(st.text(), v, max_size=2)"
        ", max_leaves=2)",
    )
    s = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
    try:
        get_test_function(source_code, settings_decorator=s)()
    except (AssertionError, ValueError, BaseExceptionGroup):
        pass

    # Finally, restricting ourselves to finite floats makes the test pass!
    source_code = source_code.replace(
        "st.floats()", "st.floats(allow_nan=False, allow_infinity=False)"
    )
    get_test_function(source_code, settings_decorator=s)()


@varied_excepts
@pytest.mark.parametrize("func", [sorted, timsort])
def test_ghostwriter_idempotent(func, ex):
    source_code = ghostwriter.idempotent(func, except_=ex)
    test = get_test_function(source_code)
    if "=st.nothing()" in source_code:
        with pytest.raises(Unsatisfiable):
            test()
    else:
        test()


def test_overlapping_args_use_union_of_strategies():
    def f(arg: int) -> None:
        pass

    def g(arg: float) -> None:
        pass

    source_code = ghostwriter.equivalent(f, g)
    assert "arg=st.one_of(st.integers(), st.floats())" in source_code


def test_module_with_mock_does_not_break():
    # Before we added an explicit check for unspec'd mocks, they would pass
    # through the initial validation and then fail when used in more detailed
    # logic in the ghostwriter machinery.
    ghostwriter.magic(unittest.mock)


def compose_types(x: type, y: type):
    pass


def test_unrepr_identity_elem():
    # Works with inferred identity element
    source_code = ghostwriter.binary_operation(compose_types)
    exec(source_code, {})
    # and also works with explicit identity element
    source_code = ghostwriter.binary_operation(compose_types, identity=type)
    exec(source_code, {})


@pytest.mark.parametrize(
    "strategy, imports",
    # The specifics don't matter much here; we're just demonstrating that
    # we can walk the strategy and collect all the objects to import.
    [
        # Lazy from_type() is handled without being unwrapped
        (LazyStrategy(from_type, (enum.Enum,), {}), {("enum", "Enum")}),
        # Mapped, filtered, and flatmapped check both sides of the method
        (
            builds(enum.Enum).map(Decimal),
            {("enum", "Enum"), ("decimal", "Decimal")},
        ),
        (
            builds(enum.Enum).flatmap(Decimal),
            {("enum", "Enum"), ("decimal", "Decimal")},
        ),
        (
            builds(enum.Enum).filter(Decimal).filter(re.compile),
            {("enum", "Enum"), ("decimal", "Decimal"), ("re", "compile")},
        ),
        # one_of() strategies recurse into all the branches
        (
            builds(enum.Enum) | builds(Decimal) | builds(re.compile),
            {("enum", "Enum"), ("decimal", "Decimal"), ("re", "compile")},
        ),
        # and builds() checks the arguments as well as the target
        (
            builds(enum.Enum, builds(Decimal), kw=builds(re.compile)),
            {("enum", "Enum"), ("decimal", "Decimal"), ("re", "compile")},
        ),
        # lists recurse on imports
        (
            lists(builds(Decimal)),
            {("decimal", "Decimal")},
        ),
        # find the needed import for from_regex if needed
        (
            from_regex(re.compile(".+")),
            {"re"},
        ),
        # but don't add superfluous imports
        (
            from_regex(".+"),
            set(),
        ),
    ],
)
def test_get_imports_for_strategy(strategy, imports):
    assert ghostwriter._imports_for_strategy(strategy) == imports


@pytest.fixture
def temp_script_file():
    """Fixture to yield a Path to a temporary file in the local directory. File name will end
    in .py and will include an importable function.
    """
    p = Path("my_temp_script.py")
    if p.exists():
        raise FileExistsError(f"Did not expect {p} to exist during testing")
    p.write_text(
        dedent("""
            def say_hello():
                print("Hello world!")
            """),
        encoding="utf-8",
    )
    yield p
    p.unlink()


@pytest.fixture
def temp_script_file_with_py_function():
    """Fixture to yield a Path to a temporary file in the local directory. File name will end
    in .py and will include an importable function named "py"
    """
    p = Path("my_temp_script_with_py_function.py")
    if p.exists():
        raise FileExistsError(f"Did not expect {p} to exist during testing")
    p.write_text(
        dedent("""
            def py():
                print('A function named "py" has been called')
            """),
        encoding="utf-8",
    )
    yield p
    p.unlink()


def test_obj_name(temp_script_file, temp_script_file_with_py_function):
    # Module paths (strings including a "/") should raise a meaningful UsageError
    with pytest.raises(click.exceptions.UsageError) as e:
        cli.obj_name("mydirectory/myscript.py")
    assert e.match(
        "Remember that the ghostwriter should be passed the name of a module, not a path."
    )
    # Windows paths (strings including a "\") should also raise a meaningful UsageError
    with pytest.raises(click.exceptions.UsageError) as e:
        cli.obj_name(R"mydirectory\myscript.py")
    assert e.match(
        "Remember that the ghostwriter should be passed the name of a module, not a path."
    )
    # File names of modules (strings ending in ".py") should raise a meaningful UsageError
    with pytest.raises(click.exceptions.UsageError) as e:
        cli.obj_name("myscript.py")
    assert e.match(
        "Remember that the ghostwriter should be passed the name of a module, not a file."
    )
    # File names of modules (strings ending in ".py") that exist should get a suggestion
    with pytest.raises(click.exceptions.UsageError) as e:
        cli.obj_name(str(temp_script_file))
    assert e.match(
        "Remember that the ghostwriter should be passed the name of a module, not a file."
        f"\n\tTry: hypothesis write {temp_script_file.stem}"
    )
    # File names of modules (strings ending in ".py") that define a py function should succeed
    assert isinstance(
        cli.obj_name(str(temp_script_file_with_py_function)), FunctionType
    )
    # A dotted name whose leading module can't be imported, and which has no
    # further dots to split off a class name, gets a meaningful UsageError.
    with pytest.raises(click.exceptions.UsageError) as e:
        cli.obj_name("nonexistentmodulexyz123.foo")
    assert e.match(
        "Failed to import the nonexistentmodulexyz123 module for introspection."
    )


def test_gets_public_location_not_impl_location():
    assert ghostwriter._get_module(assume) == "hypothesis"  # not "hypothesis.control"


class ForwardRefA:
    pass


T = TypeVar("T")


@pytest.mark.parametrize(
    "parameter, type_name",
    [
        (ForwardRef("this_ref_does_not_exist"), None),
        # `Callable[[X], ...]` args are passed through as a list; if any member
        # is unresolvable the whole list annotation is dropped rather than
        # partially rendered.
        ([ForwardRef("NopeNopeNope")], None),
        # `get_origin(int | str)` is `types.UnionType` (== `typing.Union` as of
        # Python 3.14), which we render as `typing.Union[...]`.
        (type(int | str), ghostwriter._AnnotationData("typing.Union", {"typing"})),
        (
            int | str,
            ghostwriter._AnnotationData("typing.Union[int, str]", {"typing"}),
        ),
        # An unparametrized generic like `list[T]`, where `T` is an unbound
        # TypeVar, is treated the same as the bare `list` type.
        (list[T], ghostwriter._AnnotationData("list", set())),
        # ForwardRef.evaluate() logic is new in 3.14
        *(
            []
            if sys.version_info[:2] < (3, 14)
            else [
                (
                    ForwardRef("ForwardRefA", owner=A),
                    ghostwriter._AnnotationData(
                        "test_ghostwriter.ForwardRefA", {"test_ghostwriter"}
                    ),
                )
            ]
        ),
    ],
)
def test_parameter_to_annotation(parameter, type_name):
    assert ghostwriter._parameter_to_annotation(parameter) == type_name


@pytest.mark.parametrize(
    "origin_type_data, annotations, expected",
    [
        (None, [], None),
        (
            ("typing.Optional", {"typing"}),
            [
                ghostwriter._AnnotationData("int", set()),
                ghostwriter._AnnotationData("None", set()),
            ],
            ghostwriter._AnnotationData("typing.Optional[int]", {"typing"}),
        ),
    ],
)
def test_join_generics(origin_type_data, annotations, expected):
    assert ghostwriter._join_generics(origin_type_data, annotations) == expected


@pytest.mark.parametrize(
    "docstring, expected",
    [
        # An unrecognised exception name is skipped rather than included.
        (":raises FooBarBazNotAnException: never happens", ()),
        # A builtin name which isn't an Exception subclass is also skipped.
        (":raises object: not really an exception", ()),
        (
            ":raises FooBarBazNotAnException: never happens\n:raises ValueError: bad",
            (ValueError,),
        ),
    ],
)
def test_exceptions_from_docstring_skips_unrecognised_names(docstring, expected):
    assert ghostwriter._exceptions_from_docstring(docstring) == expected


@pytest.mark.parametrize(
    "token, expected",
    [
        # "list of str": since `str` resolves directly, we never try the
        # singular-of-plural fallback.
        ("list of str", list[str]),
        # "tuple of int": elements resolve fine, but "tuple" isn't one of the
        # special-cased collection names, so we fall back to the bare "tuple".
        ("tuple of int", tuple),
        # Dotted names fall back to a module lookup.
        ("re.Pattern", re.Pattern),
    ],
)
def test_type_from_doc_fragment(token, expected):
    assert ghostwriter._type_from_doc_fragment(token) == expected


@pytest.mark.parametrize(
    "param, docstring, expected_repr",
    [
        # A trailing comma produces an empty token (skipped), and "quux" is not
        # a recognised type name (also skipped) - leaving just the `int` token.
        (
            inspect.Parameter("b", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            "b (int, quux, ): a param",
            "one_of(nothing(), integers())",
        ),
        # The default isn't one of the doc-derived elements/types, so it's
        # added as an extra sampled element.
        (
            inspect.Parameter("b", inspect.Parameter.POSITIONAL_OR_KEYWORD, default=5),
            "b (str): a string param",
            "one_of(just(5), text())",
        ),
        # The RST-style pattern matches, but "quux" resolves to nothing useful,
        # so we fall through the (empty) Google- and Numpy-style attempts and
        # end up guessing from the argument name instead.
        (
            inspect.Parameter("x", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ":type x: quux",
            "nothing()",
        ),
    ],
)
def test_strategy_for(param, docstring, expected_repr):
    assert repr(ghostwriter._strategy_for(param, docstring)) == expected_repr


@pytest.mark.parametrize(
    "name, expected_repr",
    [
        ("func", "functions()"),
        ("predicate", "functions(returns=booleans(), pure=True)"),
        ("lst", "lists(nothing())"),
        ("my_uuid", "uuids().map(str)"),
        ("is_active", "booleans()"),
        ("amount", "one_of(integers(), floats())"),
        ("offset", "integers()"),
        ("dropout", "floats(min_value=0, max_value=1)"),
        ("lat", "floats(min_value=-90, max_value=90)"),
        ("lon", "floats(min_value=-180, max_value=180)"),
        ("tolerance", "floats(min_value=0)"),
        ("alpha", "floats()"),
        ("email", "emails()"),
        ("slug", "from_regex('\\\\w+', fullmatch=True)"),
        ("char", "characters()"),
        ("path", "nothing()"),
        # plural fallback: no direct rule for "amounts", but "amount" resolves
        # to something non-empty, so we wrap it in a list.
        ("amounts", "lists(one_of(integers(), floats()))"),
    ],
)
def test_guess_strategy_by_argname(name, expected_repr):
    assert repr(ghostwriter._guess_strategy_by_argname(name)) == expected_repr


@pytest.mark.parametrize(
    "func, expected_names",
    [
        # `divmod`'s docstring doesn't start with "divmod(...)", so we can't
        # recover a signature from it at all.
        (divmod, []),
        # __build_class__'s docstring is "__build_class__(func, name, /,
        # *bases, [metaclass], **kwds)", exercising the "/" and "*" (and "**")
        # markers.
        (builtins.__build_class__, ["func", "name", "metaclass"]),
        # time.get_clock_info's docstring argument is "name: str", which is not
        # a valid Python identifier - so we stop parsing immediately.
        (time.get_clock_info, []),
    ],
)
def test_get_params_builtin_fn(func, expected_names):
    params = ghostwriter._get_params_builtin_fn(func)
    assert [p.name for p in params] == expected_names


def test_get_testable_functions_skips_callable_without_a_name():
    # A callable instance with no `__name__`/`__qualname__` can't be looked up
    # by qualified name, so it's silently dropped rather than raising.
    class Nameless:
        def __call__(self, x: int):
            pass

    assert ghostwriter._get_testable_functions(Nameless()) == {}


def test_magic_prefers_functions_defined_directly_in_a_package(tmp_path):
    pkg = tmp_path / "mypkg_for_magic_test"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(
        "from mypkg_for_magic_test.sub import sub_func\n\n"
        "def pkg_func(x: int) -> int:\n    return x\n",
        encoding="utf-8",
    )
    (pkg / "sub.py").write_text(
        "def sub_func(x: int) -> int:\n    return x\n", encoding="utf-8"
    )
    source_code = subprocess.check_output(
        [
            sys.executable,
            "-c",
            (
                "import mypkg_for_magic_test\n"
                "from hypothesis.extra import ghostwriter\n"
                "print(ghostwriter.magic(mypkg_for_magic_test))"
            ),
        ],
        cwd=tmp_path,
        encoding="utf-8",
    )
    assert "pkg_func" in source_code
    assert "sub_func" not in source_code


def test_magic_module_without_spec():
    # __spec__ is None for __main__ in scripts and the REPL, and for
    # dynamically created modules
    mod = ModuleType("my_script")
    mod.timsort = timsort
    assert "timsort" in ghostwriter.magic(mod)


def test_magic_does_not_merge_equivalent_functions_with_different_returns():
    # Two functions with the same (unqualified) name and parameters, but
    # different return-type annotations, aren't treated as equivalent - so we
    # get two separate fuzz tests rather than one equivalence test.
    ns_a: dict = {}
    exec("def foo(x: int) -> int:\n    return x\n", ns_a)
    foo_a = ns_a["foo"]
    foo_a.__module__ = "ghostwriter_test_mod_a"

    ns_b: dict = {}
    exec("def foo(x: int) -> str:\n    return str(x)\n", ns_b)
    foo_b = ns_b["foo"]
    foo_b.__module__ = "ghostwriter_test_mod_b"

    source_code = ghostwriter.magic(foo_a, foo_b)
    assert source_code.count("def test_fuzz_foo(") == 2
    assert "def test_equivalent_" not in source_code


@pytest.mark.parametrize("annotate", [True, False])
def test_idempotent_explicit_annotate(annotate):
    source_code = ghostwriter.idempotent(sorted, annotate=annotate)
    assert (" -> None" in source_code) == annotate


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"distributes_over": 42}, "must be an operation which"),
        (
            {
                "associative": False,
                "commutative": False,
                "identity": None,
                "distributes_over": None,
            },
            "at least one property",
        ),
    ],
)
def test_binary_operation_invalid_arguments(kwargs, match):
    with pytest.raises(InvalidArgument, match=match):
        ghostwriter.binary_operation(compose_types, **kwargs)


def test_binary_operation_merges_different_operand_strategies():
    def different_types_op(amount, text):
        return (amount, text)

    source_code = ghostwriter.binary_operation(different_types_op, identity=None)
    assert "one_of(" in source_code
    exec(source_code, {})


def test_ufunc_ghostwriter_function():
    numpy = pytest.importorskip("numpy")
    # numpy.isnan is a plain (non-generalized) ufunc none of whose type
    # signatures involve the object dtype.
    source_code = ghostwriter.ufunc(numpy.isnan)
    exec(source_code, {})
    # Also cover passing an explicit `annotate`, rather than the default None.
    source_code = ghostwriter.ufunc(numpy.isnan, annotate=True)
    exec(source_code, {})


def test_ufunc_ghostwriter_rejects_non_ufunc():
    with pytest.raises(InvalidArgument, match="does not seem to be a ufunc"):
        ghostwriter.ufunc(len)
