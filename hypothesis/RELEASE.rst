RELEASE_TYPE: patch

This patch fixes :obj:`~hypothesis.settings.derandomize` and the example database
for tests whose signature has a memory address in its repr, which previously used a
different seed and database key in each process. This could happen on Python 3.14+
when an annotation such as ``dict[str, Decimal]`` contains a name which is only
imported under ``if TYPE_CHECKING:``, or on any version with a default value
like ``object()`` (:issue:`5109`).

It also fixes two bugs where pressing ctrl-c, or terminating a
:doc:`HypoFuzz </hypofuzz/index>` worker, could be ignored or hang. The interrupt was
lost if it arrived during garbage collection while we were measuring coverage, and
could leave :class:`~hypothesis.database.BackgroundWriteDatabase` waiting forever for
its writes to finish. A worker which is stopped while switching between tests also
no longer tells other workers that it's about to fuzz the next one.
