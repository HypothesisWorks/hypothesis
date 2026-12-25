RELEASE_TYPE: minor

:doc:`HypoFuzz </hypofuzz/index>` workers now decide for themselves which tests
to fuzz, based on what every worker using the same database has found so far.
Previously, each :command:`hypothesis fuzz` command divided the tests between its
own workers, without considering any others.

Workers also now stop fuzzing a test if they can reproduce a failure which another
worker has already shrunk, instead of looking for it themselves.

This release also fixes several bugs in HypoFuzz:

- Except on Python 3.14 and later, or on macOS or Windows, workers might have skipped
  every test if ``conftest.py`` chose a database such as
  |RedisExampleDatabase|.
- A flaky failure could be marked as fixed while another worker was still shrinking it.
- A failure which we were stopped before we could shrink was never shrunk, if the same
  test also had another failure.
