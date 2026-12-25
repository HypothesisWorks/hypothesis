RELEASE_TYPE: minor

:doc:`HypoFuzz </hypofuzz/index>` workers now decide for themselves which tests
to fuzz, based on what every worker using the same database has found so far.
Previously, each :command:`hypothesis fuzz` command divided the tests between its
own workers, without considering any others.

Workers also now stop fuzzing a test if they can reproduce a failure which another
worker has already shrunk, instead of looking for it themselves.
