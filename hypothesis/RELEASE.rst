RELEASE_TYPE: minor

This release fixes several bugs:

- :func:`~hypothesis.strategies.lists` of tuples with a ``unique_by`` lambda
  such as ``lambda t: t[0] ** 2`` could raise an error.
- |settings.deadline| was not enforced for the rules and invariants of
  :ref:`stateful tests <stateful>`.
- :func:`~hypothesis.strategies.floats` with only one of ``min_value`` or
  ``max_value`` generated infinite or enormous values far too often.
- :func:`~hypothesis.strategies.floats` with ``allow_subnormal=False`` and
  bounds permitting only zero could generate subnormal floats, or hang.
- :func:`~hypothesis.extra.numpy.arrays` did not notice on NumPy 2 that float
  or complex elements could not be exactly represented in the array dtype,
  so that ``unique=True`` arrays could contain duplicates.  This is an
  error again, as on NumPy 1; for example pass ``width=32`` to
  :func:`~hypothesis.strategies.floats` for a ``float32`` array.
- :func:`~hypothesis.strategies.randoms` could return a result from an earlier
  call with different arguments, after re-seeding or restoring the state.

It also fixes some internal bugs which made targeted property-based testing
and shrinking slightly less effective.
