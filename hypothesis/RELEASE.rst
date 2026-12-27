RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` is now much better at maximizing the scores
passed to :func:`hypothesis.target`.  It keeps the input with the best score for
each label, and makes small changes to those inputs in order to improve on them.
