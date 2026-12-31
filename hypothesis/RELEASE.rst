RELEASE_TYPE: patch

:func:`~hypothesis.strategies.timezones` and
:func:`~hypothesis.strategies.timezone_keys` now generate zones with unusual
rules, such as ``"Europe/Dublin"`` with its negative daylight-saving time, much
more often.  UTC is still the simplest value, and the fixed offsets in ``Etc/``
now come next (:issue:`2414`).

Thanks to Nikolai Khalatiani for this contribution!
