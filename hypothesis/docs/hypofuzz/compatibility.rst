Compatibility
=============

HypoFuzz is part of Hypothesis, and is released and versioned with it.
Standalone releases of the ``hypofuzz`` package predate this, and their
plugin is ignored by current versions of Hypothesis.

Pytest and unittest compatibility
---------------------------------

HypoFuzz is compatible with almost all features of Pytest and unittest. The features which are not are listed below. If any of these features are important to you, please `open an issue <https://github.com/HypothesisWorks/hypothesis/issues>`__! They are not yet implemented in HypoFuzz due to low perceived use.

* Pytest's :ref:`xunit-style setup and teardown methods <pytest:xunitsetup>`. Like Pytest, we recommend using fixtures instead.

  * ``setup_module`` and ``teardown_module``
  * ``setup_class`` and ``teardown_class``
  * ``setup_method`` and ``teardown_method``
  * ``setup_function`` and ``teardown_function``

* Any unittest feature which is not supported by Pytest. Currently, this is only ``subTest`` and the ``load_tests`` protocol.


Dependencies
------------

The ``fuzz`` extra installs HypoFuzz's dependencies:

.. literalinclude:: ../../pyproject.toml
   :prepend: fuzz = [
   :start-after: fuzz = [
   :end-before: # Avoid changing this by hand


API deprecation policy
----------------------

The command-line interface will not make incompatible changes without at least
three months notice, during which passing deprecated options will emit runtime
warnings (e.g. via the terminal, displayed on the dashboard, etc.).
