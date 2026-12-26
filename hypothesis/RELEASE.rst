RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` now discovers new behaviors more quickly, by
spending more of its time on variations of inputs with rarely-seen behaviors.
Previously, it could be distracted by the many ways to combine common behaviors.
