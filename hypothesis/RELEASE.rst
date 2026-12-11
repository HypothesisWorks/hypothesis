RELEASE_TYPE: patch

This patch fixes several bugs in :doc:`HypoFuzz </hypofuzz/index>`:

- ``setUpClass`` and ``tearDownClass`` were each called twice for
  :class:`python:unittest.TestCase` tests, and ``tearDown`` ran after
  ``tearDownClass`` rather than before it.
- A fuzz worker crashed if it spent more than an hour shrinking a failure.
- Interrupting ``hypothesis fuzz`` could report a fatal error in whichever
  test was running at the time.
- Failures which no longer reproduce were kept in the database forever,
  instead of for eight days.
- Saving the same failure or covering example twice lost the details which
  the dashboard shows for it.
- Stopping a fuzz worker just as it finished shrinking a failure could lose
  that failure.
- Some workers were left with nothing to do when there were fewer tests than
  workers.
- The dashboard could crash when a browser tab disconnected at the wrong
  moment.
- A fuzz worker reported an error for any test which uses a function-scoped
  pytest fixture, the second time it switched to that test.

The ``fuzz`` extra now also requires the oldest versions of :pypi:`hypercorn`,
:pypi:`starlette` and :pypi:`trio` which the dashboard works with.

Using the ``hypofuzz`` :ref:`backend <alternative-backends>` without its
dependencies installed now suggests installing ``hypothesis[fuzz]``, and an
internal error no longer hides the original error when a backend fails to load.

It also fixes :class:`~hypothesis.database.BackgroundWriteDatabase` on
`Pyodide <https://pyodide.org>`__, where it previously raised an error because
there are no threads to write from. It now writes immediately instead.
