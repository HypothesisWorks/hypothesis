#!/bin/bash
set -e -o xtrace

HERE="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$HERE/.."

# Install the versions pinned in our lockfile, so that a new release of some
# dependency can't break our CI until we upgrade the lockfile.
INSTALL="uv pip install -c ../requirements/constraints.txt"

$INSTALL .


PYTEST="python -bb -X dev -m pytest -nauto --durations-min=1.0"

# Run some tests without docstrings or assertions, to catch bugs
# like issue #822 in one of the test decorators.  See also #1541.
PYTHONOPTIMIZE=2 $PYTEST \
    -W'ignore:assertions not in test modules or plugins will be ignored because assert statements are not executed by the underlying Python interpreter:pytest.PytestConfigWarning' \
    -W'ignore:Module already imported so cannot be rewritten:pytest.PytestAssertRewriteWarning' \
    tests/cover/test_testdecorators.py

# Run tests for each extra module while the requirements are installed
$INSTALL ".[pytz, dateutil, zoneinfo]"
$PYTEST tests/datetime/
uv pip uninstall pytz python-dateutil

$INSTALL ".[dpcontracts]"
$PYTEST tests/dpcontracts/
uv pip uninstall dpcontracts

$INSTALL attrs
$PYTEST tests/attrs/
uv pip uninstall attrs

$INSTALL scipy
$PYTEST tests/scipy/
uv pip uninstall scipy

$INSTALL redis fakeredis
$INSTALL typing-extensions
$PYTEST tests/redis/
uv pip uninstall redis fakeredis

$PYTEST tests/typing_extensions/
if [ "$HYPOTHESIS_PROFILE" != "crosshair" ]; then
  uv pip uninstall typing-extensions
fi

$INSTALL annotated-types
$PYTEST tests/test_annotated_types.py
uv pip uninstall annotated-types

$INSTALL ".[lark]"
if [ "$(python -c 'import sys; print(sys.version_info[:2] < (3, 15))')" = "True" ] ; then
  # lark < 1.1.3 imports sre_parse, which was removed in Python 3.15
  uv pip install "$(grep -m 1 -oE 'lark>=([0-9.]+)' ../hypothesis/pyproject.toml | tr '>' =)"
  $PYTEST -Wignore tests/lark/
fi
$INSTALL lark
$PYTEST tests/lark/
uv pip uninstall lark

if [ "$(python -c $'import platform, sys; print(sys.version_info.releaselevel == \'final\' and platform.python_implementation() not in ("PyPy", "GraalVM"))')" = "True" ] ; then
  $INSTALL ".[codemods,cli]"
  $PYTEST tests/codemods/

  $INSTALL numpy

  $INSTALL black
  $PYTEST tests/patching/
  uv pip uninstall libcst

  # One of the ghostwriter tests uses attrs (though hypothesis[ghostwriter] does not require attrs).
  $INSTALL attrs
  $PYTEST tests/ghostwriter/
  uv pip uninstall attrs
  uv pip uninstall black

  if [ "$HYPOTHESIS_PROFILE" != "crosshair" ] ; then
    # Crosshair tracer is not compatible with no-gil
    if [ "$(python -c "import sys; print('free-threading' in sys.version)")" != "True" ] ; then
      # Run twice, interleaved by other tests, to make it more probable to tickle any problems
      # from accidentally caching/retaining crosshair proxy objects
      $INSTALL pytest-repeat
      uv pip install -r ../requirements/crosshair.txt
      # requirements/crosshair.txt pins hypothesis. Re-override it with our local changes
      uv pip install .
      $PYTEST --count=2 --repeat-scope=session tests/numpy tests/crosshair
      # ...but running twice takes time, don't overdo it
      $PYTEST tests/array_api
    else
      $PYTEST tests/array_api tests/numpy
    fi
  fi
fi
