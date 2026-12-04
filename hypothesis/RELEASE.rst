RELEASE_TYPE: patch

This patch improves the type annotations of
:func:`~hypothesis.strategies.ip_addresses`, so that type checkers infer a
strategy for :class:`~python:ipaddress.IPv4Address` from ``v=4`` or an
:class:`~python:ipaddress.IPv4Network`, and for
:class:`~python:ipaddress.IPv6Address` from ``v=6`` or an
:class:`~python:ipaddress.IPv6Network`, rather than for either type of
address.
