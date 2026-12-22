RELEASE_TYPE: patch

The pytest plugin no longer imports Hypothesis at the end of test sessions
that did not use it. This saves the import time of Hypothesis in every test
session of environments where it is installed but not used.
