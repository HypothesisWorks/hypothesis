# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import operator
import re
import re._constants as sre
import re._parser as sre_parse
import string
import sys
import warnings
from dataclasses import dataclass
from re import Pattern
from typing import Any, NoReturn

from hypothesis import reject, strategies as st
from hypothesis.errors import InvalidArgument, NonPortableRegexWarning
from hypothesis.internal import charmap
from hypothesis.internal.charmap import as_general_categories
from hypothesis.internal.compat import add_note, int_to_byte
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.strategies import SearchStrategy
from hypothesis.strategies._internal.core import AnyStr
from hypothesis.strategies._internal.lazy import unwrap_strategies
from hypothesis.strategies._internal.strings import OneCharStringStrategy

SPACE_CHARS = set(" \t\n\r\f\v")
UNICODE_SPACE_CHARS = SPACE_CHARS | set("\x1c\x1d\x1e\x1f\x85")
UNICODE_DIGIT_CATEGORIES = {"Nd"}
UNICODE_SPACE_CATEGORIES = set(as_general_categories(["Z"]))
UNICODE_LETTER_CATEGORIES = set(as_general_categories(["L"]))
UNICODE_WORD_CATEGORIES = set(as_general_categories(["L", "N"]))

# This is verbose, but correct on all versions of Python
BYTES_ALL = {int_to_byte(i) for i in range(256)}
BYTES_DIGIT = {b for b in BYTES_ALL if re.match(b"\\d", b)}
BYTES_SPACE = {b for b in BYTES_ALL if re.match(b"\\s", b)}
BYTES_WORD = {b for b in BYTES_ALL if re.match(b"\\w", b)}
BINARY_CHAR = st.binary(min_size=1, max_size=1)
BYTES_LOOKUP = {
    sre.CATEGORY_DIGIT: BYTES_DIGIT,
    sre.CATEGORY_SPACE: BYTES_SPACE,
    sre.CATEGORY_WORD: BYTES_WORD,
    sre.CATEGORY_NOT_DIGIT: BYTES_ALL - BYTES_DIGIT,
    sre.CATEGORY_NOT_SPACE: BYTES_ALL - BYTES_SPACE,
    sre.CATEGORY_NOT_WORD: BYTES_ALL - BYTES_WORD,
}


GROUP_CACHE_STRATEGY: SearchStrategy[dict] = st.shared(
    st.builds(dict), key="hypothesis.regex.group_cache"
)


class IncompatibleWithAlphabet(InvalidArgument):
    pass


def _intervals_to_strategy(
    intervals: IntervalSet, *, description: str
) -> SearchStrategy[str]:
    # straightforward promotion of `intervals` into a OneCharStringStrategy, with some
    # error checking.
    if len(intervals) == 0:
        raise IncompatibleWithAlphabet(
            f"{description} does not match any character in the specified alphabet"
        )
    return OneCharStringStrategy(intervals)


@st.composite
def update_group(draw, group_name, strategy):
    cache = draw(GROUP_CACHE_STRATEGY)
    result = draw(strategy)
    cache[group_name] = result
    return result


@st.composite
def reuse_group(draw, group_name):
    cache = draw(GROUP_CACHE_STRATEGY)
    try:
        return cache[group_name]
    except KeyError:
        reject()


@st.composite
def group_conditional(draw, group_name, if_yes, if_no):
    cache = draw(GROUP_CACHE_STRATEGY)
    if group_name in cache:
        return draw(if_yes)
    else:
        return draw(if_no)


@st.composite
def clear_cache_after_draw(draw, base_strategy):
    cache = draw(GROUP_CACHE_STRATEGY)
    result = draw(base_strategy)
    cache.clear()
    return result


def chars_not_in_alphabet(alphabet: SearchStrategy | None, string: str) -> set[str]:
    # given a string, returns the characters which are not in the alphabet
    if alphabet is None:
        return set()
    return {c for c in string if c not in unwrap_strategies(alphabet).intervals}


@dataclass(slots=True, frozen=False)
class Context:
    flags: re.RegexFlag


