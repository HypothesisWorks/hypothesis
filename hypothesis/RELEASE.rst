RELEASE_TYPE: minor

This release teaches :doc:`HypoFuzz </hypofuzz/index>` some new ways to reach
code which mutation alone is unlikely to find:

- If :pypi:`hypothesis-crosshair` is installed, HypoFuzz runs short sessions
  of that symbolic execution backend against each test, and adds every input
  it finds to the fuzzing queue.
- Your |@example| inputs are now used as seeds for fuzzing, as are inputs
  from the new, experimental ``hypothesis.extra.hypofuzz.seeds.seeds()``
  decorator for larger corpora which you don't want to run as part of every
  test.

HypoFuzz also now chooses which test to fuzz, and how, by estimating how
quickly each option is discovering new behaviors, and how much it would cost to
switch to it.
