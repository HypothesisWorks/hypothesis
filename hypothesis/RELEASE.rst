RELEASE_TYPE: patch

This patch fixes a bug where, in a nixpkgs ``python3.withPackages``
environment, Hypothesis treated the standard library as local code. It
collected constants from every imported standard library module, and
included standard library lines in explanations of failing tests
(:issue:`5004`).

Thanks to Matthew DeSouza for this fix!
