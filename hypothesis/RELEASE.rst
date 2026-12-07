RELEASE_TYPE: patch

This patch improves type annotations for :func:`~hypothesis.strategies.sampled_from`
so that passing an :class:`~python:enum.Enum` subclass infers
``SearchStrategy[MyEnum]`` instead of ``SearchStrategy[Any]``.
