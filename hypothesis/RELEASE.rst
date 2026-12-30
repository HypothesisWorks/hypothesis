RELEASE_TYPE: patch

This patch improves the :doc:`HypoFuzz </hypofuzz/index>` dashboard, and fixes many bugs.

For the observations of each test:

- New "Timing" and "Retried draws" sections show which steps are slow, and which
  strategies often have to retry a draw, for example due to ``.filter()``.
- Charts of your own events are now shown before those we add to every test.
- Clicking on the label of a bar now selects it, the "x" button on a filter always
  removes it, and the vertical axis of histograms is no longer cut off.

For the coverage graph:

- You can now select a region to zoom in on both axes, using the new box-select button or
  by holding shift while dragging.  A new button resets the zoom.
- Scrolling to zoom is now centered on the cursor, and zooming out always gets back to
  the whole graph.
- Axis labels are no longer rounded to the nearest thousand, and don't overlap.

And more generally:

- The dashboard now tells you if it loses the connection to the server, and reconnects.
- Tests which fail for some inputs and are skipped for others are shown as failing, and we
  no longer offer patches to reproduce a skip.
- The page for a test now waits for that test if the dashboard is still starting up.
- The workers page works if there are no workers yet, or more than 90 days of history.
- Pages fit better on small screens, and open at the top.

This patch also fixes the timings in :ref:`observability <observability>` reports for stateful
tests, where we counted garbage collection during an invariant twice.

It also fixes ctrl-c being ignored if you pressed it during garbage collection, which could
affect any signal handler that raises an exception.

Finally, |st.from_type| now only generates instances of the Python 3.15 ``sentinel`` builtin
with names that are valid identifiers.
