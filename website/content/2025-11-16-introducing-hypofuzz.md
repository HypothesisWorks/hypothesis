---
date: 2025-11-16 00:01
title: Introducing HypoFuzz
authors: liam, zac-hd
---

If you're reading this blog, you probably know and hopefully love Hypothesis - we've been helping users write better test functions for over a decade now, which you can run with `pytest`, or `unittest`, or any other way you can call a Python function.

Getting called just like a traditional unit test is great for interactive development and for CI, but those aren't the only great workflows.  What if you could get much more out of your existing tests, with no new work?

**That's why we've built [HypoFuzz](https://hypothesis.readthedocs.io/en/latest/hypofuzz/index.html), which you can use today to find deep bugs and understand your tests**.

<div class="cta-buttons">
  <a href="https://hypothesis.readthedocs.io/en/latest/hypofuzz/quickstart.html" class="cta-button">Quickstart</a>
  <a href="/demo/hypofuzz/" class="cta-button">Online demo</a>
</div>


# Dream workflows

Nelson Elhage writes about [two kinds of testing](https://blog.nelhage.com/post/two-kinds-of-testing/): *finding bugs* vs. *catching regressions*.  (and also [about PBT and fuzzing](https://blog.nelhage.com/post/property-testing-like-afl/))
To find bugs, you'd want to generate as many random inputs as possible; to catch regressions you'd want a fast and deterministic test suite.

Hypothesis can be configured to serve each of these roles, with the `phases=` setting, and database or `@example()` decorator making it easy to move valuable test cases found during the slow and random search into a fast deterministic configuration.  This is in fact how CPython uses Hypothesis: in most configurations, their tests *only* run the `@example` cases; and then there are separate CI workers which use the same tests to search for new failing inputs.

HypoFuzz lets you push this even further: you can dedicate a server to looking for interesting inputs - whether failing, or just covering some under-tested behavior.  We usually give dev machines read-only access to the fuzzing database, so that any failures can be reproduced simply by running the tests locally, but keep CI machines more isolated to avoid blocking work in flight when latent bugs are eventually discovered.


# Finding deeper bugs

When it comes to finding deep bugs, HypoFuzz has several advantages over Hypothesis - even if you're running them for the same length of time.  These are due to either solving a different problem, or using heuristics and techniques which pay off in longer runs but have too much overhead to use in an interactive or CI-style workflow.

HypoFuzz uses a more expensive, more powerful approach to input generation, organized around coverage-guided fuzzing.  At a high level, we record the code coverage from each input, and can generate new inputs either from scratch, or as variations on a previously generated input.  This is particularly useful because once we discover how to trigger rare behavior, we can search that area until the behavior is no longer rare.  Even our earliest, very basic implementations of this approach found novel bugs in `hypothesis-jsonschema` which Hypothesis had missed for hundreds of hours.

HypoFuzz also dynamically optimizes the allocation of search time *between* test functions, to maximize the overall bug discovery rate.  Tests for very simple code can "saturate" relatively quickly; and as they do we'll spend more and more runtime on the remaining tests where more coverage (and bugs) remain to be found.  This also allows us to flexibly autoscale the whole system, so you can run HypoFuzz on anything from your laptop, to a dedicated server, to a pool of spot instances or fragments of idle CPU.

<img src="{static}/images/hypofuzz_dashboard.png" alt="HypoFuzz dashboard" style="max-width: 100%;" />

Check out [our literature review](https://hypothesis.readthedocs.io/en/latest/hypofuzz/literature.html) to read more about these techniques!


# Understand your tests

Ever written a test and been suspicious when it passes first-try? The dashboard shows input distributions and lets you inspect individual test cases. For particularly interesting tests, you can add custom events for HypoFuzz to graph.

<img src="{static}/images/hypofuzz_observability.webp" alt="HypoFuzz observability" style="max-width: 100%;" />

[The Tyche vscode extension](https://marketplace.visualstudio.com/items?itemName=HarrisonGoldstein.tyche) gives you similar feedback live in your editor, while the HypoFuzz dashboard can collect, store, and analyze a larger volume of data - including from other machines.  We recommend both :-)


# Now open source

*Updated December 2026:* when we first published this post, HypoFuzz was free for non-commercial use and sold under a commercial license to businesses.  HypoFuzz is now part of Hypothesis itself, under the same MPL-2.0 open-source license, and free for everyone: `pip install "hypothesis[fuzz]"` and run `hypothesis fuzz`.


# Call to fuzzing!

* **[Start using HypoFuzz](https://hypothesis.readthedocs.io/en/latest/hypofuzz/quickstart.html)**: it's open source, and included with Hypothesis.
* **We want to hear from you**, so we can help make HypoFuzz work for you: [get in touch](mailto:hello@hypofuzz.com?subject=HypoFuzz) or [book a chat](https://calendar.app.google/XDBzPvxbLaP2tQLE8) to tell us what you want to see in HypoFuzz, or in general fuzzing / PBT workflows!
