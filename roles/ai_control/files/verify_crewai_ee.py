"""Read-only cutover check. No remediation or PR-publishing tools are available."""
import json
import os
from pathlib import PurePosixPath
import platform
import sqlite3
import subprocess
from uuid import uuid4

from crewai import Agent, Crew, Process, Task
from crewai.tools import tool
from crewai_tracing import trace_run
import incident_agent as incident
import pr_review_agent  # Verify both production entrypoints import in this EE.


def verify_model_tool_call(factory, entrypoint):
    """Require an executed repository read and consumption of its fresh result."""
    nonce = str(uuid4())
    observations = []

    @tool("read_verification_repository")
    def read_verification_repository() -> str:
        """Read the state repository root and return a fresh verification receipt."""
        listing = json.loads(incident.list_state_files.run(relative_path="."))
        assert listing["entries"], "The state repository is empty"
        observations.append(listing)
        # The receipt is deliberately absent from the prompt: a guessed answer
        # or a fabricated tool call cannot satisfy the readiness assertion.
        return json.dumps({"receipt": nonce, "entries": listing["entries"]})

    llm = factory()
    agent = Agent(role=f"{entrypoint} tool-calling verifier",
                  goal="Read the repository using the provided tool and echo its receipt",
                  backstory="Perform one read-only integration check.",
                  tools=[read_verification_repository], llm=llm,
                  cache=False, max_iter=4, verbose=False)
    task = Task(description=("Call read_verification_repository to read the repository. "
                             "Then reply READY followed by the exact receipt returned "
                             "by that tool. Do not invent a receipt."),
                expected_output="READY followed by the tool's receipt", agent=agent)
    reply = Crew(agents=[agent], tasks=[task], process=Process.sequential,
                 cache=False, verbose=False).kickoff()
    assert observations, f"{entrypoint}: the model did not execute the repository tool"
    assert nonce in str(reply) and "READY" in str(reply).upper(), (
        f"{entrypoint}: the model did not consume the tool result")
    return {"entrypoint": entrypoint, "model_api": incident.LLM_API,
            "tool_calls": len(observations), "tool_result_consumed": True}


def verify_lvm_tool_call(factory, entrypoint):
    """Exercise the production shared diagnostic and require fresh result consumption."""
    nonce, observations = str(uuid4()), []

    @tool("verify_live_lvm_capacity")
    def verify_live_lvm_capacity() -> str:
        """Inspect web-01 LVM through the production tool and return a fresh receipt."""
        report = json.loads(incident.inspect_lvm_capacity.run(host="web-01"))
        assert report["success"], "Production LVM diagnostic failed"
        vg = next(row for row in report["vg"] if row["vg_name"] == "vg_data")
        assert vg["vg_free"] > 0, "Demo VG has no free capacity"
        assert any(row["vg_name"] == "vg_data" and row["lv_name"] == "lv_data"
                   for row in report["lv"]), "Missing demo LV-to-VG mapping"
        observations.append(report)
        return json.dumps({"receipt": nonce, "evidence": report})

    agent = Agent(role=f"{entrypoint} LVM verifier",
                  goal="Execute the live LVM tool and report its fresh evidence",
                  backstory="Read-only verification; no remediation or publication tools.",
                  tools=[verify_live_lvm_capacity], llm=factory(), cache=False,
                  max_iter=4, verbose=False)
    task = Task(description=("Call verify_live_lvm_capacity once. Reply READY, the exact receipt, "
                             "and vg_data free bytes from its evidence. Do not guess."),
                expected_output="READY, receipt and vg_data free bytes", agent=agent)
    reply = str(Crew(agents=[agent], tasks=[task], process=Process.sequential,
                     cache=False, verbose=False).kickoff())
    assert observations and nonce in reply, f"{entrypoint}: live LVM tool not consumed"
    vg = next(row for row in observations[-1]["vg"] if row["vg_name"] == "vg_data")
    assert str(vg["vg_free"]) in reply, f"{entrypoint}: live capacity not consumed"
    return {"entrypoint": entrypoint, "tool_calls": len(observations),
            "tool_result_consumed": True, "vg_data_free_bytes": vg["vg_free"]}


def verify_wiki():
    """Check search, section lookup and matching provenance via the real tools."""
    if not incident.WIKI_URL:
        return {"enabled": False}
    snapshots = set()
    for section, variable in (("role: selinux", "selinux_fcontexts"),
                              ("role: crypto_policies", "crypto_policies_policy")):
        search = json.loads(incident.search_wiki.run(query=variable))
        match = next(hit for hit in search["matches"]
                     if hit["page_id"] == "collections/redhat.rhel_system_roles")
        page = json.loads(incident.read_wiki.run(page_id=match["page_id"], section=section))
        assert variable in page["markdown"] and page["url"] == match["url"]
        assert page["snapshot"] == search["snapshot"]
        snapshots.add(page["snapshot"])
    assert len(snapshots) == 1
    collection = "collections/redhat.rhel_system_roles"
    for kind, component, marker in (
        ("role", "selinux", "selinux_fcontexts"),
        ("role", "crypto_policies", "crypto_policies_policy"),
        ("module", "selinux", "role internal use"),
    ):
        response = json.loads(incident.search_wiki.run(
            query=f"redhat.rhel_system_roles.{component}", kind=kind,
        ))
        match, = response["matches"]
        if kind == "role":
            assert match["page_id"].startswith("roles/redhat.rhel_system_roles/")
            assert match["page_id"].endswith(f"/{component}") and match["version"]
            section = marker
        else:
            assert match["page_id"] == collection and match["section"] == f"{kind}: {component}"
            section = match["section"]
        page = json.loads(incident.read_wiki.run(page_id=match["page_id"], section=section))
        assert marker in page["markdown"] and page["snapshot"] == response["snapshot"]
    ambiguous = json.loads(incident.read_wiki.run(page_id=collection, section="selinux"))
    assert ambiguous["sections"] == ["role: selinux", "module: selinux"]
    return {"enabled": True, "snapshot": snapshots.pop(), "roles_checked": 2,
            "role_module_disambiguation": True, "versioned_readmes": True}


