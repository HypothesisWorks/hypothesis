Record and inspect test cases
=============================

Use |observability| to inspect the cases Hypothesis generated, including
passing cases and cases it discarded. This can help you see which shapes of
input your test exercised and how different cases behaved.

Enable recording
----------------

Set ``observability=True`` on a single test:

.. code-block:: python

    from hypothesis import event, given, settings, strategies as st

    @given(st.lists(st.integers()))
    @settings(observability=True)
    def test_reverse_twice(values):
        event("list length", payload=len(values))
        assert list(reversed(list(reversed(values)))) == values

For a pytest run across your suite, register a profile in the root
``conftest.py``:

.. code-block:: python

    from hypothesis import settings

    settings.register_profile("observe", observability=True)

Then run ``pytest --hypothesis-profile=observe``. To select the profile with
another test runner, call ``settings.load_profile("observe")`` after
registering it and before defining the tests.

Inspect the recorded cases
--------------------------

Hypothesis writes dated ``*_testcases.jsonl`` and ``*_info.jsonl`` files in
``.hypothesis/observed/``. The test case files contain one observation per
generated case. To view them in VS Code, install the
`Tyche extension <https://github.com/tyche-pbt/tyche-extension>`__, open the
project folder as your workspace, and run ``Tyche: Refresh Live View``
from the command palette. Tyche looks for the observation files in the
workspace.

To explore the same data in :pypi:`pandas`, open one of the dated test case files:

.. code-block:: python

    from pathlib import Path

    import pandas as pd

    files = sorted(Path(".hypothesis/observed").glob("*_testcases.jsonl"))
    cases = pd.read_json(files[-1], lines=True)
    print(cases["status"].value_counts())
    print(cases[["arguments", "features"]].head())

The ``features`` column includes values recorded with :func:`~hypothesis.event`
and :func:`~hypothesis.target`. Values passed to :func:`~hypothesis.note` appear
in the ``notes`` entry of each test case's metadata. See the
:ref:`observability reference <observability>` for the record format.

Process observations in Python
-------------------------------

To process observations as they arrive, supply a callback with
|ObservabilityConfig|. A callback takes one observation. Use
``observation.type`` to tell test cases apart from information messages.

.. code-block:: python

    from hypothesis import given, settings, strategies as st
    from hypothesis.observability import ObservabilityConfig, deliver_to_file

    def print_status(observation):
        if observation.type == "test_case":
            print(observation.status, observation.arguments)

    @given(st.integers())
    @settings(
        observability=ObservabilityConfig(
            coverage=False, callbacks=(deliver_to_file, print_status)
        )
    )
    def test_abs_is_nonnegative(value):
        assert abs(value) >= 0

Keep ``deliver_to_file`` in the tuple to continue logging to disk. Omit it to
use just your callback. Callbacks run synchronously on the test's thread and
can be invoked by multiple threads if you run tests concurrently.
``coverage=False`` disables coverage collection when you only need other fields.

Use observations in an alternative backend
-------------------------------------------

If you maintain an alternative backend, implement
|PrimitiveProvider.observability| on your provider. Return an
|ObservabilityConfig| with the fields and callbacks the backend needs. For
example, a provider that records the choice nodes might add these methods
to its provider class:

.. code-block:: python

    @property
    def observability(self):
        return ObservabilityConfig(
            coverage=False, choices=True, callbacks=(self.observe_case,)
        )

    def observe_case(self, observation):
        self.record_choices(observation.metadata.choice_nodes)

Here ``record_choices`` is your backend's own recording method.
Hypothesis combines the backend's configuration with any user configuration
and delivers that test case's observation to the backend callback.
