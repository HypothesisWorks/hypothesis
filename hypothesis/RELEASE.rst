RELEASE_TYPE: patch

This patch fixes filter rewriting on :func:`~hypothesis.strategies.floats` when
comparing against bounds that cannot be represented exactly as a float (such as
``Decimal``, ``Fraction``, or large integers), or against infinite bounds.
Previously, the rewritten strategy could generate values violating the filter
(including ``nan``), exclude valid boundary floats, or raise an error when a
bound overflowed float conversion.
