"""Collection references distinguish roles from same-named modules."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "crewai_wiki", ROOT / "roles/ai_control/files/crewai_wiki.py",
)
wiki = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wiki)

URL = "http://wiki"
PAGE = "collections/example.platform"
MARKDOWN = """# example.platform

## Modules (1)

### configure
Module implementation.

## Roles (2)

### role: configure
Role interface with configure_options.

### role: resize
Role interface with resize_target.
"""


@pytest.mark.parametrize("body", [MARKDOWN, MARKDOWN.replace("#", "").replace("\n ", "\n")])
def test_find_exact_role_and_module_sections(monkeypatch, body):
    monkeypatch.setattr(wiki, "catalog", lambda _: (
        "snapshot", {PAGE: {"title": "example.platform", "content": body}},
    ))
    monkeypatch.setattr(wiki, "fetch", lambda *_: MARKDOWN.encode())

    for kind, query, marker in (
        ("role", "example.platform.configure", "configure_options"),
        ("module", "configure", "Module implementation"),
        ("role", "resize", "resize_target"),
    ):
        match, = wiki.search(URL, query, kind)["matches"]
        page = wiki.read(URL, match["page_id"], match["section"])
        assert marker in page["markdown"]
        assert page["section"] == match["section"]

    assert wiki.read(URL, PAGE, "configure")["sections"] == [
        "role: configure", "module: configure",
    ]
    assert wiki.search(URL, "resize", "module")["matches"] == []
    assert wiki.search(URL, "other.platform.configure", "role")["matches"] == []


def test_generic_search_prefers_exact_variable_over_topic_words(monkeypatch):
    monkeypatch.setattr(wiki, "catalog", lambda _: ("snapshot", {
        "wiki/deployment": {"title": "Deployment", "content": "Role variables for system configuration"},
        PAGE: {"title": "Example", "content": "Set configure_options to manage features"},
    }))
    assert wiki.search(URL, "deployment role variables system configure_options")["matches"][0]["page_id"] == PAGE


def test_versioned_readme_wins_and_inline_variable_is_retrievable(monkeypatch):
    page_id = "roles/example.platform/1.2.3/configure"
    markdown = "# configure\n\n## Role Variables\n\n* `configure_options`\n\n    Set the options.\n"
    monkeypatch.setattr(wiki, "catalog", lambda _: ("snapshot", {
        PAGE: {"content": MARKDOWN}, page_id: {"content": markdown},
    }))
    monkeypatch.setattr(wiki, "fetch", lambda *_: markdown.encode())
    match, = wiki.search(URL, "example.platform.configure", "role")["matches"]
    assert match["page_id"] == page_id and match["version"] == "1.2.3"
    page = wiki.read(URL, page_id, "configure_options")
    assert page["matched_variable"] == "configure_options" and "Set the options." in page["markdown"]
