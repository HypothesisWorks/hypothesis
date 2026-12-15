RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` now mutates inputs along the structure of
your strategies, instead of splicing together two earlier inputs at arbitrary
points. It can replace one part of an input with the matching part of another,
remove, repeat, or reorder the elements of a list or the steps of a state
machine, and draw one part of an input afresh while keeping the rest.

The |Phase.explain| phase checks whether each argument could be "any other
generated value" by trying new values for it. It now draws those from the
argument's strategy, as it would when generating, rather than by varying each
underlying choice of the minimal example in place.
