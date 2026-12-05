RELEASE_TYPE: minor

Running ``pytest --trace`` on a test decorated with
:func:`@given <hypothesis.given>` now drops you into the debugger at the first
line of the test body, instead of at the start of Hypothesis' own wrapper. It
stops on the first example, on each explicit example, and on the replay of each
minimal failing example; other generated examples and shrinking run as normal,
without the debugger.

Time spent in the debugger no longer counts towards the
:obj:`~hypothesis.settings.deadline` for these executions.
