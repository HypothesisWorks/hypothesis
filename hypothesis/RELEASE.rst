RELEASE_TYPE: minor

:doc:`HypoFuzz </hypofuzz/index>` now uses :pypi:`hypothesis-crosshair` to get
past branches which mutation is unlikely to hit. When symbolic execution looks
like a better use of time than more fuzzing, HypoFuzz replays its corpus for a
test into that backend, lets it explore for a while, and adds the new inputs it
finds to the fuzzing queue. HypoFuzz soon stops trying this for a test on which
it keeps failing, and does so less and less for a test where it finds nothing.

The ``fuzz`` extra now installs :pypi:`hypothesis-crosshair` on CPython.
