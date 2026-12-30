RELEASE_TYPE: patch

This patch fixes nondeterministic example generation with
``derandomize=True`` on Python 3.15 when an unresolved annotation appears
inside a generic type (:issue:`5109`).

Thanks to nikatose for this fix!
