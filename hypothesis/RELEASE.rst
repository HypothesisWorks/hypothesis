RELEASE_TYPE: patch

This patch fixes :meth:`~hypothesis.strategies.SearchStrategy.filter` rewriting
for ``re.Pattern.match`` on :func:`~hypothesis.strategies.text` and
:func:`~hypothesis.strategies.binary` when the pattern uses ``re.MULTILINE``,
inline global flags such as ``(?i)``, or ``re.VERBOSE`` with a trailing comment.
