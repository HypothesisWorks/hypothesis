# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

_in_hypofuzz_run: bool = False


def in_hypofuzz_run() -> bool:
    """
    |in_hypofuzz_run| returns ``True`` when HypoFuzz has been invoked via
    ``hypothesis fuzz`` or another entrypoint, and ``False`` otherwise. You can
    use this to check whether HypoFuzz is currently fuzzing (or about to
    start fuzzing), as opposed to just having been imported.
    """

    # this is a function to get ahead of any issues with importing
    # in_hypofuzz_run and then not receiving updates of hypofuzz setting it to a
    # different value, unlike `import hypofuzz; hypofuzz.detection.in_hypofuzz_run`.
    return _in_hypofuzz_run
