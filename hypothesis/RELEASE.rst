RELEASE_TYPE: patch

This patch fixes :func:`~hypothesis.strategies.from_regex` for patterns with a
positive lookahead, which could be reported as unsatisfiable even though
matching strings exist: ``from_regex("a(?=b)b", fullmatch=True)`` now generates
``"ab"`` instead of failing.

Thanks to Tuhin Chakrabarty for this fix!

This patch improves the :doc:`HypoFuzz </hypofuzz/index>` dashboard, and fixes many bugs.

For the coverage graph:

- You can now show only the workers which were active since a certain date, on both
  the overview and the page for each test.
- When showing each worker separately, you can now offset each line by the total time
  or inputs from before that worker started, instead of starting them all from zero.
- We have removed the "Latest" option, which showed a single worker for each test.
- Filtering the list of tests by path or status now also filters the graph, instead of
  hiding every line.
- The colors of each worker now match the legend, and workers with only one report are
  now visible.
- Zooming in now keeps the same data in view when new data arrives or you resize the
  window. If you can see the newest data, the view grows to include what's new.

For the observations of each test:

- Labels are no longer cut off or shown in the same color as each other, and charts resize
  with the window.
- Filtering to e.g. "Passed" now shows every such observation, even if you then remove
  another filter, and you can filter to ``nan``.

And more generally:

- The dashboard no longer crashes if tests with identical source code share a
  :ref:`database <database>` entry, and shows only what each of them found. If you move
  or rename a test, it keeps its history. If we can't load a test, we still show the
  others.
- A client which stops responding, such as a suspended laptop, no longer prevents others
  from getting live updates.
- Tests are no longer shown as running long after they stopped.
- Tooltips now show names which contain ``<`` and ``>``, such as ``<lambda>``.
- The slider on the workers page no longer gets stuck, keeps up with new data, and works
  on touchscreens. Each time period now shows at most that much time.
- We've also fixed several smaller problems with links, rounding, syntax highlighting,
  and layout on small screens.
