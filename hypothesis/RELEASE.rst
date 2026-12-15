RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` now chooses which test to fuzz next by
estimating how quickly each test is discovering new behaviors, and how much it
would cost to switch to it. This spends less time setting up and tearing down
fixtures, and more on the tests where there is most left to find.
