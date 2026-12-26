RELEASE_TYPE: patch

This patch fixes a regression from :ref:`version 6.179.0 <v6.179.0>`, where
:ref:`stateful tests <stateful>` ignored any settings profile loaded after the first
use of a ``TestCase`` attribute, and several other bugs in how we run tests and report
failures:

- Rerunning a test method with :pypi:`pytest-rerunfailures` or :pypi:`pytest-repeat`
  failed a health check instead of reporting the real result.
- If shrinking was interrupted or ran out of time, later runs did not resume it.
- Showing deeply nested objects took exponential time, so tests could appear to hang.
- Errors from invalid calls to :func:`~hypothesis.strategies.randoms`, such as
  ``random.choice([])``, were not shrunk or reported with their arguments.
- Failing test cases now show valid code for members of enums like
  :class:`python:enum.StrEnum`, and the repr of
  :class:`~python:unittest.mock.Mock` objects.  Dataclasses with an ``InitVar`` or
  ``ClassVar`` no longer raise an internal error.
- :ref:`Observability <observability>` could fail a passing test which used an object
  with unset fields, or run out of memory for a :class:`~python:unittest.mock.Mock`.
- :doc:`HypoFuzz </hypofuzz/index>` reported false failures for test methods which use
  attributes set by ``setup_method()`` or an autouse fixture.
- ``hypothesis codemod`` preserves Windows line endings, and exits with an error if it
  skipped a file.

Copied or pickled :obj:`~hypothesis.settings` now work, and type-checkers accept
``suppress_health_check=list(HealthCheck)``.
