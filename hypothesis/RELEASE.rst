RELEASE_TYPE: patch

This patch fixes :doc:`HypoFuzz </hypofuzz/index>` for tests which use pytest's
``tmp_path`` or ``tmp_path_factory`` fixtures, including via an autouse fixture,
which previously failed before running any test cases.

``hypothesis fuzz`` also no longer claims to have found a failing input for every
test when it stops because some tests were skipped, or had an error in a fixture.

When a worker switches between tests, it now keeps any session-, package-, module-,
or class-scoped fixtures which the next test is also in the scope of, instead of
tearing them down and setting them up again.
