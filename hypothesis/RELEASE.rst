RELEASE_TYPE: patch

This patch fixes an error from :func:`~hypothesis.strategies.from_type` for
``collections.abc.Generator[int]`` and ``Generator[int, None]``. The omitted send and
return types default to ``None`` since Python 3.13.
