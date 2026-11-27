RELEASE_TYPE: minor

This release adds a ``dialect=`` argument to |st.from_regex|.  Passing
``dialect="jsonschema"`` interprets the pattern as an ECMA 262 regular expression,
for example with ``$`` matching only at the very end of the string, and
only accepts the `portable subset of regex syntax recommended by JSON Schema
<https://json-schema.org/understanding-json-schema/reference/regular_expressions>`__
(:issue:`4089`).
