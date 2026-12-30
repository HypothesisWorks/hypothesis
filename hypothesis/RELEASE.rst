RELEASE_TYPE: patch

This patch fixes :obj:`~hypothesis.settings.derandomize` and the example database
for tests whose signature has a memory address in its repr, which previously used a
different seed and database key in each process. This could happen on Python 3.14+
when an annotation such as ``dict[str, Decimal]`` contains a name which is only
imported under ``if TYPE_CHECKING:``, or on any version with a default value
like ``object()`` (:issue:`5109`).
