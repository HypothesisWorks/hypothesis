HypoFuzz database
=================

The HypoFuzz database stores all the persistent information necessary for fuzzing, including the covering corpus of inputs, any failures found, and progress of behaviors discovered over time.

The HypoFuzz database is a standard :ref:`Hypothesis database <database>`.

Configure which database HypoFuzz uses
--------------------------------------

HypoFuzz determines which database to use as follows:

* Run a pytest test collection step.
* Then, use the :obj:`.database <hypothesis.settings.database>` attribute of the current :obj:`settings profile <hypothesis.settings>`.

To configure which database HypoFuzz uses, register and load a Hypothesis settings profile with the desired database. So for instance, to tell HypoFuzz to use a redis database, place the following in any module loaded during pytest's test collection:

.. code-block:: python

    from hypothesis import settings

    # pip install hypothesis[redis]
    from hypothesis.extra.redis import RedisExampleDatabase

    db = RedisExampleDatabase(redis=...)
    settings.register_profile("custom_db", database=db)
    settings.load_profile("custom_db")

In practice, this code is usually placed in the ``__init__.py`` file of the test module (such as ``tests/__init__.py``). If using pytest, an alternative standard place for this code is in a ``conftest.py`` file (such as ``tests/conftest.py``).

How HypoFuzz uses the database
------------------------------

HypoFuzz is split into two components: the dashboard (``--dashboard-only``), and the fuzz workers (``--no-dashboard``). The dashboard process requires a read view of the database, while the fuzz workers requires a read-write view of the database.

The dashboard and the fuzz workers should use the same database. If they do not, the dashboard will not be able to show progress and/or failures from the fuzz workers. If you are launching fuzz workers independently of the dashboard, ensure that both read and write to the same database (for instance, making sure that no environment variables cause a different database to be selected for the dashboard and the fuzz workers).

When HypoFuzz finds a failure, it writes it to the standard location in the Hypothesis database. This lets Hypothesis replay the failure even when you run your tests without HypoFuzz. It's therefore critical that the fuzzer is using the *same* database as Hypothesis, regardless of how or where you run it.

.. _hypofuzz-replay:

Hypothesis also replays the covering corpus when you run your tests without HypoFuzz. This uses at most 75% of |max_examples|, with a random sample if the corpus is larger than that. To turn it off, along with replaying failures, remove |Phase.reuse| from |settings.phases|.

Each test has its own entries in the database, which depend on its source code, so HypoFuzz starts from an empty corpus if you edit a test. To make up for that, it first tries everything it had found for up to five earlier versions of the test, and keeps whatever is still useful. It only does this once for each version. Hypothesis itself only replays inputs which were found for the current version.

The database is also the only way in which workers communicate. Each worker saves the inputs and failures that it finds, and how quickly it has been finding them, for the others to use. HypoFuzz only shares how quickly we discover behaviors between workers which are testing the same code, going by the current git commit and any uncommitted changes. Outside of a git repository, that is only the workers started by the same command.

A failure might only happen where it was found, so HypoFuzz only concludes that a failure has been fixed if it does not happen on the same operating system and version of Python.

Writing your own database
-------------------------

Because HypoFuzz uses a standard Hypothesis database, you can also write your own - for example, to store the corpus somewhere that all of your workers can reach. See :doc:`/how-to/custom-database`, then configure HypoFuzz to use it with a settings profile as above.
