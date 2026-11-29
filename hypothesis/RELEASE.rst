RELEASE_TYPE: patch

:func:`~hypothesis.strategies.from_regex` no longer raises ``AttributeError``
for a bytes pattern containing a negated single character, such as
``rb"[^a]"``, compiled with ``re.IGNORECASE``.

For case-insensitive string patterns, a negated single character such as
``(?i)[^k]`` now also avoids every other character the regex engine treats as
the same letter, such as the Kelvin sign ``K``, instead of generating and
then rejecting it.
