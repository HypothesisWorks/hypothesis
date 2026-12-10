RELEASE_TYPE: patch

:func:`~hypothesis.strategies.from_regex` no longer generates characters
which fail to match a case-insensitive negated character class, such as
``(?i)[^a-z]`` generating ``İ`` or ``ı`` (which the regex engine treats as
``i``), the Kelvin sign ``K`` (which matches ``k``), or the long s ``ſ``
(which matches ``s``).
