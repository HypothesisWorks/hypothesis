# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import datetime
import re
import sys
import types
from pathlib import Path

from docutils import nodes
from sphinx.util.docutils import SphinxRole

root = Path(__file__).parent.parent
# insert so the local versions are consulted first, before any installed version
sys.path.insert(0, str(root / "src"))
sys.path.insert(0, str(Path(__file__).parent / "_ext"))

needs_sphinx = re.search(
    r"sphinx==([0-9\.]+)", root.joinpath("../requirements/tools.txt").read_text()
).group(1)
default_role = "py:obj"
nitpicky = True

autodoc_member_order = "bysource"
autodoc_typehints = "none"
maximum_signature_line_length = 60  # either one line, or one param per line

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.extlinks",
    "sphinx.ext.viewcode",
    "sphinx.ext.intersphinx",
    "sphinx.ext.napoleon",
    "sphinx_codeautolink",
    "sphinx_selective_exclude.eager_only",
    "sphinx-jsonschema",
    # for the HypoFuzz literature review
    "sphinxcontrib.bibtex",
    # loading this extension overrides the default -b linkcheck behavior with
    # custom url ignore logic. see hypothesis_linkcheck.py for details.
    "hypothesis_linkcheck",
    "hypothesis_redirects",
]

templates_path = ["_templates"]

bibtex_bibfiles = ["hypofuzz/literature.bib"]

