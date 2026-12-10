RELEASE_TYPE: patch

This patch fixes a bug where tests could generate different examples on each run
under the :obj:`~hypothesis.settings.derandomize` setting, if they constructed
strategies while running - for example calling :func:`~hypothesis.strategies.sampled_from`
on objects created during the test (:issue:`4958`).

This patch also fixes |settings.deadline| counting time spent in garbage collection on PyPy 8.1 and later.
