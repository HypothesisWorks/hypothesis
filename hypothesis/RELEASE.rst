RELEASE_TYPE: patch

This patch updates the type overloads for :func:`~hypothesis.strategies.fixed_dictionaries`
to accept ``optional=None`` (and ``Mapping[...] | None``), matching its runtime signature.
