RELEASE_TYPE: minor

Hypothesis now also activates the :ref:`CI profile <builtin-profiles>` when the
``HYPOTHESIS_CI`` environment variable is set. Unlike ``CI``, other tools do not
read this variable, so build systems such as Nixpkgs can use the ``ci`` profile
for their test runs without changing how other tools behave.

Thanks to Ben McCann for this feature!