class CharactersBuilder:
    """Helper object that collects the members of a regex character class
    and produces a strategy for the class.

    :param negate: If True, generate the complement of the configured set
    :param flags: Regex flags. They affect how and which characters are matched
    """

    def __init__(
        self,
        *,
        negate: bool = False,
        flags: re.RegexFlag = re.RegexFlag(0),
        alphabet: SearchStrategy,
    ):
        self._intervals = IntervalSet()
        self._whitelist_chars: set[str] = set()
        self._negate = negate
        self._flags = flags
        self.code_to_char: Any = chr
        self._alphabet = unwrap_strategies(alphabet)

    @property
    def strategy(self) -> SearchStrategy:
        """Returns resulting strategy that generates configured char set."""
        # A character class matches the union of its members
        multi_chars = {c for c in self._whitelist_chars if len(c) > 1}
        intervals = self._intervals | IntervalSet.from_string(
            "".join(self._whitelist_chars - multi_chars)
        )
        # or the complement of that union, if it's a negated class
        if self._negate:
            intervals = charmap.query() - intervals
            multi_chars.clear()
        # and finally we take the intersection with our alphabet
        intervals &= self._alphabet.intervals
        strategy = _intervals_to_strategy(intervals, description="This character class")
        if multi_chars:
            strategy |= st.sampled_from(sorted(multi_chars))
        return strategy

    def add_category(self, category):
        """Update unicode state to match sre_parse object ``category``."""
        # re.ASCII restricts the positive categories \d, \s, and \w to ascii
        # characters.  The negative categories \D, \S, and \W match the full
        # complement of their positive counterpart, so under re.ASCII they
        # match *more* characters, not fewer.
        max_codepoint = 127 if self._flags & re.ASCII else None
        if category in (sre.CATEGORY_DIGIT, sre.CATEGORY_NOT_DIGIT):
            intervals = charmap.query(
                categories=UNICODE_DIGIT_CATEGORIES, max_codepoint=max_codepoint
            )
        elif category in (sre.CATEGORY_SPACE, sre.CATEGORY_NOT_SPACE):
            if max_codepoint is None:
                intervals = charmap.query(
                    categories=UNICODE_SPACE_CATEGORIES,
                    include_characters=UNICODE_SPACE_CHARS,
                )
            else:
                intervals = IntervalSet.from_string("".join(SPACE_CHARS))
        elif category in (sre.CATEGORY_WORD, sre.CATEGORY_NOT_WORD):
            intervals = charmap.query(
                categories=UNICODE_WORD_CATEGORIES,
                max_codepoint=max_codepoint,
                include_characters="_",
            )
        else:
            raise NotImplementedError(f"Unknown character category: {category}")
        if category in (
            sre.CATEGORY_NOT_DIGIT,
            sre.CATEGORY_NOT_SPACE,
            sre.CATEGORY_NOT_WORD,
        ):
            intervals = charmap.query() - intervals
        self._intervals |= intervals

    def add_char(self, c: str) -> None:
        """Add given char to the whitelist."""
        self._whitelist_chars.add(c)
        swapped = c.swapcase()
        if (
            self._flags & re.IGNORECASE
            and swapped != c
            and re.match(
                re.escape(c), swapped, flags=re.IGNORECASE | (self._flags & re.ASCII)
            )
            is not None
        ):
            # Note that it is possible that `len(c.swapcase()) > 1`, and that
            # under re.ASCII non-ascii characters do not case-fold at all.
            self._whitelist_chars.add(swapped)


class BytesBuilder(CharactersBuilder):
    def __init__(self, *, negate: bool = False, flags: re.RegexFlag = re.RegexFlag(0)):
        self._whitelist_chars = set()
        self._negate = negate
        self._flags = flags
        self._alphabet = None
        self.code_to_char = int_to_byte

    @property
    def strategy(self):
        """Returns resulting strategy that generates configured char set."""
        allowed = self._whitelist_chars
        if self._negate:
            allowed = BYTES_ALL - allowed
        return st.sampled_from(sorted(allowed))

    def add_category(self, category):
        """Update characters state to match sre_parse object ``category``."""
        self._whitelist_chars |= BYTES_LOOKUP[category]


