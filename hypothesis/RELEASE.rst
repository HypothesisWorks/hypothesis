RELEASE_TYPE: minor

This release adds |PrimitiveProvider.observability|, which lets
:ref:`alternative backends <alternative-backends>` declare what
:ref:`observability <observability>` data they need - such as choice sequences
without coverage information - and which callbacks should receive it. This
replaces ``PrimitiveProvider.add_observability_callback`` and
|PrimitiveProvider.on_observation|, which are now deprecated.

Backends now also no longer enable coverage collection as a side effect of
opting into observations.
