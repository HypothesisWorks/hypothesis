RELEASE_TYPE: patch

This patch preserves a trimmed user traceback on ``BaseExceptionGroup``
failures when running under ``pytest --pdb`` (:issue:`4995`), so post-mortem
debugging starts at a failing line inside the test body instead of at the
``@given`` decorator.
