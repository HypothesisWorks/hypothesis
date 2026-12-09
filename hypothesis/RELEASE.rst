RELEASE_TYPE: patch

On Python 3.12 and later, this patch makes each test case run up to 45% faster
while shrinking a failing test, by keeping the ``sys.monitoring`` registration
used by |Phase.explain| for the whole test run, instead of registering it again
for every test case.
