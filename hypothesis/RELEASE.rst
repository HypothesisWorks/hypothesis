RELEASE_TYPE: minor

This release deprecates ``hypothesis.extra.pytz`` and the ``hypothesis[pytz]`` extra.
Use :func:`hypothesis.strategies.timezones`, which generates timezones from the
standard-library :mod:`python:zoneinfo` module, instead.  Passing :pypi:`pytz` timezones
to :func:`~hypothesis.strategies.datetimes` and :func:`~hypothesis.strategies.times`
is still supported.

Our pytest plugin also no longer uses an attribute which is deprecated by
:pypi:`pytest-html` 4.0.
