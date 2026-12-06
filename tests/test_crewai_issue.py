"""Tests for the GitHub event, authorization, dedupe, and summary boundary."""
import importlib.util
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

path = Path(__file__).resolve().parents[1] / "roles/ai_control/files/crewai_issue.py"
spec = importlib.util.spec_from_file_location("crewai_issue", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

REPO = "demo/state"
ISSUE = f"/repos/{REPO}/issues/16"
EVENT = "demo/state#16:701"


class GitHub:
    def __init__(self, role="admin"):
        self.role = role
        self.notes = []
        self.calls = []
        self.pulls = []
        self.issue = {"state": "open", "labels": [{"name": "ai-investigate"}],
                      "title": "SELinux denial", "body": "Observed 403", "html_url": f"https://github.com/{REPO}/issues/16"}
        self.comment = {"body": "/ai-followup Check the role README", "issue_url": f"https://api.github.com{ISSUE}",
                        "user": {"login": "maintainer", "type": "User"}}

    def request(self, method, url, payload=None):
        self.calls.append((method, url))
        if method == "POST":
            assert url == f"{ISSUE}/comments"
            note = {**payload, "user": {"id": 50}}
            self.notes.append(note)
            return note
        if url == ISSUE:
            return self.issue
        if url == f"/repos/{REPO}/issues/comments/701":
            return self.comment
        if url == f"/repos/{REPO}/collaborators/maintainer/permission":
            return {"role_name": self.role}
        if url == "/user":
            return {"id": 50}
        if url.startswith(f"{ISSUE}/comments?"):
            return self.notes
        if url.startswith(f"/repos/{REPO}/pulls?"):
            return self.pulls
        raise AssertionError(url)

    def prepare(self, event=EVENT):
        return module.prepare_issue_run(self.request, REPO, module.parse_event(event),
                                        "ai-investigate", "aiops/", "main")


def test_maintainer_followup_reuses_prior_outcome_and_deduplicates():
    github = GitHub("maintain")
    module.post_summary(github.request, github.prepare("demo/state#16"), "first",
                        "No supported role syntax was found.")
    followup = github.prepare()
    assert "Check the role README" in followup["problem"]
    assert "No supported role syntax was found." in followup["problem"]
    note = module.post_summary(github.request, followup, "second", "@user Evidence " + "x" * 1500,
                               "https://github.com/demo/state/pull/17")
    assert "followup=701" in note["body"] and "Pull request:" in note["body"]
    assert len(note["body"]) < 1300 and "@user" not in note["body"]
    assert github.prepare() is None


@pytest.mark.parametrize("role", ["write", "triage", "read", None])
def test_followup_requires_maintainer_role(role):
    github = GitHub(role)
    assert github.prepare() is None
    assert all(method == "GET" for method, _ in github.calls)


def test_followup_rejects_foreign_issue_bot_pr_or_unlabeled_issue():
    github = GitHub()
    assert github.prepare("other/state#16:701") is None and not github.calls
    github.comment["issue_url"] = "https://api.github.com/repos/demo/state/issues/18"
    assert github.prepare() is None
    github = GitHub()
    github.comment["user"]["type"] = "Bot"
    assert github.prepare() is None
    github = GitHub()
    github.issue["pull_request"] = {"url": "pr"}
    assert github.prepare() is None
    github = GitHub()
    github.issue["labels"] = []
    assert github.prepare() is None


def test_detects_only_matching_open_agent_pr():
    github = GitHub()
    def pr(number):
        return {"head": {"ref": "aiops/change"}, "html_url": f"https://github.com/demo/state/pull/{number}",
                "body": "Refs #16\n<!-- aiops-context:\n" + json.dumps({"issue_number": number}) + "\n-->"}
    github.pulls = [pr(160), pr(16)]
    assert github.prepare()["existing_pr"].endswith("/16")


def test_rejected_issue_summary_reports_permission_failure():
    def forbidden(*_):
        raise HTTPError("https://api.github.com", 403, "Forbidden", {}, None)

    with pytest.raises(module.IssueSummaryError, match="HTTP 403.*Issues read and write"):
        module.post_summary(forbidden, {"comment_id": 701, "issue_api": ISSUE}, "run", "Completed.")
