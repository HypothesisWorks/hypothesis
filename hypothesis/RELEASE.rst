RELEASE_TYPE: patch

This patch fixes a regression from :ref:`version 6.176.0 <v6.176.0>` on Python
3.12 and 3.13, where tests using the :ref:`CrossHair backend <alternative-backends>`
could be less effective if an earlier test in the same process had failed.
