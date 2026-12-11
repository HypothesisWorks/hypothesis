RELEASE_TYPE: minor

This release merges :doc:`HypoFuzz </hypofuzz/index>`, our coverage-guided
fuzzer and dashboard for Hypothesis tests, into Hypothesis itself.
To use it, ``pip install "hypothesis[fuzz]"`` and run ``hypothesis fuzz``.

HypoFuzz is now released under the MPL-2.0, like the rest of Hypothesis.
You no longer need the standalone ``hypofuzz`` package, and if it is still
installed Hypothesis will ignore its plugin.
