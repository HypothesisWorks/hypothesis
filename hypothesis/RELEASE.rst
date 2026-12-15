RELEASE_TYPE: minor

The |Phase.explain| phase now reports the first line which was always and
only run by failing test cases, and the first in your code if that's a
different line, rather than up to five such lines in no particular order.
With |Verbosity.verbose|, it reports them all in the order they ran. It also
makes half as many attempts to vary each argument before reporting that it
could be any other generated value.

Collecting coverage for :ref:`observability <observability>`, and shrinking a
failing test with the |Phase.explain| phase enabled, are faster on Python 3.12
and later, and both now work on PyPy 3.12.

:doc:`HypoFuzz </hypofuzz/index>` now collects branch coverage with much less
overhead on Python 3.14 and later, especially for tests which spend their time
in loops. If it cannot collect coverage at all, it now raises an error rather
than fuzzing without it. When it finds a failing test, it now shrinks each
distinct failure, and the dashboard shows which lines were always and only run
by failing test cases.
