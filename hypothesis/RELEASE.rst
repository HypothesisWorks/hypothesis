RELEASE_TYPE: patch

This patch fixes several cases where :doc:`HypoFuzz </hypofuzz/index>` and our pytest
plugin disagreed about which :ref:`database <database>` entries belong to a test:

- Failures and covering test cases which HypoFuzz saves for a test that is not
  parametrized are now replayed by pytest (:issue:`5114`). HypoFuzz will start afresh
  for these tests, instead of resuming from what it had previously saved.
- Tests which use a parametrized fixture now have a separate database entry for each
  parameter even if |HealthCheck.function_scoped_fixture| is suppressed, as do tests
  which are parametrized by ``pytest_generate_tests``.
- Test methods which are inherited from a parent class now have a separate database
  entry for each child class, so failures saved by earlier versions will not be
  replayed for these tests.
