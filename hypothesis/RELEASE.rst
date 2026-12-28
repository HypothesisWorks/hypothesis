RELEASE_TYPE: patch

This patch improves the error from :func:`~hypothesis.strategies.from_type` for a
:class:`python:typing.Protocol` which we can't resolve to a strategy, to clearly
suggest using :func:`~hypothesis.strategies.register_type_strategy`.

It also fixes an error when combining an |ObservabilityConfig| which was passed a list
of ``callbacks`` with another config, such as that of an
:ref:`alternative backend <alternative-backends>`.
