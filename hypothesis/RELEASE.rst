RELEASE_TYPE: patch

This patch fixes :func:`~hypothesis.strategies.from_type` for tuples with an unpacked
part, such as ``tuple[int, *tuple[str, ...]]``. We previously generated the unpacked part
as a nested tuple, like ``(0, ("a", "b"))`` instead of ``(0, "a", "b")``, and raised an
error for the equivalent ``typing.Unpack[...]`` syntax.
