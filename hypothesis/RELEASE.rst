RELEASE_TYPE: patch

This patch updates the type annotations for :func:`~hypothesis.extra.numpy.arrays`
and :func:`~hypothesis.extra.numpy.integer_array_indices` to accept NumPy scalar
types (such as ``np.int8`` or ``np.float64``) and preserve the concrete scalar
element type in the returned ``NDArray`` strategy.
