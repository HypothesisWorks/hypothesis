RELEASE_TYPE: patch

This patch fixes the :doc:`HypoFuzz </hypofuzz/index>` dashboard sometimes showing
the wrong status for a test, such as "shrinking" after it had finished, because
reports from the same moment of a run could be shown out of order.
