RELEASE_TYPE: patch

This patch fixes union ``dtype`` handling in :func:`~hypothesis.extra.numpy.arrays`
and :func:`~hypothesis.strategies.from_type` for ``NDArray`` annotations so both
:obj:`typing.Union` and ``|`` unions work, including non-numeric scalar types such as
``np.str_``, ``np.bytes_``, and ``np.object_``.
