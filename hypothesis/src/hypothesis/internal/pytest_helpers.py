# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Helpers shared by our pytest plugin and HypoFuzz, which must agree on them."""

from typing import TYPE_CHECKING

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


def set_database_key_digest(item: "pytest.Function") -> None:
    """Give each item which shares a test function with others, because the test is
    parametrized or inherited, a unique database key."""
    inner_test = item.obj.hypothesis.inner_test
    # inner_test is shared between these items, so we have to undo whatever we set
    # for the previous one.
    if not hasattr(inner_test, "_hypothesis_internal_original_digest"):
        inner_test._hypothesis_internal_original_digest = getattr(
            inner_test, "_hypothesis_internal_add_digest", b""
        )
    inner_test._hypothesis_internal_add_digest = (
        item.nodeid.encode()
        if is_parametrized(item) or is_inherited(item)
        else inner_test._hypothesis_internal_original_digest
    )
