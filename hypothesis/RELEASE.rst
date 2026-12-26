RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` now learns how often to mutate a known input, and how
often to generate a new one from scratch, based on how quickly each has been discovering
new behaviors of that test. This finds behaviors sooner in tests which parse text, where
we used to rely too much on mutation.
