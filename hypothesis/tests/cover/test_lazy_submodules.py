# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import subprocess
import sys

import pytest

from tests.common.utils import skipif_emscripten


@skipif_emscripten
@pytest.mark.parametrize("name", ["stateful", "provisional"])
def test_submodules_available_as_attributes_after_plain_import(name):
    code = (
        f"import hypothesis; assert hypothesis.{name}.__name__ == 'hypothesis.{name}'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


@skipif_emscripten
def test_unknown_attribute_still_raises():
    code = (
        "import hypothesis\n"
        "try:\n"
        "    hypothesis.no_such_thing\n"
        "except AttributeError:\n"
        "    pass\n"
        "else:\n"
        "    raise SystemExit('expected AttributeError')\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
