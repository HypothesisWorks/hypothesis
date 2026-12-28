# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import copy
import re
import warnings
from collections.abc import Collection
from functools import cache, lru_cache, partial
from typing import Any, cast

from hypothesis.errors import (
    HypothesisWarning,
    InvalidArgument,
    NonRoundTrippableCharactersWarning,
)
from hypothesis.internal import charmap
from hypothesis.internal.charmap import Categories
from hypothesis.internal.conjecture.choice import Impossible, InvertResultT
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.providers import COLLECTION_DEFAULT_MAX_SIZE
from hypothesis.internal.filtering import max_len, min_len
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.internal.reflection import get_pretty_function_description
from hypothesis.strategies._internal.collections import ListStrategy
from hypothesis.strategies._internal.lazy import unwrap_strategies
from hypothesis.strategies._internal.strategies import (
    FilteredStrategy,
    OneOfStrategy,
    SampledFromStrategy,
    SearchStrategy,
    filter_not_satisfied,
)
from hypothesis.vendor.pretty import pretty


# Cache size is limited by sys.maxunicode, but passing None makes it slightly faster.
@cache
# this is part of our forward-facing validation, so we do *not* tell mypyc that c
# should be a str, because we don't want it to validate it before we can.
def _check_is_single_character(c: object) -> str:
    # In order to mitigate the performance cost of this check, we use a shared cache,
    # even at the cost of showing the culprit strategy in the error message.
    if not isinstance(c, str):
        type_ = get_pretty_function_description(type(c))
        raise InvalidArgument(f"Got non-string {c!r} (type {type_})")
    if len(c) != 1:
        raise InvalidArgument(f"Got {c!r} (length {len(c)} != 1)")
    return c


def _check_alphabet_elements(alphabet: Collection[str]) -> None:
    non_string = [c for c in alphabet if not isinstance(c, str)]
    if non_string:
        raise InvalidArgument(
            "The following elements in alphabet are not unicode "
            f"strings:  {non_string!r}"
        )
    not_one_char = [c for c in alphabet if len(c) != 1]
    if not_one_char:
        raise InvalidArgument(
            "The following elements in alphabet are not of length one, "
            f"which leads to violation of size constraints:  {not_one_char!r}"
        )
    if alphabet in ["ascii", "utf-8"]:
        warnings.warn(
            f"alphabet={alphabet!r}: it seems like you are trying to use the "
            f"codec {alphabet!r}, but this generates strings using the literal "
            f"characters {list(alphabet)!r}. To specify the {alphabet} codec, "
            f"use alphabet=st.characters(codec={alphabet!r}). If you intended "
            "to use character literals, you can silence this warning by "
            "reordering the characters.",
            HypothesisWarning,
            # this stacklevel is of course incorrect, but breaking out of the
            # levels of LazyStrategy and validation isn't worthwhile.
            stacklevel=1,
        )


