RELEASE_TYPE: patch

This patch removes Hypothesis's internal ``gc.callbacks`` timing hook at
interpreter exit. Previously, the callback could keep module globals (such as
pytest's ``AssertionRewritingHook`` loader and the active test session) alive
through shutdown, causing objects held in ``@pytest.mark.parametrize``
arguments—such as nanobind C++ instances—to be reported as leaked
(:issue:`5053`).

Thanks to Dhruv Makhija for this fix!
