RELEASE_TYPE: patch

This patch takes the ``LINE`` events which the explain phase installed off the
code objects it gave them to, instead of leaving them armed for the rest of the
process (:issue:`5055`). On Python 3.12 and 3.13, a ``LINE`` callback which
returns ``DISABLE`` made CPython skip other tools' ``INSTRUCTION`` events at the
same instruction, so a debugger or a tool such as CrossHair could stop hearing
about them after any failing test.

Thanks to pschanely for reporting and diagnosing this bug!
