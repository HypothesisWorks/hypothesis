RELEASE_TYPE: patch

:func:`~hypothesis.strategies.ip_addresses` now raises
:class:`~hypothesis.errors.InvalidArgument` for an invalid ``network``
string, instead of leaking a :class:`ValueError` from
:func:`python:ipaddress.ip_network`.