class OneCharStringStrategy(SearchStrategy[str]):
    """A strategy which generates single character strings of text type."""

    def __init__(self, intervals: IntervalSet, force_repr: str | None = None) -> None:
        super().__init__()
        assert isinstance(intervals, IntervalSet)
        self.intervals = intervals
        self._force_repr = force_repr

    @classmethod
    def from_characters_args(
        cls,
        *,
        codec: str | None = None,
        min_codepoint: int | None = None,
        max_codepoint: int | None = None,
        categories: Categories | None = None,
        exclude_characters: Collection[str] = "",
        include_characters: Collection[str] = "",
    ) -> "OneCharStringStrategy":
        assert set(categories or ()).issubset(charmap.categories())
        intervals = charmap.query(
            min_codepoint=min_codepoint,
            max_codepoint=max_codepoint,
            categories=categories,
            exclude_characters=exclude_characters,
        )
        include_intervals = IntervalSet.from_string("".join(include_characters))
        if codec is not None:
            encodable, non_roundtrip = charmap.intervals_from_codec(codec)
            intervals &= encodable
            if undecided := (intervals & non_roundtrip) - include_intervals:
                chars = "".join(map(chr, undecided))
                # also show the \u-escaped form, in case the raw repr doesn't
                # display or copy-paste cleanly in the user's terminal
                aka = "" if ascii(chars) == repr(chars) else f" (aka {chars!a})"
                warnings.warn(
                    f"Characters {chars!r}{aka} can be encoded with "
                    f"codec={codec!r}, but do not decode back to the same "
                    "character, so strings containing them do not round-trip.  "
                    "Pass each of them in either include_characters, to "
                    f"generate them without this warning, or "
                    f"exclude_characters={chars!r}, to generate only "
                    "characters which round-trip.",
                    NonRoundTrippableCharactersWarning,
                    # this stacklevel is of course incorrect, but breaking out
                    # of the levels of LazyStrategy and validation isn't
                    # worthwhile.
                    stacklevel=1,
                )
        # include_characters are generated even if excluded by other arguments,
        # such as the passed categories or codepoint range.  (overlap with
        # exclude_characters raises an error in st.characters())
        intervals |= include_intervals

        _arg_repr = ", ".join(
            f"{k}={v!r}"
            for k, v in [
                ("codec", codec),
                ("min_codepoint", min_codepoint),
                ("max_codepoint", max_codepoint),
                ("categories", categories),
                ("exclude_characters", exclude_characters),
                ("include_characters", include_characters),
            ]
            if v not in (None, "")
            and not (
                k == "categories"
                # v has to be `categories` here. Help mypy along to infer that.
                and set(cast(Categories, v)) == set(charmap.categories()) - {"Cs"}
            )
        )
        if not intervals:
            raise InvalidArgument(
                "No characters are allowed to be generated by this "
                f"combination of arguments: {_arg_repr}"
            )
        return cls(intervals, force_repr=f"characters({_arg_repr})")

    @classmethod
    def from_alphabet(
        cls, alphabet: Collection[str] | SearchStrategy[str]
    ) -> "OneCharStringStrategy | None":
        # Shared logic for the `alphabet=` parameter of st.text and st.from_regex.
        # Returns None if `alphabet` cannot be statically resolved to a set of characters,
        # since each caller may wish to handle this case differently.
        if not isinstance(alphabet, SearchStrategy):
            _check_alphabet_elements(alphabet)
            return cls.from_characters_args(categories=(), include_characters=alphabet)

        char_strategy = unwrap_strategies(alphabet)
        if isinstance(char_strategy, cls):
            return char_strategy
        elif isinstance(char_strategy, SampledFromStrategy):
            if char_strategy._transformations:
                # resolving from .elements would ignore the .map/.filter calls
                return None
            _check_alphabet_elements(char_strategy.elements)
            return cls.from_characters_args(
                categories=(),
                include_characters=char_strategy.elements,
            )
        elif isinstance(char_strategy, OneOfStrategy):
            intervals = IntervalSet()
            for s in char_strategy.element_strategies:
                resolved = cls.from_alphabet(s)
                if resolved is None:
                    return None
                intervals = intervals.union(resolved.intervals)
            return cls(intervals, force_repr=repr(alphabet))
        return None

    def __repr__(self) -> str:
        return self._force_repr or f"OneCharStringStrategy({self.intervals!r})"

    def do_draw(self, data: ConjectureData) -> str:
        return data.draw_string(self.intervals, min_size=1, max_size=1)

    def _invert(self, value: Any) -> InvertResultT:
        if type(value) is not str or len(value) != 1:
            return Impossible(f"{value!r} is not a single character")
        if ord(value) not in self.intervals:
            return Impossible(f"{value!r} is not in {self.intervals!r}")
        return (value,)


_nonempty_names = (
    "capitalize",
    "expandtabs",
    "join",
    "lower",
    "splitlines",
    "swapcase",
    "title",
    "upper",
)
_nonempty_and_content_names = (
    "islower",
    "isupper",
    "isalnum",
    "isalpha",
    "isdigit",
    "isspace",
    "istitle",
    "lstrip",
    "rstrip",
    "strip",
)


