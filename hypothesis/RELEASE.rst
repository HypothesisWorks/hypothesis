RELEASE_TYPE: patch

This patch adds new controls to the coverage graph on the
:doc:`HypoFuzz </hypofuzz/index>` dashboard:

- You can now show only the workers which started since a certain date, on both the
  overview and the page for each test.
- When showing each worker separately, you can now offset each line by the total time
  or inputs from before that worker started, instead of starting them all from zero.
