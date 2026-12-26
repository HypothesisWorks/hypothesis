RELEASE_TYPE: minor

This release improves how the :doc:`HypoFuzz </hypofuzz/index>` dashboard shows
patches, which add the inputs that HypoFuzz found to your tests as an |@example|:

- The dashboard now has a single patch for all failures, and another for all covering
  examples, in addition to those for each test.
- Each patch is also available as plain text, and is shown with a
  ``curl ... | git apply`` command to apply it.
- Covering patches now replace the covering examples from any earlier patch, instead
  of adding to them.
- Tests with a failing patch are listed first and highlighted, and patches use Python
  syntax highlighting.

This also fixes several bugs in these patches, and those from our pytest plugin:

- There were never any patches for test methods of a class, or for tests with most
  fixtures. For ``@pytest.mark.parametrize`` and other fixtures, patches added an
  |@example| with extra arguments, which was an error.
- Patches now import ``example``, if you've only imported ``given``.
- Patches could not be applied to files with Windows line endings.
- Patches could repeat an |@example| which was already there, or add an invalid one for
  a stateful test.

We've also documented :doc:`how and why to use these patches </hypofuzz/patches>`.
