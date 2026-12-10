# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import errno
import sys
from pathlib import Path

import pytest

from hypothesis.database import (
    DirectoryBasedExampleDatabase,
    InMemoryExampleDatabase,
    MultiplexedDatabase,
)

from tests.common.utils import skipif_threading, time_sleep, wait_for

# trivial covering tests as a stopgap while we skip our proper database listener
# tests. Can be removed when we re-enable those.


@skipif_threading
def test_start_stop_multiplexed_listener(tmp_path):
    db = MultiplexedDatabase(
        InMemoryExampleDatabase(), DirectoryBasedExampleDatabase(tmp_path)
    )
    listener = lambda event: None
    db.add_listener(listener)
    db.remove_listener(listener)


@skipif_threading
def test_start_stop_directory_listener(tmp_path):
    db = DirectoryBasedExampleDatabase(tmp_path)
    listener = lambda event: None
    db.add_listener(listener)
    db.remove_listener(listener)


@skipif_threading
@pytest.mark.skipif(sys.platform != "linux", reason="file events vary by platform")
def test_listener_hears_whole_value_across_filesystems(tmp_path, monkeypatch):
    write_bytes = Path.write_bytes

    def slow_write_bytes(path, data):
        path.touch()
        time_sleep(0.2)
        write_bytes(path, data)

    def rename(path, target):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    db = DirectoryBasedExampleDatabase(tmp_path)
    db.save(b"key", b"first")  # so that the key's directory is watched from the start
    monkeypatch.setattr(Path, "write_bytes", slow_write_bytes)
    monkeypatch.setattr(Path, "rename", rename)

    events = []
    db.add_listener(events.append)
    try:
        db.save(b"key", b"second")
        wait_for(lambda: events, timeout=10)
    finally:
        db.clear_listeners()
    assert events[0] == ("save", (b"key", b"second"))
