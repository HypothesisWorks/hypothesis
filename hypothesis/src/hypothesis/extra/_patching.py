# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""
Write patches which add @example() decorators for discovered test cases.

Requires `hypothesis[codemods,ghostwriter]` installed, i.e. black and libcst.

This module is used by Hypothesis' builtin pytest plugin for failing test cases
discovered during testing, and by HypoFuzz for _covering_ test cases discovered
during fuzzing.
"""

import ast
import difflib
import hashlib
import inspect
import io
import re
import sys
import types
from ast import literal_eval
from collections.abc import Container, Iterator, Sequence
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from textwrap import indent
from typing import Any

import libcst as cst
from libcst import matchers as m
from libcst.codemod import CodemodContext, VisitorBasedCodemodCommand
from libcst.metadata import ExpressionContext, ExpressionContextProvider

from hypothesis.configuration import storage_directory
from hypothesis.version import __version__

try:
    import black
except ImportError:
    black = None  # type: ignore

HEADER = """\
From HEAD Mon Sep 17 00:00:00 2001
From: {author}
Date: {when:%a, %d %b %Y %H:%M:%S}
Subject: [PATCH] {msg}

---
"""
FAIL_MSG = "discovered failure"
_space_only_re = re.compile("^ +$", re.MULTILINE)
_leading_space_re = re.compile("(^[ ]*)(?:[^ \n])", re.MULTILINE)


def dedent(text: str) -> tuple[str, str]:
    # Simplified textwrap.dedent, for valid Python source code only
    text = _space_only_re.sub("", text)
    # pyrefly false alarm: https://github.com/facebook/pyrefly/issues/4886
    prefix: str = min(_leading_space_re.findall(text), key=len)
    return re.sub(r"(?m)^" + prefix, "", text), prefix


class AddExamplesCodemod(VisitorBasedCodemodCommand):
    DESCRIPTION = "Add explicit examples to failing tests."

    def __init__(
        self,
        context: CodemodContext,
        fn_examples: dict[str, list[tuple[cst.Call, str]]],
        strip_via: tuple[str, ...] = (),
        decorator: str = "example",
        width: int = 88,
    ):
        """Add @example() decorator(s) for failing test(s).

        `code` is the source code of the module where the test functions are defined.
        `fn_examples` is a dict of function name to list-of-failing-examples.
        """
        assert fn_examples, "This codemod does nothing without fn_examples."
        super().__init__(context)

        self.decorator_func = cst.parse_expression(decorator)
        self.line_length = width
        value_in_strip_via: Any = m.MatchIfTrue(
            lambda x: literal_eval(x.value) in strip_via
        )
        self.strip_matching = m.Call(
            m.Attribute(m.Call(), m.Name("via")),
            [m.Arg(m.SimpleString() & value_in_strip_via)],
        )

        # Codemod the failing test cases to Call nodes usable as decorators
        self.fn_examples = {
            k: tuple(
                d
                for (node, via) in nodes
                if (d := self.__call_node_to_example_dec(node, via))
            )
            for k, nodes in fn_examples.items()
        }

    def __call_node_to_example_dec(
        self, node: cst.Call, via: str
    ) -> cst.Decorator | None:
        # If we have black installed, remove trailing comma, _unless_ there's a comment
        node = node.with_changes(
            func=self.decorator_func,
            args=(
                [
                    a.with_changes(
                        comma=(
                            a.comma
                            if m.findall(a.comma, m.Comment())
                            else cst.MaybeSentinel.DEFAULT
                        )
                    )
                    for a in node.args
                ]
                if black
                else node.args
            ),
        )
        expr: cst.BaseExpression = cst.Call(
            func=cst.Attribute(node, cst.Name("via")),
            args=[cst.Arg(cst.SimpleString(repr(via)))],
        )
        if black:  # pragma: no branch
            try:
                pretty = black.format_str(
                    cst.Module([]).code_for_node(expr),
                    mode=black.Mode(line_length=self.line_length),
                )
            except (ImportError, AttributeError):  # pragma: no cover
                return None  # See https://github.com/psf/black/pull/4224
            expr = cst.parse_expression(pretty.strip())
        return cst.Decorator(expr)

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.FunctionDef:
        kept = [
            d
            for d in updated_node.decorators
            # `findall()` to see through the identity function workaround on py38
            if not m.findall(d, self.strip_matching)
        ]
        code_for_node = cst.Module([]).code_for_node
        existing = {code_for_node(d.decorator) for d in kept}
        # TODO: improve logic for where in the list to insert this decorator
        added = [
            d
            for d in self.fn_examples.get(updated_node.name.value, ())
            if code_for_node(d.decorator) not in existing
        ]
        return updated_node.with_changes(decorators=(*kept, *added))


def _only_call(module: Any) -> cst.Call:
    call = module.body[0].body[0].value
    assert isinstance(call, cst.Call), call
    return call


def _definitions(node: ast.AST, prefix: str = "") -> Iterator[tuple[str, Any]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = prefix + child.name
            yield name, child
            is_class = isinstance(child, ast.ClassDef)
            yield from _definitions(child, name + ("." if is_class else ".<locals>."))
        elif not isinstance(child, ast.expr):
            yield from _definitions(child, prefix)


@lru_cache(maxsize=32)
def _source_by_qualname(source: str) -> dict[str, list[tuple[int, str, str]]]:
    # not splitlines(), which also splits on characters which Python doesn't
    lines = source.split("\n")
    result: dict[str, list[tuple[int, str, str]]] = {}
    for name, node in _definitions(ast.parse(source)):
        start = min(n.lineno for n in [node, *node.decorator_list])
        code = "\n".join(lines[start - 1 : node.end_lineno]) + "\n"
        # other classes might have an identical method
        context = ""
        first = start - 1
        while first > 0 and source.count((context + code).rstrip()) > 1:
            first -= 1
            context = f"{lines[first]}\n{context}"
        result.setdefault(name, []).append((start, context, code))
    return result


def get_source(func: Any) -> tuple[str, str] | None:
    """The current source code of ``func``, or None if we can't find it. This is
    after any preceding lines which we need to tell it apart from identical code.

    Unlike inspect.getsource(), this is right even if the file has changed since we
    imported it, for example because someone applied a patch.
    """
    try:
        # @given wraps the test, without keeping its __qualname__
        func = inspect.unwrap(func.hypothesis.inner_test)
        source = Path(inspect.getsourcefile(func)).read_text(encoding="utf-8")  # type: ignore
        found = _source_by_qualname(source)[func.__qualname__]
    except Exception:
        return None
    lineno = func.__code__.co_firstlineno
    _, context, code = min(found, key=lambda item: abs(item[0] - lineno))
    return context, code


def _only_given_args(example: str, given_kwargs: Container[str]) -> str:
    """Remove arguments which aren't from @given, because @example() doesn't accept
    them. This includes ``self``, fixtures, and @pytest.mark.parametrize().

    We do this before parsing, because their reprs often aren't valid syntax. Test
    cases always have one argument per line.
    """
    match = re.fullmatch(r"(.*?\()\n(    .*\n)\)", example, flags=re.DOTALL)
    if match is None:
        return example
    start, arguments = match.groups()
    kept = [
        arg
        for arg in re.split(r"(?m)^(?=    \w+=)", arguments)
        if not (name := re.match(r"    (\w+)=", arg)) or name[1] in given_kwargs
    ]
    return f"{start}\n{''.join(kept)})"


def get_patch_for(
    func: Any,
    examples: Sequence[tuple[str, str]],
    *,
    strip_via: tuple[str, ...] = (),
) -> tuple[str, str, str] | None:
    # Skip this if we're unable to find the location of this function.
    try:
        module = sys.modules[func.__module__]
        file_path = Path(module.__file__)  # type: ignore
    except Exception:
        return None

    fname = (
        file_path.relative_to(Path.cwd())
        if file_path.is_relative_to(Path.cwd())
        else file_path
    )
    patch = _get_patch_for(
        func, examples, strip_via=strip_via, namespace=module.__dict__
    )
    if patch is None:
        return None

    before, after = patch
    return (str(fname), before, after)


# split out for easier testing of patches in hypofuzz, where the function to
# apply the patch to may not be loaded in sys.modules.
def _get_patch_for(
    func: Any,
    examples: Sequence[tuple[str, str]],
    *,
    strip_via: tuple[str, ...] = (),
    namespace: dict[str, Any],
) -> tuple[str, str] | None:
    source = get_source(func)
    if source is None:
        return None
    context, before = source

    modules_in_test_scope = sorted(
        ((k, v) for (k, v) in namespace.items() if isinstance(v, types.ModuleType)),
        key=lambda kv: len(kv[1].__name__),
    )

    # The printed examples might include object reprs which are invalid syntax,
    # so we parse here and skip over those.  If _none_ are valid, there's no patch.
    call_nodes: list[tuple[cst.Call, str]] = []

    # we want to preserve order, but remove duplicates.
    seen_examples = set()
    for ex, via in examples:
        ex = _only_given_args(ex, func.hypothesis._given_kwargs)
        try:
            module = cst.parse_module(ex)
            the_call = _only_call(module)
            if not the_call.args:
                # e.g. for stateful tests, which don't support explicit examples
                continue
            if (ex, via) in seen_examples:
                continue
            seen_examples.add((ex, via))

            # Check for st.data(), which doesn't support explicit examples
            data = m.Arg(m.Call(m.Name("data"), args=[m.Arg(m.Ellipsis())]))
            if m.matches(the_call, m.Call(args=[m.ZeroOrMore(), data, m.ZeroOrMore()])):
                return None

            # Many reprs use the unqualified name of the type, e.g. np.array()
            # -> array([...]), so here we find undefined names and look them up
            # on each module which was in the test's global scope.
            names = {}
            for anode in ast.walk(ast.parse(ex, "eval")):
                if (
                    isinstance(anode, ast.Name)
                    and isinstance(anode.ctx, ast.Load)
                    and anode.id not in names
                    and anode.id not in namespace
                ):
                    for k, v in modules_in_test_scope:
                        if anode.id in v.__dict__:
                            names[anode.id] = cst.parse_expression(f"{k}.{anode.id}")
                            break

            # LibCST doesn't track Load()/Store() state of names by default, so we have
            # to do a bit of a dance here, *and* explicitly handle keyword arguments
            # which are treated as Load() context - but even if that's fixed later
            # we'll still want to support older versions.
            with suppress(Exception):
                wrapper = cst.metadata.MetadataWrapper(module)
                kwarg_names = {
                    node.keyword  # type: ignore
                    for node in m.findall(wrapper, m.Arg(keyword=m.Name()))
                }
                the_call = _only_call(
                    m.replace(
                        wrapper,
                        m.Name(value=m.MatchIfTrue(names.__contains__))
                        & m.MatchMetadata(
                            ExpressionContextProvider, ExpressionContext.LOAD
                        )
                        & m.MatchIfTrue(lambda n, k=kwarg_names: n not in k),  # type: ignore
                        replacement=lambda node, _, ns=names: ns[node.value],  # type: ignore
                    )
                )
            call_nodes.append((the_call, via))
        except Exception:
            # we can't replace the existing examples if we're missing some new ones
            strip_via = tuple(v for v in strip_via if v != via)

    if not call_nodes:
        return None

    if (
        namespace.get("hypothesis") is sys.modules["hypothesis"]
        and "given" not in namespace  # more reliably present than `example`
    ):
        decorator_func = "hypothesis.example"
    else:
        decorator_func = "example"

    # Do the codemod and return a triple containing location and replacement info.
    dedented, prefix = dedent(before)
    try:
        node = cst.parse_module(dedented)
    except Exception:  # pragma: no cover
        # inspect.getsource() sometimes returns a decorator alone, which is invalid
        return None
    after = AddExamplesCodemod(
        CodemodContext(),
        fn_examples={func.__name__: call_nodes},
        strip_via=strip_via,
        decorator=decorator_func,
        width=88 - len(prefix),  # to match Black's default formatting
    ).transform_module(node)
    return (context + before, context + indent(after.code, prefix=prefix))


def _import_example(source: str) -> str:
    """Import ``example`` alongside ``given``, if we've used it without an import."""
    imported = {
        alias.asname or alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    if imported & {"example", "*"} or not re.search(r"(?m)^\s*@example\(", source):
        return source
    return re.sub(
        r"(?m)^from hypothesis import (\(\s*)?", r"\g<0>example, ", source, count=1
    )


def make_patch(
    triples: Sequence[tuple[str, str, str]],
    *,
    msg: str = "Hypothesis: add explicit examples",
    when: datetime | None = None,
    author: str = f"Hypothesis {__version__} <no-reply@hypothesis.works>",
) -> str:
    """Create a patch for (fname, before, after) triples."""
    assert triples, "attempted to create empty patch"
    when = when or datetime.now(tz=timezone.utc)

    by_fname: dict[Path, list[tuple[str, str]]] = {}
    for fname, before, after in triples:
        by_fname.setdefault(Path(fname), []).append((before, after))

    diffs = [HEADER.format(msg=msg, when=when, author=author)]
    for fname, changes in sorted(by_fname.items()):
        # read as bytes to keep the original newlines, which git requires
        source_before = source_after = fname.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in source_before else "\n"
        for before, after in changes:
            source_after = source_after.replace(
                before.rstrip().replace("\n", newline),
                after.rstrip().replace("\n", newline),
                1,
            )
        if source_after != source_before:
            source_after = _import_example(source_after)
        ud = difflib.unified_diff(
            # not splitlines(), which also splits on characters which git doesn't
            list(io.StringIO(source_before, newline="\n")),
            list(io.StringIO(source_after, newline="\n")),
            fromfile=f"./{fname}",  # git strips the first part of the path by default
            tofile=f"./{fname}",
        )
        # difflib.unified_diff omits the `\ No newline at end of file` marker
        # that git requires; add it ourselves. We check every line because the
        # marker may apply to a `-` line that isn't the last line of the diff.
        # See https://github.com/HypothesisWorks/hypothesis/issues/4744.
        lines = []
        for line in ud:
            if line.endswith("\n"):
                lines.append(line)
            else:
                lines.append(line + "\n")
                lines.append("\\ No newline at end of file\n")
        diffs.append("".join(lines))
    return "".join(diffs)


def save_patch(patch: str, *, slug: str = "") -> Path:
    assert re.fullmatch(r"|[a-z]+-", slug), f"malformed {slug=}"
    now = date.today().isoformat()
    cleaned = re.sub(r"^Date: .+?$", "", patch, count=1, flags=re.MULTILINE)
    hash8 = hashlib.sha1(cleaned.encode()).hexdigest()[:8]
    patches_dir = storage_directory("patches")
    patches_dir.create_if_missing()
    p = patches_dir.path / f"{now}--{slug}{hash8}.patch"
    p.write_text(patch, encoding="utf-8", newline="\n")
    return p.relative_to(Path.cwd())


def gc_patches(slug: str = "") -> None:  # pragma: no cover
    cutoff = date.today() - timedelta(days=7)
    for p in storage_directory("patches").path.glob(
        f"????-??-??--{slug}????????.patch"
    ):
        if date.fromisoformat(p.stem.split("--")[0]) < cutoff:
            p.unlink()
