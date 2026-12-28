Low-level Reference
===================

.. warning::

    This page documents various low level Hypothesis interfaces. Some are fairly stable, while others are still experimental. In either case, they are not subject to our standard :ref:`deprecation policy <deprecation-policy>`, and we might make breaking changes in minor or patch releases.

    This page is intended for power users, and people building tools, libraries, or research on top of Hypothesis. If that includes you, please get in touch! We'd love to hear what you're doing, or explore more stable ways to support your use-case.

Low-level API
-------------

.. note::

    The ``hypothesis.lowlevel`` module contains low level APIs. ``hypothesis.lowlevel`` is intended for power uses of Hypothesis, and trades off ergonomics and safety for power and control.

    ``hypothesis.lowlevel`` is quite stable in practice, but is subject to a weaker policy than :ref:`our standard deprecation policy <deprecation-policy>`: we may make breaking changes in a major version update with no deprecation period, or in a minor version update after a three-month deprecation period.

.. automodule:: hypothesis.lowlevel

.. autofunction:: hypothesis.lowlevel.weighted_booleans
.. autofunction:: hypothesis.lowlevel.feature_flags
.. autoclass:: hypothesis.lowlevel.FeatureFlags
    :members:
.. autoclass:: hypothesis.lowlevel.many
    :members:

.. _alternative-backends-internals:

Alternative backends
--------------------

.. seealso::

    See also the user-facing :ref:`alternative-backends` documentation.

.. autoclass:: hypothesis.internal.conjecture.providers.PrimitiveProvider
    :members:

.. autodata:: hypothesis.internal.conjecture.providers.AVAILABLE_PROVIDERS
    :no-value:

.. autofunction:: hypothesis.internal.conjecture.provider_conformance.run_conformance_test

.. autoclass:: hypothesis.errors.BackendCannotProceed
.. autoclass:: hypothesis.internal.intervalsets.IntervalSet

Observability
-------------

.. autofunction:: hypothesis.observability.deliver_to_file
.. autofunction:: hypothesis.internal.observability.add_observability_callback
.. autofunction:: hypothesis.internal.observability.remove_observability_callback
.. autofunction:: hypothesis.internal.observability.with_observability_callback
.. autofunction:: hypothesis.internal.observability.observability_enabled

.. autodata:: hypothesis.internal.observability.TESTCASE_CALLBACKS
.. autodata:: hypothesis.internal.observability.OBSERVABILITY_COLLECT_COVERAGE
.. autodata:: hypothesis.internal.observability.OBSERVABILITY_CHOICES

Engine constants
----------------

We pick reasonable values for these constants, but if you must, you can monkeypatch them. (Hypothesis is not responsible for any performance degradation that may result).

.. autodata:: hypothesis.internal.conjecture.engine.MAX_SHRINKS
.. autodata:: hypothesis.internal.conjecture.engine.MAX_SHRINKING_SECONDS
.. autodata:: hypothesis.internal.conjecture.engine.BUFFER_SIZE
