RELEASE_TYPE: minor

This release improves the strings and bytestrings that we generate:

- If your code contains a raw string literal which is a valid regex, such as
  ``r"[a-z]+-\d{4}"``, :func:`~hypothesis.strategies.text` and
  :func:`~hypothesis.strategies.binary` now sometimes generate strings in that format.
- We now sometimes edit one character of a previous string, which finds inputs that
  are almost valid.
- :func:`~hypothesis.strategies.from_regex` is more likely to generate ASCII characters
  for ``\d`` and ``\w``, and much faster for patterns with a large range of characters.
