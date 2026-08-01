RELEASE_TYPE: minor

This release stabilizes :ref:`observability <observability>`, which is no
longer experimental.

When observability is enabled, Hypothesis records data about each test case -
including a timing breakdown, coverage information, a representation of the
arguments, and the outcome - and by default writes it to the
``.hypothesis/observed`` directory in an analysis-ready
`jsonlines <https://jsonlines.org/>`_ format.

Observability can now be enabled with the new |settings.observability| setting.
For fine-grained control - including in-memory delivery to your own callbacks,
and opt-in recording of the choice sequence - pass the new |ObservabilityConfig|
class, which is not yet stable and may change in a minor release.
See :ref:`Configuring observability <observability-configuration>` for details.

The experimental ``HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY``,
``HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY_CHOICES``, and
``HYPOTHESIS_EXPERIMENTAL_OBSERVABILITY_NOCOVER`` environment variables are
deprecated in favor of |settings.observability| - to configure observability
from your environment, use a settings profile conditioned on an environment
variable of your choice.
