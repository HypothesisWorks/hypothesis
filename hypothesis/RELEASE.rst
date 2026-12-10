RELEASE_TYPE: minor

This release adds |lowlevel|, a new namespace for "low level" APIs. |lowlevel| is intended for power uses of Hypothesis, and trades off ergonomics and safety for power and control.

To start, |lowlevel| contains the following new APIs:

- |weighted_booleans|, a low-level strategy that generates ``True`` with probability ``p``.
- |many|, a low-level utility for control over collection sizing.

``hypothesis.lowlevel`` is quite stable in practice, but is subject to a weaker policy than :ref:`our standard deprecation policy <deprecation-policy>`: we may make breaking changes in a major version update with no deprecation period, or in a minor version update after a three-month deprecation period.

This release also fixes a bug where tests could generate different examples on each run
under the :obj:`~hypothesis.settings.derandomize` setting, if they constructed
strategies while running - for example calling :func:`~hypothesis.strategies.sampled_from`
on objects created during the test (:issue:`4958`).
