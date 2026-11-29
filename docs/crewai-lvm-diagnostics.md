# Shared CrewAI LVM diagnostics

Both the incident investigator and PR feedback investigator have the same
**Inspect LVM capacity** tool. It accepts only a configured inventory alias and
returns timestamped VG, LV and PV metadata, with capacities normalized to bytes.
It does not accept commands, requested sizes or remediation actions.

The helper submits a fixed Bash diagnostic to Linux MCP `validate_script` with
`readonly=true`, requires an explicit no-confirmation approval, then calls
`run_script` with the returned token in the same MCP session. Each LVM command
uses `--readonly --nolocking --reportformat json --units b --nosuffix`.
Validation tokens are never returned to agents. The generic diagnostic gateway
excludes script tools, so agents cannot substitute their own commands.

A successful transport is insufficient: malformed JSON, missing fields, negative
or fractional capacities, inconsistent free extents and command-error text all
fail closed. Failures mean missing evidence, not zero capacity. The existing MCP
host authorization and gatekeeper must also be enabled; this helper does not
replace either control.

Use filesystem usage and block-device tools to map the affected mount to an LV,
then inspect the corresponding VG's free extents. LV metadata includes segment
type, pool and origin fields to identify thin volumes and snapshots. This is
metadata evidence; it does not establish active-device status or thin-pool
utilization. Investigate those separately when relevant. An expansion proposal
must justify its size, retain VG headroom, preserve unrelated storage state and
use the existing storage role where possible. Only a reviewed and merged state
change should reach managed hosts through the reconciliation path.

## Reproducible configuration

`demo_ai_diagnostic_hosts` is a list of permitted aliases; the default is
`[web-01, web-02, db-01, app-01]`. Keep this aligned with MCP authorization.
CasC stores the list in both primary JTs and the EE verification JT. Both EE
jobs copy `crewai_lvm.py` from the platform project on every run; no image rebuild
is needed. VM bootstrap and runtime updates deploy the identical module and
write the alias list as `AI_DIAGNOSTIC_HOSTS` in the retained environment.

After publishing runtime changes to the configured platform SCM branch:

```bash
ansible-playbook playbooks/setup/update_crewai_runtime.yml --vault-id @prompt
ansible-playbook playbooks/aap_config.yml --vault-id @prompt
```

The regular `playbooks/casc.yml` entry point includes these runtime and AAP
configuration paths. Keep local demo variables pointed at the tested platform
branch until the changes are integrated into the default branch.

Launch **JT - AI EE Verification** for a read-only live check. It exercises both
production model constructors with repository reads and the fixed LVM tool,
requires consumption of fresh tool receipts and actual `vg_data` free bytes,
and checks the demo `lv_data` mapping. It exposes no issue/PR or host-write tools.
For the VM fallback, run the deployed `verify_crewai_ee.py` with its existing venv
from `/home/cloud-user/agentic-aiops`; the scripts load the retained `.env`.
The verifier assumes the prepared `web-01` capacity fixture exists and its VG
has free capacity. It is not a general fleet health check.

The full alert → issue → proposal → feedback → merge → verification rehearsal
remains a separate test. These diagnostics neither fill nor expand a filesystem.
