RELEASE_TYPE: patch

This patch fixes the type annotations of
:func:`~hypothesis.strategies.datetimes`, which since :v:`6.158.0` rejected
``allow_imaginary`` for naive datetimes, and naive bounds combined with a
``timezones`` strategy that can generate both ``None`` and
:class:`~python:datetime.tzinfo` objects.
