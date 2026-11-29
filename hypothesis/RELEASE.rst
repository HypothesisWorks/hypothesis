RELEASE_TYPE: patch

Quitting the debugger (``q`` in :mod:`pdb`, which raises :class:`bdb.BdbQuit`,
or :func:`pytest.exit`, which pytest's own debugger wrapper uses) inside a
test decorated with :func:`@given <hypothesis.given>` now stops the run
immediately, in the same way as :class:`KeyboardInterrupt`.

Previously these exceptions were treated as ordinary test failures, so
Hypothesis would go on to shrink the "failure", hitting any ``breakpoint()``
in the test again on every shrink attempt and making it very hard to get out
of the debugger.
