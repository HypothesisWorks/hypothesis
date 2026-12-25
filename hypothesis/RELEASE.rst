RELEASE_TYPE: patch

This patch fixes subnormal and small-magnitude bound handling in
:func:`~hypothesis.strategies.floats` and
:func:`~hypothesis.strategies.complex_numbers`:

- :func:`~hypothesis.strategies.floats` with ``allow_subnormal=False`` now
  tightens subnormal ``min_value`` and ``max_value`` bounds to the nearest
  permitted normal float or signed zero, and raises
  :class:`~hypothesis.errors.InvalidArgument` when no non-subnormal float
  exists in the range (instead of generating subnormal values and failing
  with an internal error).
- :func:`~hypothesis.strategies.complex_numbers` with ``allow_subnormal=False``
  no longer generates subnormal components or fails with an internal error
  when ``min_magnitude`` and ``max_magnitude`` leave a band of imaginary
  parts with no permitted real part, and raises
  :class:`~hypothesis.errors.InvalidArgument` when ``min_magnitude > 0`` and
  ``max_magnitude`` is smaller than the smallest permitted nonzero component.
  Tiny ``Decimal`` or ``Fraction`` ``min_magnitude`` values that underflow to
  ``0.0`` as a float also no longer allow ``0j`` to be generated.

Thanks to Aadit Shah for this fix!
