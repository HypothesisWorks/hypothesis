# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from hypothesis.database import DirectoryBasedExampleDatabase
from hypothesis.extra._patching import _get_patch_for
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase

from tests.hypofuzz.common import (
    BASIC_TEST_CODE,
    dashboard,
    fuzz,
    setup_test_code,
    wait_for,
    wait_for_test_key,
)


def test_patches(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, BASIC_TEST_CODE)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))

    with fuzz(test_dir):
        key = wait_for_test_key(db)

        def has_corpus_with_observation():
            choices = list(db.corpus.fetch(key))
            if not choices:
                return False
            for choices in db.corpus.fetch(key):
                observation = db.corpus_observations.fetch(key, choices)
                if observation is not None:
                    return True
            return False

        wait_for(has_corpus_with_observation, interval=0.1)

    # due to race conditions, we might stop the worker process after it has
    # written a corpus entry but before it has written its observation. Ignore
    # these.
    observations = [
        observation
        for choices in db.corpus.fetch(key)
        if (observation := db.corpus_observations.fetch(key, choices)) is not None
    ]
    assert observations
    for observation in observations:
        assert observation is not None

        namespace = {}
        code = (test_dir / "test_a.py").read_text(encoding="utf-8")
        exec(code, namespace)
        test_function = namespace["test"]
        test_function.__code__ = test_function.__code__.replace(
            co_filename=str(test_dir / "test_a.py")
        )
        patch = _get_patch_for(
            test_function,
            [(observation.representation, "via_string")],
            namespace=namespace,
        )
        assert patch is not None

    # and our dashboard also presents the same patches
    with dashboard(test_path=test_dir) as dash:
        # wait_for to allow the background patch-computing process to write the
        # patch
        wait_for(
            lambda: dash.patches(nodeid="test_a.py::test") is not None, interval=0.1
        )
        patches = dash.patches(nodeid="test_a.py::test")
        assert patches["failing"] is None


# TODO test that with a @st.data test, the patch *is* none
