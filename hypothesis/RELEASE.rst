RELEASE_TYPE: patch

This patch fixes :func:`~hypothesis.strategies.from_regex` for patterns with a
positive lookahead, which could be reported as unsatisfiable even though
matching strings exist: ``from_regex("a(?=b)b", fullmatch=True)`` now generates
``"ab"`` instead of failing.

Thanks to Tuhin Chakrabarty for this fix!
