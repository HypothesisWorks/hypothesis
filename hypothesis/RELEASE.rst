RELEASE_TYPE: patch

The ``django`` extra now also installs the ``zoneinfo`` extra, so
``pip install hypothesis[django]`` pulls in :pypi:`tzdata` on platforms
which need it (:issue:`4849`).

Thanks to robin11030o for this contribution!
