RELEASE_TYPE: patch

This patch makes short runs of :doc:`HypoFuzz </hypofuzz/index>` much more useful,
especially for large test suites:

- HypoFuzz now tries new tests much sooner, instead of spending most of a short
  run on the first few that it chose.
- The dashboard loads faster and stays responsive, because it only computes
  whole patches when you look at them.

It also fixes several bugs in HypoFuzz:

- After running a test which patches the :mod:`python:time` module, for example with
  :pypi:`freezegun`, a worker might never have switched to another test.
- Failures which we were stopped before we could shrink are now kept for eight days
  after they no longer reproduce, like any other failure.
- Failures which had already been shrunk were shrunk again by each new worker.
- A failure is now only marked as fixed by a worker with the same operating system
  and Python version as where it was found, or after eight days.
- The dashboard never showed changes which were saved while it was loading.
- When several workers shared a database, they kept too many observations of each
  test, and the dashboard could show some inputs twice.
- HypoFuzz sometimes ignored an input which reached new code, if Python's garbage
  collector ran at the same time.

Hypothesis' explanations of failures, and the coverage reported by
:ref:`observability <observability>`, also no longer include code which was only run
by the garbage collector.

On PyPy for Python 3.12, time spent in garbage collection no longer counts towards
the :obj:`~hypothesis.settings.deadline`.
