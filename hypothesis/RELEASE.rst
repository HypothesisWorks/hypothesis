RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` now discovers new behaviors more quickly:

- It spends more of its time on variations of inputs with rarely-seen behaviors.
  Previously, it could be distracted by the many ways to combine common behaviors.
- It no longer runs every input with a new combination of known behaviors twice,
  which took up to half of the time for tests of code with many branches.
  We still check all of them if the test's :ref:`coverage is unstable
  <hypofuzz-stability>`.
