# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Runs the ghostwriter, and the tests it writes, for the demo at /demo/ghostwriter/.

This is loaded under Pyodide by ghostwriter-worker.js, which passes requests
and gets responses as JSON.
"""

import ast
import builtins
import importlib
import importlib.util
import json
import re
import sys
import traceback
import warnings
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import click
import micropip
import pytest

from hypothesis import settings
from hypothesis.errors import HypothesisSideeffectWarning
from hypothesis.extra.cli import main

HOME = Path("/home/pyodide")
# The names of the modules holding the visitor's own code, and the tests for it.
EXAMPLE = "example"
TESTS = "test_ghostwritten"

sys.dont_write_bytecode = True
if str(HOME) not in sys.path:
    sys.path.insert(0, str(HOME))

# Tests are slow to start in the browser, and a demo should show the same
# thing each time it's run.
settings.register_profile("browser", deadline=None, database=None, derandomize=True)

report = print


def set_reporter(callback):
    global report
    report = callback


def save_module(name, source):
    (HOME / f"{name}.py").write_text(source, encoding="utf-8")
    sys.modules.pop(name, None)
    importlib.invalidate_caches()


async def install_missing(names):
    """Try to install, from PyPI, whichever of these modules we don't have."""
    for name in dict.fromkeys(name.partition(".")[0] for name in names):
        if not name.isidentifier() or hasattr(builtins, name):
            continue
        try:
            if importlib.util.find_spec(name) is not None:
                continue
        except (ImportError, ValueError):
            pass
        report(f"Installing {name}")
        try:
            await micropip.install(name)
        except Exception:
            # Whatever needed this module will explain that it's missing.
            pass
        importlib.invalidate_caches()


def imported_names(source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module


def describe_example_error(err):
    """An error from importing the example module, and the line it came from."""
    if isinstance(err, SyntaxError):
        line = err.lineno
    else:
        lines = [
            frame.lineno
            for frame in traceback.extract_tb(err.__traceback__)
            if frame.filename == str(HOME / f"{EXAMPLE}.py")
        ]
        line = lines[-1] if lines else None
    message = "".join(traceback.format_exception_only(err)).strip().splitlines()[-1]
    return {"example_error": message, "line": line}


async def write(request):
    request = json.loads(request)
    save_module(EXAMPLE, request["source"])
    await install_missing([*request["names"], *imported_names(request["source"])])
    if any(name.partition(".")[0] == EXAMPLE for name in request["names"]):
        try:
            importlib.import_module(EXAMPLE)
        except Exception as err:
            return json.dumps(describe_example_error(err))

    out, err = StringIO(), StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            main.main(
                args=["write", *request["args"]],
                prog_name="hypothesis",
                standalone_mode=False,
            )
    except click.ClickException as e:
        return json.dumps({"error": e.format_message()})
    except SystemExit:
        return json.dumps({"error": err.getvalue().strip() or "No tests written."})
    except Exception as e:
        return json.dumps({"error": "".join(traceback.format_exception_only(e))})
    # The page says this itself, next to the tests, and marks each placeholder.
    code = re.sub(
        r"^# TODO: replace st\.nothing\(\) with .*\n\n", "", out.getvalue(), flags=re.M
    )
    return json.dumps({"code": code})


async def run(request):
    request = json.loads(request)
    save_module(EXAMPLE, request["source"])
    save_module(TESTS, request["code"])
    await install_missing(
        [*imported_names(request["code"]), *imported_names(request["source"])]
    )
    with warnings.catch_warnings():
        # We've been using Hypothesis since long before pytest loads its plugin.
        warnings.simplefilter("ignore", HypothesisSideeffectWarning)
        return int(
            pytest.main(
                [
                    "--hypothesis-profile=browser",
                    "--tb=short",
                    "--color=no",
                    "-p",
                    "no:cacheprovider",
                    "-W",
                    "ignore::pytest.PytestAssertRewriteWarning",
                    f"--rootdir={HOME}",
                    str(HOME / f"{TESTS}.py"),
                ]
            )
        )
