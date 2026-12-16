RELEASE_TYPE: patch

This patch makes each test case about 5-10% faster, more so for tests with
several |@given| arguments, by checking more cheaply whether strategies used the
global :mod:`random` module.
