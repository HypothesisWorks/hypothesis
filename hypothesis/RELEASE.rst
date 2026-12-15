RELEASE_TYPE: minor

:doc:`HypoFuzz </hypofuzz/index>` now uses your |@example| inputs as seeds for
fuzzing, by working out which choices make your strategies generate them.

For a larger corpus of inputs which you don't want to run as part of every
test, such as inputs collected in production, there is a new and experimental
``hypothesis.extra.hypofuzz.seeds.seeds()`` decorator. Seeds are
best-effort: an input which HypoFuzz can't work out how to generate is skipped,
or replaced by the nearest input it can.