# config for hypothesis_redirects
redirects = {
    "details": "reference/index",
    "data": "reference/strategies",
    "database": "reference/api#database",
    # "stateful": "reference/api#stateful-tests",
    "reproducing": "reference/api",
    "ghostwriter": "reference/integrations#ghostwriter",
    "django": "reference/strategies#django",
    "numpy": "reference/strategies#numpy",
    "observability": "reference/integrations#observability",
    "settings": "reference/api#settings",
    "endorsements": "usage",
    # TODO enable when we actually rename them
    # "extras": "extensions",
    "supported": "compatibility",
    "changes": "changelog",
    "strategies": "extensions",
    "explanation/example-count": "explanation/test-case-count",
    "support": "community",
    "healthchecks": "reference/api#hypothesis.HealthCheck",
    "hypofuzz/manual/cli": "reference/integrations#hypothesis-fuzz",
    "hypofuzz/manual/index": "hypofuzz/index",
    "hypofuzz/manual/operating": "hypofuzz/operating",
    "hypofuzz/manual/collection": "hypofuzz/collection",
    "hypofuzz/manual/database": "hypofuzz/database",
    "hypofuzz/manual/behavior": "hypofuzz/behavior",
    "hypofuzz/reference": "reference/api#hypothesis.extra.hypofuzz.in_hypofuzz_run",
    "hypofuzz/compatibility": "compatibility#hypofuzz",
    # these pages were removed without replacement
    "manifesto": "index",
    "examples": "index",
    #
    # anchor redirects
    # ----------------
    "data#adapting-strategies": "tutorial/adapting-strategies",
    "data#chaining-strategies-together": "reference/strategies#hypothesis.strategies.SearchStrategy.flatmap",
    "data#composite-strategies": "reference/strategies#hypothesis.strategies.composite",
    "data#drawing-interactively-in-tests": "reference/strategies#hypothesis.strategies.data",
    "data#filtering": "reference/strategies#hypothesis.strategies.SearchStrategy.filter",
    "data#flatmap": "reference/strategies#hypothesis.strategies.SearchStrategy.flatmap",
    "data#interactive-draw": "reference/strategies#hypothesis.strategies.data",
    "data#mapping": "reference/strategies#hypothesis.strategies.SearchStrategy.map",
    "data#recursive-data": "reference/strategies#recursive",
    "database#defining-your-own-exampledatabase": "how-to/custom-database",
    "details#custom-function-execution": "reference/api#custom-function-execution",
    "details#fuzz-one-input": "reference/api#fuzz-one-input",
    "details#hypothesis.assume": "reference/api#hypothesis.assume",
    "details#hypothesis.event": "reference/api#hypothesis.event",
    "details#hypothesis.given": "reference/api#hypothesis.given",
    "details#hypothesis.infer": "reference/api#hypothesis.infer",
    "details#hypothesis.note": "reference/api#hypothesis.note",
    "details#hypothesis.register_random": "reference/strategies#hypothesis.register_random",
    "details#hypothesis.strategies.SearchStrategy": "reference/strategies#hypothesis.strategies.SearchStrategy",
    "details#hypothesis.target": "reference/api#hypothesis.target",
    "details#inferred-strategies": "reference/api#inferred-strategies",
    "details#interaction-with-settings": "reference/api#interaction-with-settings",
    "details#limitations": "reference/api#limitations",
    "details#making-assumptions": "reference/api#hypothesis.assume",
    "details#making-random-code-deterministic": "reference/strategies#random",
    "details#our-type-hints": "compatibility#type-hints",
    "details#providing-explicit-examples": "reference/api#explicit-inputs",
    "details#pytest-plugin": "reference/integrations#pytest-plugin",
    "details#statistics": "reference/integrations#statistics",
    "details#targeted-example-generation": "reference/api#targeted-property-based-testing",
    "details#targeted-search": "reference/api#targeted-property-based-testing",
    "details#test-statistics": "reference/integrations#statistics",
    "details#the-gory-details-of-given-parameters": "reference/api#arguments-to-given",
    "details#the-hypothesis-pytest-plugin": "reference/integrations#the-hypothesis-pytest-plugin",
    "details#thread-safety-policy": "compatibility#thread-safety-policy",
    "details#type-annotations-in-hypothesis": "how-to/type-strategies",
    "details#type-inference": "reference/api#inferred-strategies",
    "details#use-with-external-fuzzers": "reference/api#external-fuzzers",
    "details#use-with-pytest": "reference/integrations#pytest-plugin",
    "details#writing-downstream-type-hints": "how-to/type-strategies",
    "explanation/example-count#examples-which-are-too-large": "explanation/test-case-count#test-cases-which-are-too-large",
    "explanation/example-count#failing-examples": "explanation/test-case-count#failing-test-cases",
    "extras#codemods": "reference/integrations#codemods",
    "extras#hypothesis-cli": "reference/integrations#hypothesis-cli",
    "extras#hypothesis-codemods": "reference/integrations#hypothesis-codemods",
    "extras#hypothesis-dateutil": "reference/strategies#hypothesis-dateutil",
    "extras#hypothesis-dpcontracts": "reference/integrations#hypothesis-dpcontracts",
    "extras#hypothesis-lark": "reference/strategies#hypothesis-lark",
    "extras#hypothesis-numpy": "reference/strategies#hypothesis-numpy",
    "extras#hypothesis-pytz": "reference/strategies#hypothesis-pytz",
    "extras#hypothesis.extra.codemods.refactor": "reference/integrations#hypothesis.extra.codemods.refactor",
    "extras#hypothesis.extra.dateutil.timezones": "reference/strategies#hypothesis.extra.dateutil.timezones",
    "extras#hypothesis.extra.dpcontracts.fulfill": "reference/integrations#hypothesis.extra.dpcontracts.fulfill",
    "extras#hypothesis.extra.lark.from_lark": "reference/strategies#hypothesis.extra.lark.from_lark",
    "extras#hypothesis.extra.pytz.timezones": "reference/strategies#hypothesis.extra.pytz.timezones",
    "extras#module-hypothesis.extra.cli": "reference/integrations#module-hypothesis.extra.cli",
    "extras#module-hypothesis.extra.codemods": "reference/integrations#module-hypothesis.extra.codemods",
    "extras#module-hypothesis.extra.dateutil": "reference/strategies#module-hypothesis.extra.dateutil",
    "extras#module-hypothesis.extra.dpcontracts": "reference/integrations#module-hypothesis.extra.dpcontracts",
    "extras#module-hypothesis.extra.lark": "reference/strategies#module-hypothesis.extra.lark",
    "extras#module-hypothesis.extra.pytz": "reference/strategies#module-hypothesis.extra.pytz",
    "reproducing#providing-explicit-examples": "reference/api#explicit-inputs",
    "reproducing#reproduce-failure": "reference/api#hypothesis.reproduce_failure",
    "reproducing#reproducing-a-test-run-with-seed": "reference/api#hypothesis.seed",
    "reproducing#reproducing-an-example-with-reproduce-failure": "reference/api#hypothesis.reproduce_failure",
    "reproducing#reproducing-an-example-with-with-reproduce-failure": "reference/api#hypothesis.reproduce_failure",
    "reproducing#reproducing-failures": "tutorial/replaying-failures",
    "reproducing#reproducing-with-seed": "reference/api#hypothesis.seed",
    "settings#available-settings": "reference/api#hypothesis.settings",
    "settings#controlling-what-runs": "reference/api#hypothesis.Phase",
    "settings#health-checks": "reference/api#hypothesis.HealthCheck",
    "settings#healthchecks": "reference/api#hypothesis.HealthCheck",
    "settings#hypothesis.settings.seed": "reference/api#hypothesis.seed",
    "settings#phases": "reference/api#hypothesis.Phase",
    "settings#seeing-intermediate-result": "reference/api#hypothesis.Verbosity",
    "settings#verbose-output": "reference/api#hypothesis.Verbosity",
    "stateful#hypothesis.stateful.Bundle": "reference/api#hypothesis.stateful.Bundle",
    "stateful#hypothesis.stateful.RuleBasedStateMachine": "reference/api#hypothesis.stateful.RuleBasedStateMachine",
    "stateful#hypothesis.stateful.consumes": "reference/api#hypothesis.stateful.consumes",
    "stateful#hypothesis.stateful.initialize": "reference/api#hypothesis.stateful.initialize",
    "stateful#hypothesis.stateful.invariant": "reference/api#hypothesis.stateful.invariant",
    "stateful#hypothesis.stateful.multiple": "reference/api#hypothesis.stateful.multiple",
    "stateful#hypothesis.stateful.precondition": "reference/api#hypothesis.stateful.precondition",
    "stateful#hypothesis.stateful.rule": "reference/api#hypothesis.stateful.rule",
    "strategies#composite-strategies": "reference/strategies#hypothesis.strategies.composite",
    "strategies#hypothesis-integration-via-setuptools-entry-points": "extensions#hypothesis-integration-via-entry-points",
    "strategies#hypothesis.currently_in_test_context": "reference/api#hypothesis.currently_in_test_context",
    "strategies#hypothesis.strategies.from_regex": "reference/strategies#hypothesis.strategies.from_regex",
    "strategies#hypothesis.strategies.register_type_strategy": "reference/strategies#hypothesis.strategies.register_type_strategy",
    "strategies#registering-strategies-via-setuptools-entry-points": "extensions#hypothesis-integration-via-entry-points",
    "supported#hypothesis.errors.HypothesisDeprecationWarning": "reference/api#hypothesis.errors.HypothesisDeprecationWarning",
    "usage#open-source-projects-using-hypothesis": "usage#projects-using-hypothesis",
}

