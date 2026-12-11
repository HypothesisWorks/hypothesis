RELEASE_TYPE: patch

This patch fixes :class:`~hypothesis.database.BackgroundWriteDatabase` on
`Pyodide <https://pyodide.org>`__, where it previously raised an error because
there are no threads to write from. It now writes immediately instead.

:doc:`HypoFuzz </hypofuzz/index>` and its dashboard can now also
:ref:`run entirely in the browser <hypofuzz-in-the-browser>`.
