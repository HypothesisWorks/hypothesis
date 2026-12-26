RELEASE_TYPE: patch

This patch fixes :func:`~hypothesis.strategies.from_regex` when an alphabet
excludes one branch of a conditional regex (:issue:`5083`).
