RELEASE_TYPE: patch

This patch fixes :ref:`the Ghostwriter <ghostwriter>` qualifying a local name
in a default callback as a strategy, which could change the value returned by
the generated callback (:issue:`5002`).

Thanks to Justin Guida for this fix!
