RELEASE_TYPE: minor

If :pypi:`hypothesis-crosshair` is installed, :doc:`HypoFuzz </hypofuzz/index>`
now uses it to get past branches which mutation is unlikely to hit. When
symbolic execution looks like a better use of time than more fuzzing, HypoFuzz
replays its corpus for a test into that backend, lets it explore for a while,
and adds the new inputs it finds to the fuzzing queue.
