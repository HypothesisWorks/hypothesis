RELEASE_TYPE: patch

This patch fixes a bug where settings applied to a |RuleBasedStateMachine| subclass with the |@settings| decorator were silently discarded once more than 128 state machine classes had been created.

This patch fixes a bug in :doc:`the Ghostwriter <ghostwriter>` where a generated
test for an argument annotated with ``Literal["text", "binary"]`` could pass
``"st.text"`` or ``"st.binary"`` to the function (:issue:`4994`).

Thanks to Justin Guida for this fix!
