RELEASE_TYPE: minor

This release extends our collection of constants from local source files
(introduced in :ref:`version 6.131.1 <v6.131.1>`) to regular expressions.  When your
code contains a raw string literal like ``r"[a-z]+-\d{4}"`` which is a valid regex
pattern, :func:`~hypothesis.strategies.text` and :func:`~hypothesis.strategies.binary`
will now occasionally generate strings which match that pattern.

We've also improved the strings that we generate in general:

- Hypothesis and :doc:`HypoFuzz </hypofuzz/index>` now sometimes edit a single
  character of a string from an earlier test case, which is a good way to find inputs
  that are almost, but not quite, valid.
- :func:`~hypothesis.strategies.from_regex` is now much more likely to generate
  ASCII characters for ``\d`` and ``\w``, as is
  :func:`~hypothesis.strategies.characters` for similar sets of characters.
