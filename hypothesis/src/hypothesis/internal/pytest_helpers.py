# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Helpers for working with pytest items, without importing pytest."""

from typing import TYPE_CHECKING, Any, Optional

from hypothesis.internal.escalation import current_pytest_item
from hypothesis.internal.reflection import function_digest

if TYPE_CHECKING:
    import pytest


def is_parametrized(item: "pytest.Function") -> bool:
    """Whether item is one of several invocations of the same test function, due to
    @pytest.mark.parametrize, a parametrized fixture, or pytest_generate_tests."""
    return hasattr(item, "callspec")


def is_inherited(item: "pytest.Function") -> bool:
    """Whether item is a test method defined on a parent of the class it runs on."""
    # originalname excludes any [param-id] suffix, but may be None on old pytest
    name = item.originalname or item.name
    return item.cls is not None and name not in vars(item.cls)


def inner_test_digest(
    inner_test: Any, *, item: Optional["pytest.Function"] = None
) -> bytes:
    """
    The digest which identifies a test in the database, and seeds it if derandomized.

    Unlike function_digest, this distinguishes the pytest items which share a test
    function because it is parametrized or inherited. By default, we use whichever
    item is currently running.
    """
    item = item or current_pytest_item.value or current_pytest_item.value_in_any_thread
    if (
        item is not None
        # item might instead be a test which calls this one
        and inner_test
        is getattr(getattr(item.obj, "hypothesis", None), "inner_test", None)
        and (is_parametrized(item) or is_inherited(item))
    ):
        return function_digest(inner_test, extra=item.nodeid.encode())
    return function_digest(inner_test)
