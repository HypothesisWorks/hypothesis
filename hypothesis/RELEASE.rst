RELEASE_TYPE: patch

This patch improves how the :doc:`HypoFuzz </hypofuzz/index>` dashboard handles
deleted database entries. The dashboard now stops showing covering examples, and
including them in patches, once a worker has replaced them with simpler ones. We
previously kept them until the dashboard was restarted. It also reads from the database less often when a failure is deleted, if
your :ref:`database <database>` reports which value was deleted.

The page for a test also now shows a fatal failure as soon as it happens, without
reloading the page.
