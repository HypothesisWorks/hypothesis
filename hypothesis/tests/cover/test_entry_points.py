# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import importlib.metadata

from hypothesis import entry_points


class Entry:
    def __init__(self, module):
        self.module = module

    def load(self):
        loaded.append(self.module)


loaded = []


def test_ignores_plugin_from_standalone_hypofuzz(monkeypatch):
    monkeypatch.delenv("HYPOTHESIS_NO_PLUGINS", raising=False)
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group: [Entry("hypofuzz.entrypoint"), Entry("some.other.plugin")],
    )
    entry_points.run()
    assert loaded == ["some.other.plugin"]