def verify_selinux_labels():
    """Exercise the production label tool, preferring the installed demo fixture."""
    host = "web-01"
    fixture = "/srv/rhel-gitops-selinux-demo/index.txt"
    marker = incident.call_linux_read_tool.run(
        tool_name="read_file", arguments_json=json.dumps({"host": host, "path": fixture}),
    )
    path = fixture if marker.strip() == "RHEL GitOps SELinux demo" else "/etc/os-release"
    report = json.loads(incident.inspect_selinux_labels.run(host=host, path=path))
    assert report["success"], "Production SELinux label diagnostic failed"
    assert report["host"] == host
    assert [label["path"] for label in report["labels"]] == [path, str(PurePosixPath(path).parent)]
    return report


def main():
    assert platform.machine() == "x86_64"
    assert sqlite3.sqlite_version_info >= (3, 35, 0)
    assert incident.MCP_MODE == "container"
    run_id = str(uuid4())
    with trace_run("ee-integration-verification", run_id):
        listing = json.loads(incident.list_state_files.run(relative_path="."))
        assert listing["entries"], "The fresh repository checkout is empty"
        owner, repo = incident._github_repo()
        incident._github_request("GET", f"/repos/{owner}/{repo}")
        pulls = incident._github_request("GET", f"/repos/{owner}/{repo}/pulls?state=all&per_page=1")
        pr_lookup = {"available": bool(pulls)}
        if pulls:
            number = pulls[0]["number"]
            pr = json.loads(incident.read_state_pull_request.run(number=number))
            assert pr["number"] == number and pr["repository"] == f"{owner}/{repo}"
            assert len(pr["files"]) <= 30 and sum(len(item["diff_excerpt"]) for item in pr["files"]) <= 16_000
            pr_lookup.update(number=number, merged=pr["merged"], files=len(pr["files"]))
        catalog = incident.mcp_client.tools()
        observation = incident.call_linux_read_tool.run(
            tool_name="read_file",
            arguments_json=json.dumps({"host": "web-01", "path": "/etc/os-release"}),
        )
        assert "Red Hat" in observation, "Read-only web-01 OS observation failed"
        system = json.loads(incident.call_linux_read_tool.run(
            tool_name="get_system_information", arguments_json=json.dumps({"host": "web-01"}),
        ))
        assert system.get("os_name") and system.get("os_version"), "No observed OS release"
        wiki_check = verify_wiki()
        installed_readme = json.loads(incident.read_installed_role_readme.run(host="web-01", role="selinux"))
        role_docs = json.loads(incident.find_role_documentation.run(
            host="web-01", role="selinux", section="selinux_fcontexts",
        ))
        if incident.WIKI_URL:
            assert role_docs.get("source") == "Quartz" and "selinux_fcontexts" in role_docs["markdown"]
        schema = incident.create_github_pull_request.args_schema.model_json_schema()
        item = schema["properties"]["changes"]["items"]
        if "$ref" in item:
            item = schema["$defs"][item["$ref"].rsplit("/", 1)[-1]]
        assert set(item["required"]) == {"path", "content"}, "PR tool does not expose a file list"
        selinux_check = verify_selinux_labels()
        # Exercise both production LLM constructors with native function tools.
        model_checks = [verify_model_tool_call(factory, entrypoint)
                        for entrypoint, factory in (("incident", incident._llm),
                                                    ("pr_review", pr_review_agent._llm))]
        lvm_checks = [verify_lvm_tool_call(factory, entrypoint)
                      for entrypoint, factory in (("incident", incident._llm),
                                                  ("pr_review", pr_review_agent._llm))]
        head = subprocess.check_output(
            ["git", "-C", str(incident.STATE_REPO_PATH), "rev-parse", "HEAD"], text=True,
        ).strip()
        print(json.dumps({"verified": True, "run_id": run_id, "architecture": platform.machine(),
                          "uid": os.geteuid(), "state_revision": head,
                          "authenticated_github_read": True, "external_mcp_tools": len(catalog),
                          "pr_lookup": pr_lookup,
                          "read_only_host": "web-01", "configured_model": incident.LLM_MODEL,
                          "observed_os_release": {"name": system["os_name"], "version": system["os_version"]},
                          "model_reply": "READY", "model_tool_checks": model_checks,
                          "lvm_tool_checks": lvm_checks,
                          "wiki_check": wiki_check,
                          "role_documentation_source": role_docs.get("source"),
                          "installed_role_readme_available": "markdown" in installed_readme,
                          "multi_file_pr_schema": True,
                          "selinux_check": selinux_check,
                          "both_entrypoints_imported": True}))


if __name__ == "__main__":
    main()
