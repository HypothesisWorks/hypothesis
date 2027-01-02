RELEASE_TYPE: patch

:doc:`HypoFuzz </hypofuzz/index>` no longer starts from nothing after you edit a test:

- Workers now try the inputs and failures which they found for earlier versions of the
  test, and keep any which are still useful.
- The dashboard page for each test now also shows the coverage of earlier versions, as
  faded lines on the graph.

This includes earlier versions of each test which are already in your
:ref:`database <database>`.

The dashboard also starts much faster, especially if you have many tests. It shows those
which were fuzzed most recently first, along with any whose page you have open. As part of
this, |DirectoryBasedExampleDatabase| is now faster to read from.
