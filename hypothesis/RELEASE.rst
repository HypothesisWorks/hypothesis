RELEASE_TYPE: patch

This patch fixes a bug where settings applied to a |RuleBasedStateMachine| subclass with the |@settings| decorator were silently discarded once more than 128 state machine classes had been created.
