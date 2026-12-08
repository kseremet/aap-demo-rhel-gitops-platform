"""Exercise the actual template's repository helpers without LLM/network access."""

import ast
from contextlib import nullcontext
import json
import os
import re
import urllib.error
import urllib.parse
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import TypedDict

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "state"
    repo.mkdir()
    files = {
        "group_vars/all/kernel_settings.yml": "baseline:\n  net.core.somaxconn: 1024\n",
        "group_vars/web_servers/kernel_settings.yml": "# net.core.somaxconn: 65535\n",
        "site.yml": "- import_playbook: tasks/configure.yml\n",
    }
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    (repo / "binary.dat").write_bytes(b"\xff\x00")
    (repo / "large.txt").write_text("x" * 131073)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    # Parse the production functions, dropping only CrewAI's registration wrapper.
    source = (ROOT / "roles/ai_control/templates/incident_agent.py.j2").read_text()
    names = {"_state_path", "list_state_files", "search_state_files", "read_state_file", "_proposal_tree",
             "_repository_guidance", "run",
             "create_github_pull_request", "find_role_documentation", "read_state_pull_request"}
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if
                 (isinstance(node, ast.FunctionDef) and node.name in names)
                 or (isinstance(node, ast.ClassDef) and node.name == "ProposedFile")]
    for node in tree.body:
        node.decorator_list = []
    namespace = {"STATE_REPO_PATH": repo, "Path": Path, "json": json, "os": os, "subprocess": subprocess,
                 "re": re, "urllib": urllib, "TypedDict": TypedDict}
    exec(compile(tree, "repository-helpers", "exec"), namespace)
    namespace["list_state_files"].func = namespace["list_state_files"]
    return repo, SimpleNamespace(**namespace)


def test_committed_guidance_reaches_analyst_and_pr_author(repository):
    repo, tools = repository
    guide = repo / "AGENTS.md"
    guide.write_text("Baseline -> group -> host. Merge inputs in tasks/prepare_vars.yml.\n")
    subprocess.run(["git", "-C", str(repo), "add", "AGENTS.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=test@example.com",
                    "-c", "user.name=Test", "commit", "-qm", "trusted guide"], check=True)
    guide.write_text("Uncommitted override")
    task_globals = tools.run.__globals__
    task_globals.update(Agent=SimpleNamespace, Task=SimpleNamespace, _llm=lambda: None,
                        crew_verbose=lambda: False, trace_run=lambda *args: nullcontext(),
                        discover_linux_tools=None, call_linux_read_tool=None,
                        inspect_lvm_capacity=None, inspect_selinux_labels=None,
                        WIKI_GUIDANCE="", WIKI_TOOLS=[], Process=SimpleNamespace(sequential="sequential"),
                        AGENT_RUN_ID="test-run", Crew=lambda **kw: SimpleNamespace(kickoff=lambda: kw["tasks"]))

    tasks = tools.run("Test issue")
    for task in tasks[1:3]:
        assert "Baseline -> group -> host. Merge inputs in tasks/prepare_vars.yml." in task.description
        assert "Uncommitted override" not in task.description
    assert "State repository conventions" not in tasks[0].description


def test_root_and_directories_are_navigable(repository):
    _, tools = repository
    root = json.loads(tools.read_state_file("."))
    assert {"path": "group_vars", "type": "directory"} in root["entries"]
    group = json.loads(tools.list_state_files("group_vars/web_servers"))
    path = group["entries"][0]["path"]
    assert path == "group_vars/web_servers/kernel_settings.yml"
    assert "65535" in tools.read_state_file(path)
    assert not any(e["path"] == ".git" for e in root["entries"])


def test_search_finds_real_filenames_and_active_and_commented_values(repository):
    _, tools = repository
    results = json.loads(tools.search_state_files("SOMAXCONN"))
    assert {m["path"] for m in results["matches"]} == {
        "group_vars/all/kernel_settings.yml", "group_vars/web_servers/kernel_settings.yml"
    }
    assert all(m["line"] for m in results["matches"])
    assert any(m["text"].startswith("#") for m in results["matches"])
    assert results["skipped_files"] == 2
    assert not results["truncated"]
    assert json.loads(tools.search_state_files("kernel_settings"))["matches"]


@pytest.mark.parametrize("path", ["../outside.txt", "/etc/passwd", ".git/config", "escape", "git-alias/config"])
def test_traversal_and_symlink_escapes_are_refused(repository, path):
    repo, tools = repository
    (repo.parent / "outside.txt").write_text("private data")
    (repo / "escape").symlink_to(repo.parent / "outside.txt")
    (repo / "git-alias").symlink_to(repo / ".git", target_is_directory=True)
    assert "Cannot read" in tools.read_state_file(path)
    assert "private data" not in tools.read_state_file(path)


def test_missing_files_binary_files_and_limits_are_reported(repository):
    repo, tools = repository
    assert "List its parent" in tools.read_state_file("missing.yml")
    assert "Cannot read" in tools.read_state_file("binary.dat")
    assert "128 KiB" in tools.read_state_file("large.txt")
    assert "non-empty" in tools.search_state_files(" ")
    (repo / "many.txt").write_text("match\n" * 80)
    subprocess.run(["git", "-C", str(repo), "add", "many.txt"], check=True)
    results = json.loads(tools.search_state_files("match"))
    assert len(results["matches"]) == 60
    assert results["truncated"]


