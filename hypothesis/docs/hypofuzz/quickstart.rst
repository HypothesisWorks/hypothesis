Quickstart
==========

This quickstart will get you set up using HypoFuzz.

Prerequisite: Have some Hypothesis tests
----------------------------------------

HypoFuzz runs :pypi:`hypothesis` tests, so you'll need some of those first. If you don't have any Hypothesis tests yet, check out the :doc:`Hypothesis quickstart guide </quickstart>`, go write some Hypothesis tests, then come back!

Installation
------------

HypoFuzz is part of Hypothesis. Its additional dependencies are installed by the ``fuzz`` extra:

.. code-block:: shell

    pip install "hypothesis[fuzz]"

Running HypoFuzz
----------------

The main entrypoint to HypoFuzz is ``hypothesis fuzz``, a sub-command of the :ref:`Hypothesis CLI <hypothesis-cli-fuzz>`.

Running ``hypothesis fuzz`` does two things:

* Starts a local dashboard webserver.
* Discovers and executes your Hypothesis tests with all available cores.

These behaviors can be isolated with the ``--dashboard-only`` and ``--no-dashboard`` commands, respectively. The number of cores used can be controlled with ``-n/--num-processes``.

HypoFuzz uses :pypi:`pytest` to collect Hypothesis tests. ``hypothesis fuzz`` should therefore be run in a directory where pytest can discover your tests. To control how HypoFuzz collects tests, see :doc:`/hypofuzz/manual/collection`.

.. seealso::

    See the :ref:`command-line interface <hypothesis-cli-fuzz>` docs for a full command reference, and the :doc:`operating guide </hypofuzz/manual/operating>` for advice on configuring HypoFuzz.
