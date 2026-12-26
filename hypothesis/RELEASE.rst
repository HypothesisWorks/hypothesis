RELEASE_TYPE: patch

The :doc:`HypoFuzz </hypofuzz/index>` dashboard now marks tests which sometimes
run different code when an input is repeated as "Unstable" or "Very unstable",
and :doc:`our docs </hypofuzz/features>` explain what this means and how to fix it.

The dashboard also now updates the stability of each test without reloading the
page, and only shows it once HypoFuzz has checked enough inputs.
