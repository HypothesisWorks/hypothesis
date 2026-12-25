RELEASE_TYPE: patch

This release fixes strategies which could generate values they should not have,
or could not generate values they should have:

- :func:`~hypothesis.strategies.decimals` with both ``min_value`` and
  ``max_value`` could generate values outside those bounds.
- Filtering :func:`~hypothesis.strategies.floats` by a comparison to a number
  which is not exactly a float, such as ``Fraction(1, 3)`` or ``2**53 + 1``,
  could allow the nearest float on the wrong side of it.  Comparisons to
  infinity could allow ``nan``, or raise an error.  Thanks to Angel Rodriguez
  for this fix!
- Filtering :func:`~hypothesis.strategies.integers` by a comparison to an
  integral float or fraction, such as ``lambda x: x >= 3.0``, raised an error.
- Filtering a mapped :func:`~hypothesis.strategies.lists` by length, such as
  ``lists(...).map(str).filter(lambda s: len(s) == 3)``, could be unsatisfiable
  if the mapped length was not that of the list.  Such filters on
  :func:`~hypothesis.strategies.sets` or :func:`~hypothesis.strategies.dictionaries`
  which also used set or dict methods raised an error.
- ``.filter(bool)`` raised an error for collections which are always empty,
  such as ``binary(max_size=0)``, and for
  :func:`~hypothesis.strategies.lists` with a small ``max_size``.
- ``floats(min_value=math.inf).filter(math.isfinite)`` raised an error.
- ``.filter(pattern.split)`` excluded the empty string.
- :func:`~hypothesis.strategies.from_regex` could generate characters outside
  of the ``alphabet`` for a case-insensitive character class containing ``İ``,
  and raised an error for bytes patterns with an optional character class
  that matches nothing.
- Filtering timezone-aware :func:`~hypothesis.strategies.datetimes` by a
  comparison to an aware datetime could generate values which did not satisfy
  the filter, or never generate values which did, near a change of UTC offset.
  It also raised an error if the ``timezones`` strategy could generate ``None``.
- :func:`~hypothesis.strategies.datetimes` with an aware ``min_value`` or
  ``max_value`` inside a DST fold could never generate some values within
  the bounds.  Aware bounds very close to ``datetime.min`` or ``datetime.max``
  could raise an error with :pypi:`pytz` timezones, or wrongly be unsatisfiable.
- :func:`~hypothesis.strategies.datetimes` never targeted DST transitions
  for :pypi:`python-dateutil` timezones.
- :func:`~hypothesis.extra.pandas.indexes` and unique columns of
  :func:`~hypothesis.extra.pandas.data_frames` could contain several ``NaN``
  or ``NaT`` values when ``unique=True``.
- :func:`~hypothesis.extra.pandas.data_frames` gave ``object`` dtype to columns
  without a ``dtype`` or a ``fill``, instead of inferring it from the elements.
- :func:`~hypothesis.extra.pandas.indexes` raised an error for nullable
  integer dtypes such as ``"Int64"``.
- :func:`~hypothesis.extra.lark.from_lark` raised an error if the ``alphabet``
  excluded an ignored terminal.

It also stops :func:`~hypothesis.target` from spending much of a very large
|max_examples| budget at a local maximum, instead of generating new inputs.