class TextStrategy(ListStrategy[str]):
    _rewrite_pattern_filters = True

    def do_draw(self, data):
        # if our element strategy is OneCharStringStrategy, we can skip the
        # ListStrategy draw and jump right to data.draw_string.
        # Doing so for user-provided element strategies is not correct in
        # general, as they may define a different distribution than data.draw_string.
        elems = unwrap_strategies(self.element_strategy)
        if isinstance(elems, OneCharStringStrategy):
            return data.draw_string(
                elems.intervals,
                min_size=self.min_size,
                max_size=(
                    COLLECTION_DEFAULT_MAX_SIZE
                    if self.max_size is None
                    else self.max_size
                ),
            )
        return "".join(super().do_draw(data))

    def _invert(self, value: Any) -> InvertResultT:
        if type(value) is not str:
            return Impossible(f"{value!r} is not a string")
        elems = unwrap_strategies(self.element_strategy)
        if not isinstance(elems, OneCharStringStrategy):
            # a non-standard element strategy is drawn one character at a time
            return ListStrategy._invert(self, list(value))
        effective_max = (
            COLLECTION_DEFAULT_MAX_SIZE if self.max_size is None else self.max_size
        )
        if not (self.min_size <= len(value) <= effective_max):
            return Impossible(
                f"len({value!r})={len(value)} outside "
                f"[{self.min_size}, {effective_max}]"
            )
        if any(ord(c) not in elems.intervals for c in value):
            return Impossible(f"{value!r} contains chars outside {elems!r}")
        return (value,)

    def __repr__(self) -> str:
        args = []
        if repr(self.element_strategy) != "characters()":
            args.append(repr(self.element_strategy))
        if self.min_size:
            args.append(f"min_size={self.min_size}")
        if self.max_size is not None:
            args.append(f"max_size={self.max_size}")
        return f"text({', '.join(args)})"

    # See https://docs.python.org/3/library/stdtypes.html#string-methods
    # These methods always return Truthy values for any nonempty string.
    _nonempty_filters = (
        *ListStrategy._nonempty_filters,
        str,
        str.casefold,
        str.encode,
        *(getattr(str, n) for n in _nonempty_names),
    )
    _nonempty_and_content_filters = (
        str.isdecimal,
        str.isnumeric,
        *(getattr(str, n) for n in _nonempty_and_content_names),
    )

    def filter(self, condition):
        elems = unwrap_strategies(self.element_strategy)
        if (
            condition is str.isidentifier
            and self.max_size != 0
            and isinstance(elems, OneCharStringStrategy)
        ):
            from hypothesis.strategies import builds, nothing

            id_start, id_continue = _identifier_characters()
            if not (elems.intervals & id_start):
                return nothing()
            return builds(
                "{}{}".format,
                OneCharStringStrategy(elems.intervals & id_start),
                TextStrategy(
                    OneCharStringStrategy(elems.intervals & id_continue),
                    min_size=max(0, self.min_size - 1),
                    max_size=None if self.max_size is None else self.max_size - 1,
                ),
                # Filter to ensure that NFKC normalization keeps working in future
            ).filter(str.isidentifier)
        if (new := _string_filter_rewrite(self, str, condition)) is not None:
            return new
        return super().filter(condition)


class SizedPatternStrategy(SearchStrategy):
    """Generates strings which match a pattern, and are of a certain size.

    from_regex() might rarely generate strings of the right size, and strings of
    the right size might rarely match the pattern, so we try each in turn.
    """

    def __init__(self, by_pattern: FilteredStrategy, by_size: FilteredStrategy):
        super().__init__()
        self.by_pattern = by_pattern
        self.by_size = by_size

    def __repr__(self) -> str:
        return repr(self.by_size)

    def do_validate(self) -> None:
        self.by_pattern.validate()
        self.by_size.validate()

    def do_draw(self, data):
        result = self.by_pattern.do_filtered_draw(data)
        if result is filter_not_satisfied:
            return data.draw(self.by_size)
        return result


def _string_filter_rewrite(self, kind, condition):
    if condition in (kind.lower, kind.title, kind.upper):
        k = kind.__name__
        warnings.warn(
            f"You applied {k}.{condition.__name__} as a filter, but this allows "
            f"all nonempty strings!  Did you mean {k}.is{condition.__name__}?",
            HypothesisWarning,
            stacklevel=2,
        )

    if (
        self._rewrite_pattern_filters
        and (
            kind is bytes
            or isinstance(
                unwrap_strategies(self.element_strategy), OneCharStringStrategy
            )
        )
        and isinstance(pattern := getattr(condition, "__self__", None), re.Pattern)
        and isinstance(pattern.pattern, kind)
    ):
        from hypothesis.strategies._internal.regex import regex_strategy

        if condition.__name__ in ("match", "search", "findall", "fullmatch"):
            s = regex_strategy(
                pattern,
                fullmatch=condition.__name__ == "fullmatch",
                match=condition.__name__ == "match",
                alphabet=self.element_strategy if kind is str else None,
            )
            size_filters = []
            if self.min_size > 0:
                size_filters.append(partial(min_len, self.min_size))
            if self.max_size is not None:
                size_filters.append(partial(max_len, self.max_size))
            if size_filters:
                unrewritten = copy.copy(self)
                unrewritten._rewrite_pattern_filters = False
                # We need to unwrap `s`, or validating the FilteredStrategy would
                # move the conditions into it, and then we could never fall back.
                return SizedPatternStrategy(
                    FilteredStrategy(unwrap_strategies(s), tuple(size_filters)),
                    unrewritten.filter(condition),
                )
            return s
        elif condition.__name__ in ("finditer", "scanner"):
            # PyPy implements `finditer` as an alias to their `scanner` method
            warnings.warn(
                f"You applied {pretty(condition)} as a filter, but this allows "
                f"any string at all!  Did you mean .findall ?",
                HypothesisWarning,
                stacklevel=3,
            )
            return self
        elif condition.__name__ == "split":
            # Splitting always returns at least one string, even if it's empty.
            warnings.warn(
                f"You applied {pretty(condition)} as a filter, but this allows "
                f"any string at all!  Did you mean .search ?",
                HypothesisWarning,
                stacklevel=3,
            )
            return self

    # We use ListStrategy filter logic for the conditions that *only* imply
    # the string is nonempty.  Here, we increment the min_size but still apply
    # the filter for conditions that imply nonempty *and specific contents*.
    if condition in self._nonempty_and_content_filters and self.max_size != 0:
        self = copy.copy(self)
        self.min_size = max(1, self.min_size)
        return ListStrategy.filter(self, condition)

    return None


