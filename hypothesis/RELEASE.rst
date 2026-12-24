RELEASE_TYPE: minor

Before :ref:`version 6.177.1 <v6.177.1>`, the ``draw`` function passed to
:func:`@composite <hypothesis.strategies.composite>` strategies accidentally
exposed a ``label`` argument, which was passed to an unrelated internal interface.
Removing it broke existing code which passed a label, even though that label was
never reported (:issue:`5060`).  This release restores compatibility by adding
back the ``label`` argument, now with the expected semantics: like
:meth:`data.draw() <hypothesis.strategies.DataObject.draw>`, labelled draws are
reported in the output of a failing test case.

The :func:`~hypothesis.strategies.data` object is now also directly callable, as
``data(strategy, label=...)``.  If you use this, we recommend binding it to an
argument named ``draw``, as in ``@given(draw=st.data())``, to match the API of
:func:`@composite <hypothesis.strategies.composite>`.

Passing the label as a positional argument, to either ``draw`` or
``data.draw()``, is now deprecated - use ``label=`` instead.

Thanks to willfrey and latk for reporting this issue, and to agustin18 for
proposing a fix!