def test_agent_tool_registration():
    # Check the production agent wiring, not just the helper implementations.
    for template in ("incident_agent.py.j2", "pr_review_agent.py.j2"):
        tree = ast.parse((ROOT / "roles/ai_control/templates" / template).read_text())
        agents = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Name) and node.func.id == "Agent"]
        for agent in agents:
            tools = next(k.value for k in agent.keywords if k.arg == "tools")
            names = {n.id for n in tools.elts if isinstance(n, ast.Name)}
            if "read_state_file" in names:
                assert {"list_state_files", "search_state_files"} <= names


def test_multi_file_pr_commits_the_complete_batch_before_creating_branch(repository):
    repo, tools = repository
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=test@example.com",
                    "-c", "user.name=Test", "commit", "-qm", "baseline"], check=True)
    rev = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    publish = tools.create_github_pull_request.__globals__
    calls = []
    responses = iter([{"object": {"sha": rev}}, {"tree": {"sha": "prior-tree"}},
                      {"sha": "new-tree"}, {"sha": "new-commit"}, {},
                      {"html_url": "https://github.example/project/pull/1"}])

    def request(method, path, payload=None):
        calls.append((method, path, payload))
        return next(responses)

    publish.update(STATE_REPO_BRANCH="main", PR_BRANCH_PREFIX="aiops/", AGENT_RUN_ID="test-run-123456",
                   CREATED_PR_URL="",
                   _github_repo=lambda: ("org", "state"), _github_request=request, _build_pr_body=str)
    changes = [
        {"path": "site.yml", "content": "- import_playbook: tasks/configure.yml\n"},
        {"path": "host_vars/web-01/feature.yml", "content": "---\nexample: true\n"},
    ]
    report = json.loads(tools.create_github_pull_request(changes, "Update feature", "Evidence"))
    assert report["paths"] == [change["path"] for change in changes]
    assert [path.split("/repos/org/state")[1] for _, path, _ in calls] == [
        "/git/ref/heads/main", f"/git/commits/{rev}", "/git/trees", "/git/commits", "/git/refs", "/pulls",
    ]
    assert calls[2][2] == {"base_tree": "prior-tree", "tree": [
        {**change, "mode": "100644", "type": "blob"} for change in changes
    ]}
    assert calls[3][2]["parents"] == [rev]
    assert calls[4][2]["sha"] == "new-commit"

    # A rejected batch must leave the remote untouched.
    for path in ("site.yml/child", ".git/config", "host_vars/../outside.yml", "site.yml"):
        publish["CREATED_PR_URL"] = ""
        calls.clear()
        result = tools.create_github_pull_request([changes[0], {"path": path, "content": "x"}], "Title", "Body")
        assert result.startswith("REFUSED:") and not calls


def test_role_lookup_reads_installed_docs_only_after_quartz_fails(repository):
    _, tools = repository
    lookup = tools.find_role_documentation.__globals__
    calls = []
    quartz = {"markdown": "Role example"}

    def fallback(**_):
        calls.append("installed")
        return json.dumps({"markdown": "Installed example"})

    lookup.update(WIKI_URL="http://wiki", tool_result=lambda fn, *args: json.dumps(fn(*args)),
                  search=lambda *_: {"matches": [{"reference_type": "role README", "page_id": "role", "version": "1.2.3"}]},
                  read=lambda *_: quartz, read_installed_role_readme=SimpleNamespace(run=fallback))
    result = json.loads(tools.find_role_documentation("web-01", "storage", "storage_pools"))
    assert result["source"] == "Quartz" and not calls
    quartz = {"error": "Section not found"}
    result = json.loads(tools.find_role_documentation("web-01", "storage", "storage_pools"))
    assert result["source"] == "installed role README" and calls == ["installed"]


def test_pr_lookup_is_read_only_repo_scoped_and_bounded(repository):
    _, tools = repository
    scope = tools.read_state_pull_request.__globals__
    calls = []
    pr = {"html_url": "https://github.example/demo/state/pull/17", "title": "Investigate",
          "state": "closed", "merged": True, "merge_commit_sha": "merge-sha", "changed_files": 31}
    files = [{"filename": f"{i}.yml", "status": "modified", "patch": "x" * 4000}
             for i in range(30)]
    files[1].pop("patch")
    files[1]["previous_filename"] = "before.yml"

    def get(method, route):
        calls.append((method, route))
        return files if route.endswith("files?per_page=30") else pr

    scope.update(_github_repo=lambda: ("demo", "state"), _github_request=get)
    result = json.loads(tools.read_state_pull_request(17))
    assert calls == [("GET", "/repos/demo/state/pulls/17"),
                     ("GET", "/repos/demo/state/pulls/17/files?per_page=30")]
    assert result["merged"] and result["merge_commit_sha"] == "merge-sha"
    assert result["number"] == 17 and result["changed_files"] == 31 and result["files_truncated"]
    assert len(result["files"]) == 30
    assert sum(len(item["diff_excerpt"]) for item in result["files"]) == 16_000
    assert len(result["files"][0]["diff_excerpt"]) == 3000
    assert result["files"][1]["diff_status"] == "unavailable"
    assert result["files"][1]["previous_path"] == "before.yml"
    assert result["files"][-1]["diff_status"] == "truncated"

    calls.clear()
    for invalid in (True, -1, "https://github.example/other/repo/pull/17"):
        assert "error" in json.loads(tools.read_state_pull_request(invalid))
    assert not calls
    pr.update(state="open", merged=False)
    assert json.loads(tools.read_state_pull_request(17))["merge_commit_sha"] is None