# Excerpted from https://www.unicode.org/Public/15.0.0/ucd/PropList.txt
# Python updates it's Unicode version between minor releases, but fortunately
# these properties do not change between the Unicode versions in question.
_PROPLIST = """
# ================================================

1885..1886    ; Other_ID_Start # Mn   [2] MONGOLIAN LETTER ALI GALI BALUDA..MONGOLIAN LETTER ALI GALI THREE BALUDA
2118          ; Other_ID_Start # Sm       SCRIPT CAPITAL P
212E          ; Other_ID_Start # So       ESTIMATED SYMBOL
309B..309C    ; Other_ID_Start # Sk   [2] KATAKANA-HIRAGANA VOICED SOUND MARK..KATAKANA-HIRAGANA SEMI-VOICED SOUND MARK

# Total code points: 6

# ================================================

00B7          ; Other_ID_Continue # Po       MIDDLE DOT
0387          ; Other_ID_Continue # Po       GREEK ANO TELEIA
1369..1371    ; Other_ID_Continue # No   [9] ETHIOPIC DIGIT ONE..ETHIOPIC DIGIT NINE
19DA          ; Other_ID_Continue # No       NEW TAI LUE THAM DIGIT ONE

# Total code points: 12
"""


@lru_cache
def _identifier_characters() -> tuple[IntervalSet, IntervalSet]:
    """See https://docs.python.org/3/reference/lexical_analysis.html#identifiers"""
    # Start by computing the set of special characters
    chars = {"Other_ID_Start": "", "Other_ID_Continue": ""}
    for line in _PROPLIST.splitlines():
        if m := re.match(r"([0-9A-F.]+) +; (\w+) # ", line):
            codes, prop = m.groups()
            span = range(int(codes[:4], base=16), int(codes[-4:], base=16) + 1)
            chars[prop] += "".join(chr(x) for x in span)

    # Then get the basic set by Unicode category and known extras
    id_start = charmap.query(
        categories=("Lu", "Ll", "Lt", "Lm", "Lo", "Nl"),
        include_characters="_" + chars["Other_ID_Start"],
    )
    id_start -= IntervalSet.from_string(
        # Magic value: the characters which NFKC-normalize to be invalid identifiers.
        # Conveniently they're all in `id_start`, so we only need to do this once.
        "\u037a\u0e33\u0eb3\u2e2f\u309b\u309c\ufc5e\ufc5f\ufc60\ufc61\ufc62\ufc63"
        "\ufdfa\ufdfb\ufe70\ufe72\ufe74\ufe76\ufe78\ufe7a\ufe7c\ufe7e\uff9e\uff9f"
    )
    id_continue = id_start | charmap.query(
        categories=("Mn", "Mc", "Nd", "Pc"),
        include_characters=chars["Other_ID_Continue"],
    )
    return id_start, id_continue


class BytesStrategy(SearchStrategy):
    _rewrite_pattern_filters = True

    def __init__(self, min_size: int, max_size: int | None):
        super().__init__()
        self.min_size = min_size
        self.max_size = (
            max_size if max_size is not None else COLLECTION_DEFAULT_MAX_SIZE
        )

    def do_draw(self, data: ConjectureData) -> bytes:
        return data.draw_bytes(self.min_size, self.max_size)

    def _invert(self, value: Any) -> InvertResultT:
        if type(value) is not bytes:
            return Impossible(f"{value!r} is not bytes")
        if not (self.min_size <= len(value) <= self.max_size):
            return Impossible(
                f"len({value!r})={len(value)} outside "
                f"[{self.min_size}, {self.max_size}]"
            )
        return (value,)

    _nonempty_filters = (
        *ListStrategy._nonempty_filters,
        bytes,
        *(getattr(bytes, n) for n in _nonempty_names),
    )
    _nonempty_and_content_filters = (
        *(getattr(bytes, n) for n in _nonempty_and_content_names),
    )

    def filter(self, condition):
        if (new := _string_filter_rewrite(self, bytes, condition)) is not None:
            return new
        return ListStrategy.filter(self, condition)
