RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` now uses the same :ref:`database <database>` key as
our pytest plugin for tests which are not parametrized, so that a plain pytest run
replays the failures and covering test cases that HypoFuzz saves for them
(:issue:`5114`).

Thanks to Aayaan Khan for this fix!