source_suffix = ".rst"

# The master toctree document.
master_doc = "index"

# General information about the project.
project = "Hypothesis"
author = "the Hypothesis team"
copyright = f"2013-{datetime.date.today().year}, {author}"

_d = {}
_version_file = root.joinpath("src", "hypothesis", "version.py")
exec(_version_file.read_text(encoding="utf-8"), _d)
version = _d["__version__"]
release = _d["__version__"]


# custom role for version syntaxes.
# :v:`6.131.0`       = [v6.131.0](changelog.html#v6.13.0)
# :version:`6.131.0` = [version 6.131.0](changelog.html#v6.13.0)
class VersionRole(SphinxRole):
    def __init__(self, prefix):
        self.prefix = prefix

    def run(self):
        node = nodes.reference(
            "",
            f"{self.prefix}{self.text}",
            refuri=f"changelog.html#v{self.text.replace('.', '-')}",
        )
        return [node], []


def setup(app):
    if root.joinpath("RELEASE.rst").is_file():
        app.tags.add("has_release_file")

    # Workaround for partial-initialization problem when autodoc imports libcst
    import libcst

    import hypothesis.extra.codemods

    assert libcst
    assert hypothesis.extra.codemods

    # patch in mock array_api namespace so we can autodoc it
    from hypothesis.extra.array_api import (
        RELEASED_VERSIONS,
        make_strategies_namespace,
        mock_xp,
    )

    mod = types.ModuleType("xps")
    mod.__dict__.update(
        make_strategies_namespace(mock_xp, api_version=RELEASED_VERSIONS[-1]).__dict__
    )
    assert "xps" not in sys.modules
    sys.modules["xps"] = mod

    def process_signature(app, what, name, obj, options, signature, return_annotation):
        # manually override an ugly signature from .. autofunction. Alternative we
        # could manually document with `.. function:: run_conformance_test(...)`,
        # but that's less likely to stay up to date.
        if (
            name
            == "hypothesis.internal.conjecture.provider_conformance.run_conformance_test"
        ):
            # so we know if this ever becomes obsolete
            assert "_realize_objects" in signature
            signature = re.sub(
                r"_realize_objects=.*",
                "_realize_objects=st.from_type(object) | st.from_type(type).flatmap(st.from_type))",
                signature,
            )
        return signature, return_annotation

    app.connect("autodoc-process-signature", process_signature)
    app.add_role("v", VersionRole(prefix="v"))
    app.add_role("version", VersionRole(prefix="version "))


