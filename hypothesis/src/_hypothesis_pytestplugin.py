# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""
The pytest plugin for Hypothesis.

We move this from the old location at `hypothesis.extra.pytestplugin` so that it
can be loaded by Pytest without importing Hypothesis.  In turn, this means that
Hypothesis will not load our own third-party plugins (with associated side-effects)
unless and until the user explicitly runs `import hypothesis`.

See https://github.com/HypothesisWorks/hypothesis/issues/3140 for details.
"""

import base64
import json
import os
import sys
import warnings
from fnmatch import fnmatch
from inspect import signature

import _hypothesis_globals
import pytest

try:
    from _pytest.junitxml import xml_key
except ImportError:
    xml_key = "_xml"  # type: ignore

LOAD_PROFILE_OPTION = "--hypothesis-profile"
VERBOSITY_OPTION = "--hypothesis-verbosity"
PRINT_STATISTICS_OPTION = "--hypothesis-show-statistics"
SEED_OPTION = "--hypothesis-seed"
EXPLAIN_OPTION = "--hypothesis-explain"

_VERBOSITY_NAMES = ["quiet", "normal", "verbose", "debug"]
_ALL_OPTIONS = [
    LOAD_PROFILE_OPTION,
    VERBOSITY_OPTION,
    PRINT_STATISTICS_OPTION,
    SEED_OPTION,
    EXPLAIN_OPTION,
]
STATS_KEY = "_hypothesis_stats"
FAILING_EXAMPLES_KEY = "_hypothesis_failing_examples"


class StoringReporter:
    def __init__(self, config):
        assert "hypothesis" in sys.modules
        from hypothesis.reporting import default

        self.report = default
        self.config = config
        self.results = []

    def __call__(self, msg):
        if self.config.getoption("capture", "fd") == "no":
            self.report(msg)
        if not isinstance(msg, str):  # pragma: no cover
            # e.g. the dict payloads from our observability machinery
            msg = repr(msg)
        self.results.append(msg)


# Avoiding distutils.version.LooseVersion due to
# https://github.com/HypothesisWorks/hypothesis/issues/2490
if tuple(map(int, pytest.__version__.split(".")[:2])) < (4, 6):  # pragma: no cover
    import warnings

    PYTEST_TOO_OLD_MESSAGE = """
        You are using pytest version %s. Hypothesis tests work with any test
        runner, but our pytest plugin requires pytest 4.6 or newer.
        Note that the pytest developers no longer support your version either!
        Disabling the Hypothesis pytest plugin...
    """
    warnings.warn(PYTEST_TOO_OLD_MESSAGE % (pytest.__version__,), stacklevel=1)

else:
    # Restart side-effect detection as early as possible, to maximize coverage. We
    # need balanced increment/decrement in configure/sessionstart to support nested
    # pytest (e.g. runpytest_inprocess), so this early increment in effect replaces
    # the first one in pytest_configure.
    # (the else-branch can only run in a child process)
    if not os.environ.get("HYPOTHESIS_EXTEND_INITIALIZATION"):  # pragma: no branch
        _hypothesis_globals.in_initialization += 1
        if "hypothesis" in sys.modules:
            # Some other plugin has imported hypothesis, so we'll check if there
            # have been undetected side-effects and warn if so.
            from hypothesis.configuration import notice_initialization_restarted

            notice_initialization_restarted()

    def pytest_addoption(parser):
        group = parser.getgroup("hypothesis", "Hypothesis")
        group.addoption(
            LOAD_PROFILE_OPTION,
            action="store",
            help="Load in a registered hypothesis.settings profile",
        )
        group.addoption(
            VERBOSITY_OPTION,
            action="store",
            choices=_VERBOSITY_NAMES,
            help="Override profile with verbosity setting specified",
        )
        group.addoption(
            PRINT_STATISTICS_OPTION,
            action="store_true",
            help="Configure when statistics are printed",
            default=False,
        )
        group.addoption(
            SEED_OPTION,
            action="store",
            help="Set a seed to use for all Hypothesis tests",
        )
        group.addoption(
            EXPLAIN_OPTION,
            action="store_true",
            help="Enable the `explain` phase for failing Hypothesis tests",
            default=False,
        )

    def _any_hypothesis_option(config):
        return bool(any(config.getoption(opt) for opt in _ALL_OPTIONS))

    def pytest_report_header(config):
        if not (
            config.option.verbose >= 1
            or "hypothesis" in sys.modules
            or _any_hypothesis_option(config)
        ):
            return None

        from hypothesis import Verbosity, settings

        if config.option.verbose < 1 and settings.default.verbosity < Verbosity.verbose:
            return None
        settings_str = settings.default.show_changed()
        if settings_str != "":
            settings_str = f" -> {settings_str}"
        return (
            f"hypothesis profile {settings.get_current_profile_name()!r}{settings_str}"
        )

    def pytest_configure(config):
        config.addinivalue_line("markers", "hypothesis: Tests which use hypothesis.")
        if not _any_hypothesis_option(config):
            return
        from hypothesis import Phase, Verbosity, core, settings

        profile = config.getoption(LOAD_PROFILE_OPTION)
        if profile:
            settings.load_profile(profile)
        verbosity_name = config.getoption(VERBOSITY_OPTION)
        if verbosity_name and verbosity_name != settings.default.verbosity.name:
            verbosity_value = Verbosity[verbosity_name]
            name = (
                f"{settings.get_current_profile_name()}-with-{verbosity_name}-verbosity"
            )
            # register_profile creates a new profile, exactly like the current one,
            # with the extra values given (in this case 'verbosity')
            settings.register_profile(name, verbosity=verbosity_value)
            settings.load_profile(name)
        if (  # pragma: no cover  # the explain option is currently untested
            config.getoption(EXPLAIN_OPTION)
            and Phase.explain not in settings.default.phases
        ):
            name = f"{settings.get_current_profile_name()}-with-explain-phase"
            phases = (*settings.default.phases, Phase.explain)
            settings.register_profile(name, phases=phases)
            settings.load_profile(name)

        seed = config.getoption(SEED_OPTION)
        if seed is not None:
            try:
                seed = int(seed)
            except ValueError:
                pass
            core.global_force_seed = seed

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(item):
        __tracebackhide__ = True
        if not (hasattr(item, "obj") and "hypothesis" in sys.modules):
            yield
            return

        from hypothesis import core, is_hypothesis_test

        # See https://github.com/pytest-dev/pytest/issues/9159
        core.pytest_shows_exceptiongroups = (
            getattr(pytest, "version_tuple", ())[:2] >= (7, 2)
            or item.config.getoption("tbstyle", "auto") == "native"
        )
        core.running_under_pytest = True

        if not is_hypothesis_test(item.obj):
            # If @given was not applied, check whether other hypothesis
            # decorators were applied, and raise an error if they were.
            # We add this frame of indirection to enable __tracebackhide__.
            def raise_hypothesis_usage_error(msg):
                raise InvalidArgument(msg)

            if getattr(item.obj, "is_hypothesis_strategy_function", False):
                from hypothesis.errors import InvalidArgument

                raise_hypothesis_usage_error(
                    f"{item.nodeid} is a function that returns a Hypothesis strategy, "
                    "but pytest has collected it as a test function.  This is useless "
                    "as the function body will never be executed.  To define a test "
                    "function, use @given instead of @composite."
                )
            message = "Using `@%s` on a test without `@given` is completely pointless."
            for name, attribute in [
                ("example", "hypothesis_explicit_examples"),
                ("seed", "_hypothesis_internal_use_seed"),
                ("settings", "_hypothesis_internal_settings_applied"),
                ("reproduce_example", "_hypothesis_internal_use_reproduce_failure"),
            ]:
                if hasattr(item.obj, attribute):
                    from hypothesis.errors import InvalidArgument

                    raise_hypothesis_usage_error(message % (name,))
            yield
            return

        from hypothesis import HealthCheck, settings as Settings
        from hypothesis.internal.escalation import current_pytest_item
        from hypothesis.internal.healthcheck import fail_health_check
        from hypothesis.reporting import with_reporter
        from hypothesis.statistics import collector, describe_statistics

        # Retrieve the settings for this test from the test object, which
        # is normally a Hypothesis wrapped_test wrapper. If this doesn't
        # work, the test object is probably something weird
        # (e.g a stateful test wrapper), so we skip the function-scoped
        # fixture check.
        settings = getattr(
            item.obj, "_hypothesis_internal_use_settings", Settings.default
        )

        # Check for suspicious use of function-scoped fixtures, but only
        # if the corresponding health check is not suppressed.
        fixture_params = False
        if not set(settings.suppress_health_check).issuperset(
            {HealthCheck.function_scoped_fixture, HealthCheck.differing_executors}
        ):
            # Warn about function-scoped fixtures, excluding autouse fixtures because
            # the advice is probably not actionable and the status quo seems OK...
            # See https://github.com/HypothesisWorks/hypothesis/issues/377 for detail.
            argnames = None
            for fx_defs in item._request._fixturemanager.getfixtureinfo(
                node=item, func=item.function, cls=None
            ).name2fixturedefs.values():
                if argnames is None:
                    argnames = frozenset(signature(item.function).parameters)
                for fx in fx_defs:
                    fixture_params |= bool(fx.params)
                    if fx.argname not in argnames:
                        continue
                    active_fx = item._request._get_active_fixturedef(fx.argname)
                    if active_fx.scope == "function":
                        fail_health_check(
                            settings,
                            f"{item.nodeid!r} uses a function-scoped fixture {fx.argname!r}."
                            "\n\n"
                            "Function-scoped fixtures are not reset between inputs "
                            "generated by `@given(...)`, which is often surprising and "
                            "can cause subtle test bugs."
                            "\n\n"
                            "If you were expecting the fixture to run separately "
                            "for each generated input, then unfortunately you "
                            "will need to find a different way to achieve your "
                            "goal (for example, replacing the fixture with a similar "
                            "context manager inside of the test)."
                            "\n\n"
                            "If you are confident that your test will work correctly "
                            "even though the fixture is not reset between generated "
                            "inputs, you can suppress this health check with "
                            "@settings(suppress_health_check=[HealthCheck.function_scoped_fixture]). "
                            "See "
                            "https://hypothesis.readthedocs.io/en/latest/reference/api.html#hypothesis.HealthCheck "
                            "for details.",
                            HealthCheck.function_scoped_fixture,
                        )

        if fixture_params or (item.get_closest_marker("parametrize") is not None):
            # Disable the differing_executors health check due to false alarms:
            # see https://github.com/HypothesisWorks/hypothesis/issues/3733
            fn = getattr(item.obj, "__func__", item.obj)
            fn._hypothesis_internal_use_settings = Settings(
                parent=settings,
                suppress_health_check={HealthCheck.differing_executors}
                | set(settings.suppress_health_check),
            )

            # Give every parametrized test invocation a unique database key
            key = item.nodeid.encode()
            item.obj.hypothesis.inner_test._hypothesis_internal_add_digest = key

        store = StoringReporter(item.config)

        def note_statistics(stats):
            stats["nodeid"] = item.nodeid
            item.hypothesis_statistics = describe_statistics(stats)

        with (
            collector.with_value(note_statistics),
            with_reporter(store),
            current_pytest_item.with_value(item),
        ):
            yield

        if store.results:
            item.hypothesis_report_information = "\n".join(store.results)

    def _is_pytest_trace_wrapper(obj):
        # pytest implements --trace by replacing the test function with a
        # wrapper which calls it under `pdb.runcall()`; see
        # `_pytest.debugging.wrap_pytest_function_for_tracing`.  We identify
        # that wrapper by its code object, so that we never strip off some
        # other decorator which happens to wrap a Hypothesis test.
        code = getattr(obj, "__code__", None)
        trace_wrapper = "wrap_pytest_function_for_tracing.<locals>.wrapper"
        pytest_file = getattr(sys.modules.get("_pytest.debugging"), "__file__", None)
        return (
            getattr(code, "co_qualname", None) == trace_wrapper
            and code.co_filename == pytest_file
        )

    # trylast, so that this runs after pytest's own --trace wrapper has
    # replaced pyfuncitem.obj.
    @pytest.hookimpl(hookwrapper=True, trylast=True)
    def pytest_pyfunc_call(pyfuncitem):
        __tracebackhide__ = True
        if not (
            "hypothesis" in sys.modules
            and pyfuncitem.config.getoption("trace", False)
            and _is_pytest_trace_wrapper(pyfuncitem.obj)
        ):
            yield
            return

        from hypothesis import core, is_hypothesis_test

        inner = pyfuncitem.obj.__wrapped__
        # We create the debugger with pytest's private `_init_pdb`, so that
        # --pdbcls and capture suspension work as normal.  Check that it still
        # exists before we unwrap anything: if a future pytest removes it, we
        # want pytest's own --trace behaviour rather than an error when we try
        # to stop.
        pytest_pdb = getattr(sys.modules["_pytest.debugging"], "pytestPDB", None)
        if not (is_hypothesis_test(inner) and hasattr(pytest_pdb, "_init_pdb")):
            yield
            return

        # Running the whole @given wrapper under pdb.runcall() stops at the
        # start of our wrapper, and leaves the user to step through data
        # generation and shrinking (very slowly, with tracing enabled).
        # Instead, we run the engine as normal and only start the debugger
        # for the first execution of the test and the final executions -
        # explicit examples, and the replay of each minimal failing example.
        def runcall(func, /, *args, **kwargs):
            __tracebackhide__ = True
            # Create the debugger lazily, because this also suspends output
            # capturing - which we only want to do if we actually stop.
            return pytest_pdb._init_pdb("runcall").runcall(func, *args, **kwargs)

        pyfuncitem.obj = inner
        with core.debugger_runcall.with_value(runcall):
            yield

    def _stash_get(config, key, default):
        if hasattr(config, "stash"):
            # pytest 7
            return config.stash.get(key, default)
        # The old-pytest fallbacks below are covered by the check-pytest*
        # jobs, which don't measure coverage.
        elif hasattr(config, "_store"):  # pragma: no cover
            # pytest 5.4
            return config._store.get(key, default)
        else:  # pragma: no cover
            return getattr(config, key, default)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(item, call):
        report = (yield).get_result()
        if hasattr(item, "hypothesis_report_information"):
            report.sections.append(("Hypothesis", item.hypothesis_report_information))
        if report.when != "teardown":
            return

        terminalreporter = item.config.pluginmanager.getplugin("terminalreporter")

        if hasattr(item, "hypothesis_statistics"):
            stats = item.hypothesis_statistics
            stats_base64 = base64.b64encode(stats.encode()).decode()

            name = "hypothesis-statistics-" + item.nodeid

            # Include hypothesis information to the junit XML report.
            #
            # Note that when `pytest-xdist` is enabled, `xml_key` is not present in the
            # stash, so we don't add anything to the junit XML report in that scenario.
            # https://github.com/pytest-dev/pytest/issues/7767#issuecomment-1082436256
            xml = _stash_get(item.config, xml_key, None)
            if xml:
                xml.add_global_property(name, stats_base64)

            # If there's a terminal report, include our summary stats for each test
            if terminalreporter is not None:  # pragma: no branch
                report.__dict__[STATS_KEY] = stats

            # If there's an HTML report, include our summary stats for each test
            pytest_html = item.config.pluginmanager.getplugin("html")
            if pytest_html is not None:  # pragma: no cover
                report.extra = [
                    *getattr(report, "extra", []),
                    pytest_html.extras.text(stats, name="Hypothesis stats"),
                ]

        # This doesn't intrinsically have anything to do with the terminalreporter;
        # we're just cargo-culting a way to get strings back to a single function
        # even if the test were distributed with pytest-xdist.
        failing_examples = getattr(item, FAILING_EXAMPLES_KEY, None)
        if failing_examples and terminalreporter is not None:
            try:
                from hypothesis.extra._patching import FAIL_MSG, get_patch_for
            except ImportError:
                return
            # We'll save this as a triple of [filename, hunk_before, hunk_after].
            triple = get_patch_for(item.obj, [(x, FAIL_MSG) for x in failing_examples])
            if triple is not None:
                report.__dict__[FAILING_EXAMPLES_KEY] = json.dumps(triple)

    def pytest_terminal_summary(terminalreporter):
        failing_examples = []
        print_stats = terminalreporter.config.getoption(PRINT_STATISTICS_OPTION)
        if print_stats:
            terminalreporter.section("Hypothesis Statistics")
        for reports in terminalreporter.stats.values():
            for report in reports:
                stats = report.__dict__.get(STATS_KEY)
                if stats and print_stats:
                    terminalreporter.write_line(stats + "\n\n")
                examples = report.__dict__.get(FAILING_EXAMPLES_KEY)
                if examples:
                    failing_examples.append(json.loads(examples))

        from hypothesis.internal.observability import _WROTE_TO

        if _WROTE_TO:  # pragma: no cover
            # Observability output is only produced by tests which run pytest
            # in a subprocess, where we don't measure coverage.
            terminalreporter.section("Hypothesis")
            for fname in sorted(_WROTE_TO):
                terminalreporter.write_line(f"observations written to {fname}")

        if failing_examples:
            # This must have been imported already to write the failing test cases
            from hypothesis.extra._patching import gc_patches, make_patch, save_patch

            patch = make_patch(failing_examples)
            try:
                gc_patches()
                fname = save_patch(patch)
            except Exception:  # pragma: no cover
                # fail gracefully if we hit any filesystem or permissions problems
                return
            if not _WROTE_TO:  # pragma: no branch
                terminalreporter.section("Hypothesis")
            terminalreporter.write_line(
                f"`git apply {fname}` to add failing test cases to your code."
            )

    def pytest_collection_modifyitems(items):
        if "hypothesis" not in sys.modules:
            return

        from hypothesis import is_hypothesis_test

        has_hypothesis_tests = False
        for item in items:
            if isinstance(item, pytest.Function) and is_hypothesis_test(item.obj):
                item.add_marker("hypothesis")
                has_hypothesis_tests = True

        if has_hypothesis_tests:
            # Collect local constants now, during test collection, so that this
            # time is not attributed to whatever test happens to run first.
            # (see https://github.com/HypothesisWorks/hypothesis/issues/4627)
            # We might miss weird wrapped uses (if there are no other PBTs!),
            # in order to avoid the latency from inefficient 3rd party plugins.
            from hypothesis.internal.conjecture.providers import _get_local_constants

            _get_local_constants()

    def pytest_sessionstart(session):
        # Note: may be called multiple times, so we can go negative
        _hypothesis_globals.in_initialization -= 1

    # Monkeypatch some internals to prevent applying @pytest.fixture() to a
    # function which has already been decorated with @hypothesis.given().
    # (the reverse case is already an explicit error in Hypothesis)
    # We do this here so that it catches people on old Pytest versions too.
    from _pytest import fixtures

    def _ban_given_call(self, function):
        if "hypothesis" in sys.modules:
            from hypothesis import is_hypothesis_test

            if is_hypothesis_test(function):
                raise RuntimeError(
                    f"Can't apply @pytest.fixture() to {function.__name__} because "
                    "it is already decorated with @hypothesis.given()"
                )
        return _orig_call(self, function)

    _orig_call = fixtures.FixtureFunctionMarker.__call__
    fixtures.FixtureFunctionMarker.__call__ = _ban_given_call  # type: ignore

    if int(pytest.__version__.split(".")[0]) >= 7:  # pragma: no branch
        # Hook has had this signature since Pytest 7.0, so skip on older versions

        def pytest_ignore_collect(collection_path, config):
            # Detect, warn about, and mititgate certain misconfigurations;
            # this is mostly educational but can also speed up collection.
            if (
                (name := collection_path.name) == ".hypothesis"
                and collection_path.is_dir()
                and not any(fnmatch(name, p) for p in config.getini("norecursedirs"))
            ):
                warnings.warn(
                    "Skipping collection of '.hypothesis' directory - this usually "
                    "means you've explicitly set the `norecursedirs` pytest config "
                    "option, replacing rather than extending the default ignores.",
                    stacklevel=1,
                )
                return True
            return None  # let other hooks decide


def load():
    """Required for `pluggy` to load a plugin from setuptools entrypoints."""
