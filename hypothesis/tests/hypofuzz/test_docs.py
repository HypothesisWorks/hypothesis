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
from pathlib import Path


def test_cli_output():
    expected = subprocess.check_output(
        ["hypothesis", "fuzz", "--help"], text=True, encoding="utf-8"
    ).strip()
    p = Path(__file__).parents[2] / "docs" / "hypofuzz" / "cli_output_fuzz.txt"
    header = "$ hypothesis fuzz --help\n"
    assert p.read_text(encoding="utf-8").strip() == header + expected
