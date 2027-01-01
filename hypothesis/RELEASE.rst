RELEASE_TYPE: minor

This release adds |feature_flags| to |lowlevel|, so that you can use swarm testing in
your own strategies. Hypothesis already does this to choose which rules to run in
:doc:`stateful tests </stateful>`: by disabling a random subset of features for each
test case, we can find bugs which are hidden when every test case uses a bit of
everything.

Stateful tests are now more likely to enable every rule, and failures which need many
steps can be shrunk faster.
