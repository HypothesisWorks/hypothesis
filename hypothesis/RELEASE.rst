RELEASE_TYPE: minor

If :doc:`HypoFuzz </hypofuzz/index>` has saved covering test cases for a test to the
:ref:`database <database>`, running that test with the default backend now replays them,
or a random sample if there are more than |max_examples|, before generating new test cases.
Each of them reached some distinct behavior of your test, so we expect them to be more
likely to find a bug than the randomly generated test cases they replace.