@st.composite
def maybe_pad(draw, regex, strategy, left_pad_strategy, right_pad_strategy):
    """Attempt to insert padding around the result of a regex draw while
    preserving the match."""
    result = draw(strategy)
    left_pad = draw(left_pad_strategy)
    if left_pad and regex.search(left_pad + result):
        result = left_pad + result
    right_pad = draw(right_pad_strategy)
    if right_pad and regex.search(result + right_pad):
        result += right_pad
    return result


def base_regex_strategy(
    regex: Pattern[AnyStr],
    *,
    parsed: sre_parse.SubPattern | None = None,
    alphabet: SearchStrategy | None,
) -> SearchStrategy:
    if parsed is None:
        parsed = sre_parse.parse(regex.pattern, flags=regex.flags)
    try:
        s = _strategy(
            parsed,
            context=Context(flags=re.RegexFlag(regex.flags)),
            is_unicode=isinstance(regex.pattern, str),
            alphabet=alphabet,
        )
    except Exception as err:
        add_note(err, f"{alphabet=} {regex=}")
        raise
    return clear_cache_after_draw(s)


JSONSCHEMA_SYNTAX_CHARS = frozenset("^$\\.*+?()[]{}|")
JSONSCHEMA_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "/": "/"} | {
    c: c for c in JSONSCHEMA_SYNTAX_CHARS
}
JSONSCHEMA_RANGE_QUANTIFIER = re.compile(r"([0-9]+)(,([0-9]*))?\}")
JSONSCHEMA_NUMERIC_ESCAPE = re.compile(
    r"x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|u\{([0-9a-fA-F]+)\}"
)
JSONSCHEMA_SURROGATE_PAIR = re.compile(
    r"u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})"
)
JSONSCHEMA_GROUP_NAME = re.compile(r"<([^>]*)>")
JSONSCHEMA_DIGITS = re.compile(r"[0-9]+")


def _ecma_class(chars: str, *, negate: bool = False) -> str:
    # The body of a Python character class matching exactly `chars`, or with
    # negate=True everything else - because unlike Python, ECMAScript's \d, \w,
    # and \s (without flags) match the same characters regardless of Unicode mode.
    intervals = IntervalSet.from_string(chars)
    if negate:
        intervals = charmap.query(categories=charmap.categories()) - intervals
    return "".join(
        re.escape(chr(lo)) + (f"-{re.escape(chr(hi))}" if lo < hi else "")
        for lo, hi in intervals.intervals
    )


ECMA_WORD_CHARS = string.ascii_letters + string.digits + "_"
ECMA_SPACE_CHARS = "\t\n\v\f\r \xa0     　﻿" + "".join(map(chr, range(0x2000, 0x200B)))
JSONSCHEMA_CLASS_ESCAPES = {
    "d": _ecma_class(string.digits),
    "D": _ecma_class(string.digits, negate=True),
    "w": _ecma_class(ECMA_WORD_CHARS),
    "W": _ecma_class(ECMA_WORD_CHARS, negate=True),
    "s": _ecma_class(ECMA_SPACE_CHARS),
    "S": _ecma_class(ECMA_SPACE_CHARS, negate=True),
}
# We write word-boundary assertions using only negative lookarounds, because
# our strategy would generate the contents of a positive lookaround.
_AFTER_WORD = rf"(?<![{JSONSCHEMA_CLASS_ESCAPES['W']}])(?<!\A)"
_BEFORE_WORD = rf"(?![{JSONSCHEMA_CLASS_ESCAPES['W']}])(?!\Z)"
_AFTER_NONWORD = rf"(?<![{JSONSCHEMA_CLASS_ESCAPES['w']}])"
_BEFORE_NONWORD = rf"(?![{JSONSCHEMA_CLASS_ESCAPES['w']}])"
JSONSCHEMA_BOUNDARY_ESCAPES = {
    "b": f"(?:{_AFTER_WORD}{_BEFORE_NONWORD}|{_AFTER_NONWORD}{_BEFORE_WORD})",
    "B": f"(?:{_AFTER_WORD}{_BEFORE_WORD}|{_AFTER_NONWORD}{_BEFORE_NONWORD})",
}


