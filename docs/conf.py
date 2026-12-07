"""Sphinx configuration for the gitnest documentation (build: ``hatch -e docs run build``)."""

from __future__ import annotations

import sys
from importlib.metadata import version as package_version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

project = "gitnest"
author = "octanima-labs"
copyright = "octanima-labs"
release = package_version("gitnest")
version = release

extensions = [
    "myst_parser",
    "sphinx.ext.autodoc",
    "sphinx.ext.intersphinx",
    "sphinx.ext.viewcode",
    "sphinx_autodoc_typehints",
]

source_suffix = {".md": "markdown", ".rst": "restructuredtext"}
root_doc = "index"
exclude_patterns = ["_build", "favicon"]

myst_heading_anchors = 3
myst_enable_extensions = ["colon_fence"]

autodoc_member_order = "bysource"
autodoc_default_options = {"members": True, "show-inheritance": True}
autodoc_typehints_format = "short"
typehints_use_signature = True
typehints_use_signature_return = True
always_document_param_types = False
# Third-party classes imported into gitnest modules (rich progress columns) carry
# annotations that cannot be resolved outside their own module.
suppress_warnings = ["sphinx_autodoc_typehints.forward_reference"]

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "requests": ("https://requests.readthedocs.io/en/latest", None),
}

html_theme = "pydata_sphinx_theme"
html_title = "gitnest"
html_favicon = "favicon/favicon.ico"
# The logos stay in docs/ because the README (also on PyPI) links them there.
html_static_path = ["logo_with_title.png", "logo_with_title_white.png"]
html_theme_options = {
    "logo": {
        "image_light": "_static/logo_with_title.png",
        "image_dark": "_static/logo_with_title_white.png",
        "alt_text": "gitnest",
    },
    "github_url": "https://github.com/octanima-labs/gitnest",
    "navigation_with_keys": False,
}
