RELEASE_TYPE: patch

This patch fixes :ref:`the Ghostwriter <ghostwriter>` (:issue:`5003`),
which removed module prefixes such as ``builtins.`` from string literals
in generated tests - so e.g. ``Literal["builtins.marker"]`` produced a test
drawing ``"marker"`` instead of the declared value.  The prefixes are now
only stripped from code, not from string literals.
