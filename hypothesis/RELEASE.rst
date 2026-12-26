RELEASE_TYPE: patch

This patch fixes many bugs in our strategies and extras.

Strategies:

- :func:`~hypothesis.strategies.from_type` now supports default factories of
  :pypi:`pydantic` models and :pypi:`msgspec` structs, dataclasses with an ``InitVar``,
  and :pypi:`annotated-types` bounds on ``Decimal`` or optional types.
- :func:`~hypothesis.strategies.from_type` and :func:`~hypothesis.strategies.builds`
  ignored every annotation if one could not be resolved, for example due to an import
  inside ``if TYPE_CHECKING:``.  :func:`~hypothesis.strategies.builds` also did not
  support attrs classes which use ``from __future__ import annotations``.
- Failing test cases now show valid code for default factories of dataclasses.
- Filtering by a decorated function could generate exactly the wrong values.
- Filtering long or fixed-size :func:`~hypothesis.strategies.text` or
  :func:`~hypothesis.strategies.binary` by a regex method often failed a health check.

Extras:

- :func:`~hypothesis.extra.pandas.series` and :func:`~hypothesis.extra.pandas.data_frames`
  could raise an error for ``dtype=str`` with :pypi:`pyarrow`, and converted ``None`` to
  ``"None"``.  :class:`python:datetime.datetime` elements which are out of bounds for the
  dtype are now an error, instead of becoming an unrelated value.
- :func:`~hypothesis.extra.numpy.arrays` of ``datetime64[ns]`` or ``timedelta64[ns]`` now
  accept elements from :func:`~hypothesis.strategies.datetimes` and similar strategies,
  and :func:`~hypothesis.strategies.from_type` respects abstract dtypes and the number of
  dimensions in array annotations.
- :func:`~hypothesis.extra.django.from_form` generated invalid values for optional
  multiple-choice fields, and raised an error for decimal fields without ``max_digits``
  or ``decimal_places``, and for validators with a callable limit.
- :ref:`The Ghostwriter <ghostwriter>` wrote tests of async functions which could not
  fail, and code which did not work for many ``TypedDict``, type variable, enum
  ``Literal``, and union annotations.
