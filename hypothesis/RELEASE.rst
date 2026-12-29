RELEASE_TYPE: patch

When a :doc:`HypoFuzz </hypofuzz/index>` worker finds a failure, other workers now
leave that test alone while it is shrunk, instead of continuing to fuzz it and
duplicating that work. If the worker which found the failure is stopped before it
finishes shrinking, another now takes over within a few minutes, instead of having
to find it again. We also save partly-shrunk failures up to twice a minute, so that
it can carry on from there.
