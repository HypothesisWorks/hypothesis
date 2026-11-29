RELEASE_TYPE: patch

This patch fixes a bug in :doc:`the Ghostwriter <ghostwriter>` where a generated
test for an argument annotated with ``Literal["text", "binary"]`` could pass
``"st.text"`` or ``"st.binary"`` to the function.

Thanks to Justin Guida for this fix!
