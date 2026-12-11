RELEASE_TYPE: patch

This patch fixes :class:`~hypothesis.database.BackgroundWriteDatabase` on
`Pyodide <https://pyodide.org>`__, where it previously raised an error because
there are no threads to write from. It now writes immediately instead.

It also fixes :doc:`HypoFuzz </hypofuzz/index>` leaving some workers with
nothing to do when there are fewer tests than workers.
