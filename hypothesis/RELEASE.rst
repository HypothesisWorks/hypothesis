RELEASE_TYPE: minor

``import hypothesis`` now makes the :mod:`hypothesis.stateful` and
:mod:`hypothesis.provisional` submodules available as attributes, so
``hypothesis.stateful.RuleBasedStateMachine`` works without a separate
``import hypothesis.stateful``. They are imported lazily on first access,
so a plain ``import hypothesis`` does not get any slower (:issue:`4917`).
