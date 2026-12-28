RELEASE_TYPE: patch

This patch improves the error from :func:`~hypothesis.strategies.from_type` for a
:class:`python:typing.Protocol` which we can't resolve to a strategy, to clearly
suggest using :func:`~hypothesis.strategies.register_type_strategy`.
