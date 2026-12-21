---
title: Ghostwriter demo
date: 2026-12-16 00:00
template: ghostwriter
url: demo/ghostwriter/
save_as: demo/ghostwriter/index.html
---

## Wait, what?

This is an interactive demo of [the Hypothesis ghostwriter](https://hypothesis.readthedocs.io/en/latest/reference/integrations.html#ghostwriter), which writes property-based tests for you. It inspects the functions you name, works out which properties they ought to have and what kind of inputs they take, and writes tests which are ready to run or to extend. Type annotations help, but aren't required.

Thanks to [Pyodide](https://pyodide.org/), all of this happens in your browser tab: writing the tests, running them, and even installing packages from PyPI if you name a module which isn't in the standard library. Nothing you type here leaves your computer, unless you share the link.

Some things to try:

* Run the tests for `example.py`, read the falsifying example, and fix the bug.
* Edit the tests. The ghostwriter leaves `st.nothing()` wherever it couldn't work out what to generate, for you to replace with [a strategy](https://hypothesis.readthedocs.io/en/latest/reference/strategies.html) of your own.
* Paste in a function you wrote, and see what Hypothesis makes of it.

To use the ghostwriter on your own project, `pip install "hypothesis[cli]"` and run `hypothesis write --help`.

## Is this a good idea?

Honestly, no.  We created the Ghostwriter in 2019; these days we'd recommend using a recent language model such as Claude instead.
