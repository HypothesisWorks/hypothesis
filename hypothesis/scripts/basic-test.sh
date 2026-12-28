#!/bin/bash
set -e -o xtrace

HERE="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$HERE/.."

python -c '
import os
for k, v in sorted(dict(os.environ).items()):
    print("%s=%s" % (k, v))
'

# Install the versions pinned in our lockfile, so that a new release of some
# dependency can't break our CI until we upgrade the lockfile.
INSTALL="uv pip install -c ../requirements/constraints.txt"

$INSTALL .


PYTEST="python -bb -X dev -m pytest -nauto --durations-min=1.0"

# Run all the no-extra-dependency tests for this version (except slow nocover tests)
$PYTEST tests/cover tests/pytest

# Run tests for each extra module while the requirements are installed
$INSTALL ".[pytz, dateutil, zoneinfo]"
$PYTEST tests/datetime/
uv pip uninstall pytz python-dateutil

$INSTALL ".[dpcontracts]"
$PYTEST tests/dpcontracts/
uv pip uninstall dpcontracts

$INSTALL redis fakeredis
$PYTEST tests/redis/
uv pip uninstall redis fakeredis

$INSTALL typing-extensions
$PYTEST tests/typing_extensions/
uv pip uninstall typing_extensions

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
  uv pip uninstall libcst click

  $INSTALL numpy

  $INSTALL black
  $PYTEST tests/ghostwriter/
  uv pip uninstall black numpy
fi

if [ "$(python -c 'import sys; print(sys.version_info[:2] == (3, 11))')" = "False" ] ; then
  exit 0
fi

$PYTEST tests/nocover/

# Run some tests without docstrings or assertions, to catch bugs
# like issue #822 in one of the test decorators.  See also #1541.
PYTHONOPTIMIZE=2 $PYTEST \
    -W'ignore:assertions not in test modules or plugins will be ignored because assert statements are not executed by the underlying Python interpreter:pytest.PytestConfigWarning' \
    -W'ignore:Module already imported so cannot be rewritten:pytest.PytestAssertRewriteWarning' \
    tests/cover/test_testdecorators.py

case "$(python -c 'import platform; print(platform.python_implementation())')" in
  PyPy|GraalVM)
    ;;
  *)
    $INSTALL ".[django]"
    HYPOTHESIS_DJANGO_USETZ=TRUE python -m tests.django.manage test tests.django
    HYPOTHESIS_DJANGO_USETZ=FALSE python -m tests.django.manage test tests.django
    uv pip uninstall django pytz

    $INSTALL numpy
    $PYTEST tests/array_api
    $PYTEST tests/numpy

    $INSTALL pandas
    $PYTEST tests/pandas
esac
