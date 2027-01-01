RELEASE_TYPE: patch

:func:`~hypothesis.extra.pandas.data_frames` now checks uniqueness after
converting row values to the column dtype, accepts rows with nullable integer
columns, and preserves the supplied index when generating an empty frame from rows.

Thanks to Iliya Romm for this fix!
