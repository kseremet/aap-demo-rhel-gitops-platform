# Publish the internal RHEL GitOps wiki

Use the generated wiki directory from the separate workbench wiki checkout. The
build publishes Markdown under `wiki/` and `collections/`. Keep intake material
in `custom/` until it has been ingested and reviewed. Each release has a snapshot
ID derived from the published Markdown. Large collection references appear in
linked sections in the browser. The agent tools read the original Markdown.
The build also publishes the full READMEs from the installed
`redhat.rhel_system_roles` collection under its manifest version. Install the
certified collection in the platform checkout's `collections/` directory, or
set `demo_quartz_roles_collection` to an existing collection directory containing
`MANIFEST.json` and `roles/`.

## Publish from the Mac

Use standalone Node.js 22 or newer with npm, Ansible, Git, and an authenticated
`oc` context for the demo cluster. In the platform checkout's local
`group_vars/all/demo_variables.yml`, set:

```yaml
demo_quartz_enabled: true
demo_quartz_wiki_path: "/Users/kseremet/Developer/aap-workbench-wiki/artifacts/llm-wiki"
```

From the platform checkout, run:

```bash
ansible-playbook playbooks/setup/configure_quartz.yml
```

This builds Quartz's static files on the Mac and uploads them as a binary build
context. OpenShift builds the serving image on an amd64 worker and deploys it
from the internal registry by digest. With Telepresence connected, open
[the internal wiki](http://rhel-gitops-wiki.koray.svc.cluster.local:8080/).
The wiki is served by a ClusterIP Service.

## Enable and verify agent access

Sync the AAP platform project from a revision containing the Quartz runtime
changes. Then run `ansible-playbook playbooks/casc.yml` to publish the wiki and
configure both CrewAI job templates and the VM fallback, or use the targeted
playbooks for those changes. Re-run the Quartz publishing playbook after
reviewing and ingesting wiki updates.

Run **JT - AI EE Verification** to verify both CrewAI entrypoints and check a
SELinux and crypto-policy lookup against the published snapshot. The tools
return a browser URL and snapshot identifier for citations. The incident and
PR-feedback agents use the wiki for role syntax and continue to use Linux MCP
and Git for host evidence and declared state.
