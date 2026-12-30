RELEASE_TYPE: patch

This patch improves the controls for the coverage graph on the
:doc:`HypoFuzz </hypofuzz/index>` dashboard:

- You can now show only the workers which were active since a certain date, on both
  the overview and the page for each test.
- When showing each worker separately, you can now offset each line by the total time
  or inputs from before that worker started, instead of starting them all from zero.
- We have removed the "Latest" option, which showed a single worker for each test.

This patch also fixes the colors of each worker, which didn't match the legend, and
some layout problems on small screens.
