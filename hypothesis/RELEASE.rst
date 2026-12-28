RELEASE_TYPE: patch

This patch improves how the :doc:`HypoFuzz </hypofuzz/index>` dashboard handles
deleted database entries. The dashboard now stops showing covering examples once a
worker has replaced them with simpler ones, instead of showing them until it was
restarted. It also reads from the database less often when a failure is deleted, if
your :ref:`database <database>` reports which value was deleted.