def jsonschema_regex_to_python(pattern: str) -> str:
    """Translate an ECMA 262 regex, as used by JSON Schema, into a Python regex
    which matches the same strings.

    Emits a NonPortableRegexWarning if the pattern goes beyond the subset of
    regex syntax recommended by the JSON Schema spec, and raises InvalidArgument
    if it is invalid or uses a feature that we cannot translate.
    """
    nonportable: list[str] = []
    # Some syntax is only valid with, or only valid without, ECMAScript's "u" flag
    flags = set()
    start = 0

    def fail(reason: str) -> NoReturn:
        raise InvalidArgument(
            f"{pattern=} is not supported by dialect='jsonschema': "
            f"{reason} at index {start}"
        )

    def warn(reason: str, *, unicode: bool | None = None) -> None:
        nonportable.append(f"{reason} at index {start}")
        if unicode is not None:
            flags.add(unicode)
            if len(flags) > 1:
                fail(
                    "mixing syntax which is only valid with ECMAScript's unicode "
                    f"flag and syntax which is only valid without it; {reason}"
                )

    def escape(i: int, *, in_class: bool) -> tuple[str, str, int]:
        # Parse the escape sequence following the backslash at pattern[i - 1],
        # returning (kind, value, index after the escape).  A "char" value is a
        # literal character, a "class" is the body of a character class, and
        # an "atom" or "assertion" is a complete Python regex.
        c = pattern[i : i + 1]
        seq = f"'\\{c}'"
        if not c:
            fail("trailing backslash")
        if c in JSONSCHEMA_ESCAPES:
            return "char", JSONSCHEMA_ESCAPES[c], i + 1
        if c == "-" and in_class:
            return "char", c, i + 1
        if c in JSONSCHEMA_CLASS_ESCAPES:
            warn(f"character class escape {seq}")
            return "class", JSONSCHEMA_CLASS_ESCAPES[c], i + 1
        if c in "fv":
            warn(f"escape {seq}")
            return "char", {"f": "\f", "v": "\v"}[c], i + 1
        if c == "0":
            if JSONSCHEMA_DIGITS.match(pattern, i + 1):
                fail("unsupported octal escape")
            warn(f"escape {seq}")
            return "char", "\0", i + 1
        if c == "b" and in_class:
            warn(f"escape {seq}")
            return "char", "\b", i + 1
        if c in "xu":
            if match := JSONSCHEMA_SURROGATE_PAIR.match(pattern, i):
                hi, lo = (int(x, 16) for x in match.groups())
                codepoint = 0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00)
            elif match := JSONSCHEMA_NUMERIC_ESCAPE.match(pattern, i):
                codepoint = int(next(filter(None, match.groups())), 16)
            if match is not None:
                if codepoint > sys.maxunicode:
                    fail("invalid unicode escape")
                # Without the unicode flag, these would mean something else
                needs_unicode = codepoint > 0xFFFF or "{" in match[0]
                warn("numeric character escape", unicode=needs_unicode or None)
                return "char", chr(codepoint), match.end()
        if c == "c":
            letter = pattern[i + 1 : i + 2]
            if not letter or letter not in string.ascii_letters:
                fail(f"invalid escape {seq}")
            warn("control character escape")
            return "char", chr(ord(letter) % 32), i + 2
        if c in "pP" and pattern.startswith("{", i + 1):
            fail("unsupported unicode property escape")
        if match := JSONSCHEMA_DIGITS.match(pattern, i):
            if in_class:
                fail("unsupported octal escape")
            warn("backreference")
            return "atom", f"(?:\\{match[0]})", match.end()
        if c == "k":
            match = JSONSCHEMA_GROUP_NAME.match(pattern, i + 1)
            if in_class or match is None:
                fail("invalid named backreference")
            warn("named backreference")
            return "atom", f"(?P={match[1]})", match.end()
        if c in JSONSCHEMA_BOUNDARY_ESCAPES and not in_class:
            warn(f"word boundary assertion {seq}")
            return "assertion", JSONSCHEMA_BOUNDARY_ESCAPES[c], i + 1
        # In ECMAScript, any other escaped character just matches itself.
        warn(f"identity escape {seq}, which matches a literal {c!r},", unicode=False)
        return "char", c, i + 1

    out = []
    groups: list[bool] = []  # for each open group, can it be repeated?
    repeatable = False
    i = 0
    while i < len(pattern):
        start = i
        c = pattern[i]
        i += 1
        can_repeat, repeatable = repeatable, True
        if c == "\\":
            kind, value, i = escape(i, in_class=False)
            if kind == "char":
                value = re.escape(value)
            elif kind == "class":
                value = f"[{value}]"
            out.append(value)
            repeatable = kind != "assertion"
        elif c == ".":
            # ECMAScript has more line terminators than Python's "\n"
            out.append(r"[^\n\r  ]")
        elif c == "$":
            # In Python, "$" also matches before a trailing newline
            out.append(r"\Z")
            repeatable = False
        elif c in "^|":
            out.append(c)
            repeatable = False
        elif c == "(":
            repeatable = False
            if not pattern.startswith("?", i):
                groups.append(True)
                out.append(c)
            elif pattern.startswith(("?=", "?!"), i):
                groups.append(False)
                out.append(pattern[start : (i := i + 2)])
            elif pattern.startswith(("?<=", "?<!"), i):
                warn("lookbehind assertion")
                groups.append(False)
                out.append(pattern[start : (i := i + 3)])
            elif pattern.startswith("?:", i):
                warn("non-capturing group")
                groups.append(True)
                out.append(pattern[start : (i := i + 2)])
            elif match := JSONSCHEMA_GROUP_NAME.match(pattern, i + 1):
                warn("named group")
                groups.append(True)
                out.append(f"(?P<{match[1]}>")
                i = match.end()
            else:
                fail("invalid group")
        elif c == ")":
            if not groups:
                fail("unbalanced parenthesis")
            repeatable = groups.pop()
            out.append(c)
        elif c == "[":
            members = []  # (kind, value), where "-" is an unescaped hyphen
            negate = pattern.startswith("^", i)
            i += negate
            while (c := pattern[i : i + 1]) != "]":
                if not c:
                    fail("unterminated character class")
                i += 1
                if c == "\\":
                    kind, value, i = escape(i, in_class=True)
                    members.append((kind, value))
                else:
                    if c == "[":
                        warn("unescaped '[' in character class")
                    members.append(("-" if c == "-" else "char", c))
            i += 1
            if not members:
                # Python does not allow empty classes, which in ECMAScript
                # match nothing - or if negated, any character.
                warn("empty character class")
                out.append(r"[\s\S]" if negate else r"[^\s\S]")
                continue
            out.append("[^" if negate else "[")
            j = 0
            while j < len(members):
                kind, lo = members[j]
                is_range = j + 2 < len(members) and members[j + 1][0] == "-"
                if (kind == "-" and 0 < j < len(members) - 1) or (
                    is_range and "-" in (kind, members[j + 2][0])
                ):
                    warn("ambiguous '-' in character class")
                if is_range:
                    hi_kind, hi = members[j + 2]
                    if "class" in (kind, hi_kind):
                        # ECMAScript treats this as two atoms and a literal "-"
                        warn(
                            "character class escape as endpoint of a range",
                            unicode=False,
                        )
                        fragments = [(kind, lo), ("-", "-"), (hi_kind, hi)]
                    elif lo > hi:
                        fail("invalid character range")
                    else:
                        fragments = [("class", f"{re.escape(lo)}-{re.escape(hi)}")]
                    j += 3
                else:
                    fragments = [(kind, lo)]
                    j += 1
                out.extend(v if k == "class" else re.escape(v) for k, v in fragments)
            out.append("]")
        elif c in "*+?" or (c == "{" and JSONSCHEMA_RANGE_QUANTIFIER.match(pattern, i)):
            if not can_repeat:
                fail("nothing to repeat")
            if c == "{":
                match = JSONSCHEMA_RANGE_QUANTIFIER.match(pattern, i)
                assert match is not None
                lo, _, hi = match.groups()
                if hi and int(lo) > int(hi):
                    fail("invalid quantifier")
                i = match.end()
            i += pattern.startswith("?", i)
            out.append(pattern[start:i])
            repeatable = False
        else:
            if c in "{}]":
                warn(f"unescaped {c!r}", unicode=False)
            out.append(re.escape(c))
    start = len(pattern)
    if groups:
        fail("unterminated group")
    result = "".join(out)
    try:
        re.compile(result)
    except re.error as err:
        raise InvalidArgument(
            f"{pattern=} is not supported by dialect='jsonschema': {err}"
        ) from err
    if nonportable:
        warnings.warn(
            f"{pattern=} will be interpreted as an ECMAScript regex, but uses syntax "
            "outside of the portable subset recommended by JSON Schema, which other "
            f"implementations may not support: {'; '.join(nonportable)}.  See "
            "https://json-schema.org/understanding-json-schema/reference/"
            "regular_expressions",
            NonPortableRegexWarning,
            stacklevel=2,
        )
    return result