language = "en"
exclude_patterns = ["_build", "prolog.rst"]
pygments_style = "sphinx"
todo_include_todos = False

# To run linkcheck (last argument is the output dir)
#   sphinx-build --builder linkcheck hypothesis/docs linkcheck
linkcheck_ignore = [
    # we'll assume that python isn't going to break peps, and github isn't going
    # to break issues/pulls. (and if they did, we'd hopefully notice quickly).
    r"https://peps.python.org/pep-.*",
    r"https://github.com/HypothesisWorks/hypothesis/issues/\d+",
    r"https://github.com/HypothesisWorks/hypothesis/pull/\d+",
]

intersphinx_mapping = {
    "python": ("https://docs.python.org/3/", None),
    "numpy": ("https://numpy.org/doc/stable/", None),
    "pandas": ("https://pandas.pydata.org/docs/", None),
    "pytest": ("https://docs.pytest.org/en/stable/", None),
    "django": (
        "http://docs.djangoproject.com/en/stable/",
        "http://docs.djangoproject.com/en/stable/_objects/",
    ),
    "dateutil": ("https://dateutil.readthedocs.io/en/stable/", None),
    "redis": ("https://redis.readthedocs.io/en/stable/", None),
    "attrs": ("https://www.attrs.org/en/stable/", None),
    "sphinx": ("https://www.sphinx-doc.org/en/master/", None),
    "typing": ("https://typing.python.org/en/latest/", None),
    "IPython": ("https://ipython.readthedocs.io/en/stable/", None),
    "lark": ("https://lark-parser.readthedocs.io/en/stable/", None),
    "xarray": ("https://docs.xarray.dev/en/stable/", None),
}

autodoc_mock_imports = ["numpy", "pandas", "redis", "django", "pytz"]

rst_prolog = (Path(__file__).parent / "prolog.rst").read_text()

codeautolink_autodoc_inject = False
codeautolink_global_preface = """
from hypothesis import *
import hypothesis.strategies as st
from hypothesis.strategies import *
"""

# This config value must be a dictionary of external sites, mapping unique
# short alias names to a base URL and a prefix.
# See http://sphinx-doc.org/ext/extlinks.html
_repo = "https://github.com/HypothesisWorks/hypothesis/"
extlinks = {
    "commit": (_repo + "commit/%s", "commit %s"),
    "gh-file": (_repo + "blob/master/%s", "%s"),
    "gh-link": (_repo + "%s", "%s"),
    "issue": (_repo + "issues/%s", "issue #%s"),
    "pull": (_repo + "pull/%s", "pull request #%s"),
    "pypi": ("https://pypi.org/project/%s/", "%s"),
    "bpo": ("https://bugs.python.org/issue%s", "bpo-%s"),
    "xp-ref": ("https://data-apis.org/array-api/latest/API_specification/%s", "%s"),
    "wikipedia": ("https://en.wikipedia.org/wiki/%s", "%s"),
}

# -- Options for HTML output ----------------------------------------------

html_theme = "furo"
# remove "Hypothesis <version> documentation" from just below logo on the sidebar
html_theme_options = {"sidebar_hide_name": True}
html_static_path = ["_static"]
html_css_files = ["styles.css"]
htmlhelp_basename = "Hypothesisdoc"
html_favicon = "../../brand/favicon.ico"
html_logo = "../../brand/dragonfly-rainbow-150w.svg"


# -- Options for LaTeX output ---------------------------------------------

latex_elements = {}
latex_documents = [
    (master_doc, "Hypothesis.tex", "Hypothesis Documentation", author, "manual")
]
man_pages = [(master_doc, "hypothesis", "Hypothesis Documentation", [author], 1)]
texinfo_documents = [
    (
        master_doc,
        "Hypothesis",
        "Hypothesis Documentation",
        author,
        "Hypothesis",
        "Advanced property-based testing for Python.",
        "Miscellaneous",
    )
]
