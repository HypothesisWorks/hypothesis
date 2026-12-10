RELEASE_TYPE: patch

This patch fixes a bug where each :pypi:`pytest` invocation of a
``@pytest.mark.parametrize``-ed test wrapped the test's settings object in
one more layer, so the settings fallback chain grew with every parameter and
attribute lookups on it eventually raised :exc:`RecursionError`
(:issue:`5020`).

Thanks to Vikash Gopalak for this fix!

This patch refactors :ref:`observability <observability>` internals, in
preparation for stabilizing observability (:issue:`4387`). There is no
user-visible change.