def regex_strategy(
    regex: AnyStr | Pattern[AnyStr],
    fullmatch: bool,
    *,
    alphabet: SearchStrategy | None,
    _temp_jsonschema_hack_no_end_newline: bool = False,
) -> SearchStrategy:
    if not isinstance(regex, Pattern):
        regex = re.compile(regex)

    is_unicode = isinstance(regex.pattern, str)

    parsed = sre_parse.parse(regex.pattern, flags=regex.flags)

    if fullmatch:
        if not parsed:
            return st.just("" if is_unicode else b"")
        return base_regex_strategy(regex, parsed=parsed, alphabet=alphabet).filter(
            regex.fullmatch
        )

    if not parsed:
        if is_unicode:
            assert alphabet is not None
            return st.text(alphabet=alphabet)
        else:
            return st.binary()

    if is_unicode:
        assert alphabet is not None
        base_padding_strategy: SearchStrategy = st.text(alphabet=alphabet)
        empty: SearchStrategy = st.just("")
        newline: SearchStrategy = st.just("\n")
    else:
        base_padding_strategy = st.binary()
        empty = st.just(b"")
        newline = st.just(b"\n")

    right_pad = base_padding_strategy
    left_pad = base_padding_strategy

    if parsed[-1][0] == sre.AT:
        if parsed[-1][1] == sre.AT_END_STRING:
            right_pad = empty
        elif parsed[-1][1] == sre.AT_END:
            if regex.flags & re.MULTILINE:
                right_pad = st.one_of(
                    empty, st.builds(operator.add, newline, right_pad)
                )
            else:
                right_pad = st.one_of(empty, newline)

            # This will be removed when a regex-syntax-translation library exists.
            # It's a pretty nasty hack, but means that we can match the semantics
            # of JSONschema's compatible subset of ECMA regex, which is important
            # for hypothesis-jsonschema and Schemathesis. See e.g.
            # https://github.com/schemathesis/schemathesis/issues/1241
            if _temp_jsonschema_hack_no_end_newline:
                right_pad = empty

    if parsed[0][0] == sre.AT:
        if parsed[0][1] == sre.AT_BEGINNING_STRING:
            left_pad = empty
        elif parsed[0][1] == sre.AT_BEGINNING:
            if regex.flags & re.MULTILINE:
                left_pad = st.one_of(empty, st.builds(operator.add, left_pad, newline))
            else:
                left_pad = empty

    base = base_regex_strategy(regex, parsed=parsed, alphabet=alphabet).filter(
        regex.search
    )

    return maybe_pad(regex, base, left_pad, right_pad)


