RELEASE_TYPE: minor

This release fixes another batch of bugs, including two regressions
from :ref:`version 6.175.0 <v6.175.0>`.

A failing test could report ``FlakyStrategyDefinition`` instead of the failure,
if a strategy like ``text() | sampled_from(MyStrEnum)`` generated an instance
of a subclass of ``str``, ``bytes``, or ``int``.  Shrinking could also take
a very long time for failures involving
:func:`~hypothesis.strategies.sampled_from` with a large ``range()``.

Regressions:

- :func:`~hypothesis.strategies.binary` and :func:`~hypothesis.strategies.text`
  with a very large ``min_size`` took seconds or minutes to fail a health check.
- :func:`~hypothesis.extra.numpy.arrays` raised an error if the ``elements``
  strategy was explicitly cast to the array dtype with a loss of precision,
  such as ``floats().map(np.float32)``.

And other fixes:

- Suppressing :obj:`HealthCheck.return_value <hypothesis.HealthCheck.return_value>`
  or :obj:`HealthCheck.not_a_test_method <hypothesis.HealthCheck.not_a_test_method>`
  is deprecated and was documented as having no effect, but allowed for example
  a generator test to pass without running its body.  These are now always
  errors.
- |Verbosity| members are hashable again.
- Subclasses of a :class:`~hypothesis.stateful.RuleBasedStateMachine` now
  inherit the |@settings| of their parent, and can be decorated with their own.
- The ``hypothesis codemod`` for :func:`~hypothesis.strategies.characters`
  dropped ``blacklist_categories`` when ``whitelist_categories=None``, and the
  command raised an error for a directory without any Python files.
- :func:`~hypothesis.extra.numpy.arrays` with a negative ``shape``, and
  :func:`~hypothesis.extra.numpy.integer_array_indices` with a ``dtype`` too
  small for the ``shape``, now raise ``InvalidArgument``.
- Patches which add an |@example| to a test method no longer add trailing
  whitespace to blank lines.
- :func:`~hypothesis.extra.django.from_field` now supports
  ``PositiveBigIntegerField``.
