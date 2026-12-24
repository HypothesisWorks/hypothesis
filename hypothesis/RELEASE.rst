RELEASE_TYPE: patch

This patch fixes a regression from :ref:`version 6.176.0 <v6.176.0>`, where we
kept listening for the lines run by any code after a test had failed. Before
Python 3.14.9 and 3.15.1, this could make the :ref:`CrossHair backend
<alternative-backends>` and other tools which use :mod:`sys.monitoring` miss some
events (:issue:`5055`).

Thanks to pschanely for reporting and diagnosing this bug, and to xerxes0001 for
their work on the fix!
