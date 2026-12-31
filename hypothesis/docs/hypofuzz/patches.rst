Saving examples as patches
==========================

HypoFuzz saves the inputs it finds in the :doc:`Hypothesis database </hypofuzz/database>`, where Hypothesis :ref:`replays them <hypofuzz-replay>` if it uses the same database. The "Patches" page of the dashboard also shows those inputs as patches, which add them to your tests as explicit |@example|\ s. You can then commit them, so that every run of your test suite tries them, on every machine.

There are two types of patch:

* **Failing** patches add an example for each distinct failure. Apply these to reproduce a bug while you fix it, and then keep them as regression tests.
* **Covering** patches add a small set of examples which together reach all of the code that HypoFuzz has reached. Apply these so that your ordinary test runs start from everything HypoFuzz has learned.

Each example is marked with where it came from, using |@example.via|. A new covering patch replaces the ``"covering example"``\ s from any earlier one, so your tests don't accumulate redundant examples. If we can't write some of the new examples as code, we keep the old ones too. HypoFuzz never removes failing examples, or those you wrote yourself.

There are no patches for tests which can't use |@example|, such as :doc:`stateful tests </stateful>` or those using :func:`~hypothesis.strategies.data`. We also skip any input with a ``repr`` that isn't valid Python code.

A workflow for fuzzing
----------------------

Fuzzing finds more bugs the longer it runs, but you want the tests which run on each commit to be fast and predictable. We recommend doing `both kinds of testing <https://blog.nelhage.com/post/two-kinds-of-testing/>`__, and using patches to connect them, in `the same way as you might with AFL <https://blog.nelhage.com/post/property-testing-like-afl/>`__:

1. Run HypoFuzz for a while, such as overnight or :doc:`continuously on a server </hypofuzz/operating>`.
2. Apply the failing patch, fix the bugs, and commit the examples along with each fix.
3. Occasionally apply and commit the covering patch, for example after adding a feature. HypoFuzz needs time to find a good set of examples, so do this at the end of a long run.

Applying patches
----------------

The dashboard shows a command to apply each patch. Run this in the directory where you started ``hypothesis fuzz``:

.. code-block:: shell

    curl -fsS "http://localhost:9999/api/patch/failing/" | git apply

The dashboard serves these patches as plain text:

* ``/api/patch/failing/`` has the failing examples for every test.
* ``/api/patch/covering/`` has the covering examples for every test.
* ``/api/patch/all/`` has both. Use this if you want to apply both, because the separate patches change the same lines and so usually conflict with each other. You can instead apply one, and then request the other.

The patches for every test leave out any files outside that directory.

Add the :func:`URL-encoded <python:urllib.parse.quote>` node ID to the end of any of these for the patch for a single test, such as ``/api/patch/failing/test_a.py%3A%3Atest_b``. Parametrized or inherited tests share an implementation, and so also share a patch. The response is a 404 error if there is nothing to change.