def _strategy(
    codes: sre_parse.SubPattern,
    context: Context,
    is_unicode: bool,
    *,
    alphabet: SearchStrategy | None,
) -> SearchStrategy:
    """Convert SRE regex parse tree to strategy that generates strings matching
    that regex represented by that parse tree.

    `codes` is either a list of SRE regex elements representations or a
    particular element representation. Each element is a tuple of element code
    (as string) and parameters. E.g. regex 'ab[0-9]+' compiles to following
    elements:

        [
            (LITERAL, 97),
            (LITERAL, 98),
            (MAX_REPEAT, (1, 4294967295, [
                (IN, [
                    (RANGE, (48, 57))
                ])
            ]))
        ]

    The function recursively traverses regex element tree and converts each
    element to strategy that generates strings that match that element.

    Context stores
    1. List of groups (for backreferences)
    2. Active regex flags (e.g. IGNORECASE, DOTALL, UNICODE, they affect
       behavior of various inner strategies)
    """

    def recurse(codes):
        return _strategy(codes, context, is_unicode, alphabet=alphabet)

    empty: Any = "" if is_unicode else b""
    to_char: Any = chr if is_unicode else int_to_byte

    if not isinstance(codes, tuple):
        # List of codes
        strategies = []

        i = 0
        while i < len(codes):
            if codes[i][0] == sre.LITERAL and not context.flags & re.IGNORECASE:
                # Merge subsequent "literals" into one `just()` strategy
                # that generates corresponding text if no IGNORECASE
                j = i + 1
                while j < len(codes) and codes[j][0] == sre.LITERAL:
                    j += 1

                if i + 1 < j:
                    chars = empty.join(to_char(charcode) for _, charcode in codes[i:j])
                    if invalid := chars_not_in_alphabet(alphabet, chars):
                        raise IncompatibleWithAlphabet(
                            f"Literal {chars!r} contains characters {invalid!r} "
                            f"which are not in the specified alphabet"
                        )
                    strategies.append(st.just(chars))
                    i = j
                    continue

            strategies.append(recurse(codes[i]))
            i += 1

        # We handle this separately at the top level, but some regex can
        # contain empty lists internally, so we need to handle this here too.
        if not strategies:
            return st.just(empty)

        if len(strategies) == 1:
            return strategies[0]
        return st.tuples(*strategies).map(empty.join)
    else:
        # Single code
        code, value = codes
        if code == sre.LITERAL:
            # Regex 'a' (single char)
            c = to_char(value)
            if chars_not_in_alphabet(alphabet, c):
                raise IncompatibleWithAlphabet(
                    f"Literal {c!r} is not in the specified alphabet"
                )
            if (
                context.flags & re.IGNORECASE
                and c != c.swapcase()
                and re.match(
                    re.escape(c),
                    c.swapcase(),
                    re.IGNORECASE | (context.flags & re.ASCII),
                )
                is not None
                and not chars_not_in_alphabet(alphabet, c.swapcase())
            ):
                # We do the explicit check for swapped-case matching because
                # eg 'ß'.upper() == 'SS' and ignorecase doesn't match it.
                return st.sampled_from([c, c.swapcase()])
            return st.just(c)

        elif code == sre.NOT_LITERAL:
            # Regex '[^a]' (negation of a single char)
            c = to_char(value)
            blacklist = {c}
            if (
                context.flags & re.IGNORECASE
                and re.match(
                    re.escape(c),
                    c.swapcase(),
                    re.IGNORECASE | (context.flags & re.ASCII),
                )
                is not None
            ):
                # There are a few cases where .swapcase() returns two characters,
                # but is still a case-insensitive match.  In such cases we add *both*
                # characters to our blacklist, to avoid doing the wrong thing for
                # patterns such as r"[^\u0130]+" where "i\u0307" matches.
                #
                # (that's respectively 'Latin letter capital I with dot above' and
                # 'latin latter i' + 'combining dot above'; see issue #2657)
                #
                # As a final additional wrinkle, "latin letter capital I" *also*
                # case-insensitive-matches, with or without combining dot character.
                # We therefore have to chain .swapcase() calls until a fixpoint.
                stack = [c.swapcase()]
                while stack:
                    for char in stack.pop():
                        blacklist.add(char)
                        stack.extend(set(char.swapcase()) - blacklist)

            if is_unicode:
                return _intervals_to_strategy(
                    unwrap_strategies(alphabet).intervals
                    & charmap.query(exclude_characters=blacklist),
                    description=f"The negated literal {c!r}",
                )
            else:
                return BINARY_CHAR.filter(lambda c: c not in blacklist)

        elif code == sre.CATEGORY:  # pragma: no cover  # python 3.16+
            # For single-element category regexes like '\w' or '[\w]', python 3.16+
            # emits sre.CATEGORY directly. Previously it was always wrapped in sre.IN.
            return recurse((sre.IN, [(sre.CATEGORY, value)]))

        elif code == sre.IN:
            # Regex '[abc0-9]' (set of characters)
            negate = value[0][0] == sre.NEGATE
            if is_unicode:
                assert alphabet is not None
                builder = CharactersBuilder(
                    flags=context.flags, negate=negate, alphabet=alphabet
                )
            else:
                builder = BytesBuilder(flags=context.flags, negate=negate)

            for charset_code, charset_value in value:
                if charset_code == sre.NEGATE:
                    # Regex '[^...]' (negation)
                    # handled by builder = CharactersBuilder(...) above
                    pass
                elif charset_code == sre.LITERAL:
                    # Regex '[a]' (single char)
                    # Note that we do not check the alphabet here: the class
                    # matches the union of its members, so it only becomes
                    # incompatible if *no* member intersects the alphabet -
                    # which .strategy checks for.
                    builder.add_char(builder.code_to_char(charset_value))
                elif charset_code == sre.RANGE:
                    # Regex '[a-z]' (char range)
                    low, high = charset_value
                    for code_point in range(low, high + 1):
                        builder.add_char(builder.code_to_char(code_point))
                elif charset_code == sre.CATEGORY:
                    # Regex '[\w]' (char category)
                    builder.add_category(charset_value)
                else:
                    # Currently there are no known code points other than
                    # handled here. This code is just future proofing
                    raise NotImplementedError(f"Unknown charset code: {charset_code}")
            return builder.strategy

        elif code == sre.ANY:
            # Regex '.' (any char)
            if is_unicode:
                assert alphabet is not None
                if context.flags & re.DOTALL:
                    return alphabet
                return _intervals_to_strategy(
                    unwrap_strategies(alphabet).intervals
                    & charmap.query(exclude_characters="\n"),
                    description="'.'",
                )
            else:
                if context.flags & re.DOTALL:
                    return BINARY_CHAR
                return BINARY_CHAR.filter(lambda c: c != b"\n")

        elif code == sre.AT:
            # Regexes like '^...', '...$', '\bfoo', '\Bfoo'
            # An empty string (or newline) will match the token itself, but
            # we don't and can't check the position (eg '%' at the end)
            return st.just(empty)

        elif code == sre.SUBPATTERN:
            # Various groups: '(...)', '(:...)' or '(?P<name>...)'
            old_flags = context.flags
            context.flags = (context.flags | value[1]) & ~value[2]
            try:
                strat = _strategy(value[-1], context, is_unicode, alphabet=alphabet)
            finally:
                context.flags = old_flags

            if value[0]:
                strat = update_group(value[0], strat)

            return strat

        elif code == sre.GROUPREF:
            # Regex '\\1' or '(?P=name)' (group reference)
            return reuse_group(value)

        elif code == sre.ASSERT:
            # Regex '(?=...)' or '(?<=...)' (positive lookahead/lookbehind)
            return recurse(value[1])

        elif code == sre.ASSERT_NOT:
            # Regex '(?!...)' or '(?<!...)' (negative lookahead/lookbehind)
            return st.just(empty)

        elif code == sre.BRANCH:
            # Regex 'a|b|c' (branch)
            branches = []
            errors = []
            for branch in value[1]:
                try:
                    branches.append(recurse(branch))
                except IncompatibleWithAlphabet as e:
                    errors.append(str(e))
            if errors and not branches:
                raise IncompatibleWithAlphabet("\n".join(errors))
            return st.one_of(branches)

        elif code in [sre.MIN_REPEAT, sre.MAX_REPEAT, sre.POSSESSIVE_REPEAT]:
            # Regexes 'a?', 'a*', 'a+' and their non-greedy variants
            # (repeaters)
            at_least, at_most, subregex = value
            if at_most == sre.MAXREPEAT:
                at_most = None
            try:
                sub = recurse(subregex)
            except IncompatibleWithAlphabet:
                # A subpattern which can't be generated from the alphabet is
                # fine if we're allowed to repeat it zero times.
                if at_least == 0:
                    return st.just(empty)
                raise
            if at_least == 0 and at_most == 1:
                return st.just(empty) | sub
            return st.lists(sub, min_size=at_least, max_size=at_most).map(empty.join)

        elif code == sre.GROUPREF_EXISTS:
            # Regex '(?(id/name)yes-pattern|no-pattern)'
            # (if group exists choice)
            return group_conditional(
                value[0],
                recurse(value[1]),
                recurse(value[2]) if value[2] else st.just(empty),
            )
        elif code == sre.ATOMIC_GROUP:
            return _strategy(value, context, is_unicode, alphabet=alphabet)

        else:
            # Currently there are no known code points other than handled here.
            # This code is just future proofing
            raise NotImplementedError(
                f"Unknown code point: {code!r}.  Please open an issue."
            )
