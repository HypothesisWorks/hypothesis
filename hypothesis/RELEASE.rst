RELEASE_TYPE: patch

This patch fixes |st.shared| ignoring a ``key`` which is falsy, such as ``0``,
``False`` or ``""``.  Strategies with the same falsy key now share a value,
like strategies with any other key (:issue:`4992`).

Thanks to Justin Guida for this fix!
