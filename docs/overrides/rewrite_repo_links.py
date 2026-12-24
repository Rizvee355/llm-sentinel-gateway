"""MkDocs hook rewriting ../../ repository links to canonical GitHub URLs at docs-build time."""

from __future__ import annotations

import re

_REPO_BLOB_BASE = "https://github.com/Rizvee355/llm-sentinel-gateway/blob/main/"
_REPO_TREE_BASE = "https://github.com/Rizvee355/llm-sentinel-gateway/tree/main/"
_LINK_RE = re.compile(r"\]\(\.\./\.\./([^)#\s]+)(#[^)\s]+)?\)")


def on_page_markdown(markdown: str, **kwargs: object) -> str:
    """Rewrite ../../<repo-path> links in docs/guides/* so GitHub Pages has zero 404s."""
    _ = kwargs

    def _replace(match: re.Match[str]) -> str:
        target = match.group(1)
        anchor = match.group(2) or ""
        base = _REPO_TREE_BASE if target.endswith("/") else _REPO_BLOB_BASE
        return f"]({base}{target}{anchor})"

    return _LINK_RE.sub(_replace, markdown)
