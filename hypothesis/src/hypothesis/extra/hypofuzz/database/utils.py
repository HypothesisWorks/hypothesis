# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from base64 import b64decode, b64encode
from collections.abc import Iterator
from typing import TYPE_CHECKING, Literal, Protocol, TypeVar, overload

from hypothesis.internal.conjecture.choice import ChoiceT

if TYPE_CHECKING:
    from typing import TypeAlias


T = TypeVar("T", covariant=True)

ChoicesT: "TypeAlias" = tuple[ChoiceT, ...]


class HashableIterable(Protocol[T]):
    # These describe the methods of other classes, and are never called.
    def __hash__(self) -> int: ...  # pragma: no cover
    def __iter__(self) -> Iterator[T]: ...  # pragma: no cover


@overload
def convert_db_key(key: str, *, to: Literal["bytes"]) -> bytes: ...


@overload
def convert_db_key(key: bytes, *, to: Literal["str"]) -> str: ...


def convert_db_key(key: str | bytes, *, to: Literal["str", "bytes"]) -> str | bytes:
    if to == "str":
        assert isinstance(key, bytes)
        return b64encode(key).decode("ascii")
    elif to == "bytes":
        assert isinstance(key, str)
        return b64decode(key.encode("ascii"))
    else:
        raise ValueError(f"Invalid conversion {to=}")
