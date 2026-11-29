"""Fixed read-only LVM evidence collection through the Linux MCP gatekeeper.

The caller controls only an inventory alias. Validation and execution share one
session, including for stdio servers whose tokens belong to a single process.
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import re

SCRIPT_TOOLS = frozenset({
    "validate_script", "run_script", "run_script_with_confirmation",
    "run_script_interactive", "execute_script", "get_execution_details",
})
DEFAULT_HOSTS = ("web-01", "web-02", "db-01", "app-01")
FIELDS = {
    "vg": "vg_name,vg_size,vg_free,vg_extent_size,vg_free_count",
    "lv": "vg_name,lv_name,lv_path,lv_size,lv_attr,segtype,pool_lv,origin",
    "pv": "pv_name,vg_name,pv_size,pv_free",
}
# No user-provided command, path, field selection, interpolation or write action.
LVM_SCRIPT = "set -euo pipefail\n" + "\n".join(
    "printf '%s' '" + ("{" if index == 0 else ",") + '"' + kind + '":' + "'\n"
    + f"/usr/sbin/{kind}s --readonly --nolocking --reportformat json --units b --nosuffix -o {fields}"
    for index, (kind, fields) in enumerate(FIELDS.items())
) + "\nprintf '%s\\n' '}'\n"


class DiagnosticError(ValueError):
    """Evidence is unavailable or cannot be trusted as a complete LVM report."""


def _integer(value):
    try:
        number = Decimal(str(value).strip())
        if not number.is_finite() or number < 0 or number != number.to_integral_value():
            raise InvalidOperation
        return int(number)
    except (InvalidOperation, ValueError, TypeError):
        raise DiagnosticError("Invalid or missing nonnegative integer in LVM report") from None


def normalize_report(payload):
    """Require all reports and normalize byte/count strings without rounding."""
    if not isinstance(payload, dict):
        raise DiagnosticError("LVM report must be an object")
    result = {}
    for kind, fields in FIELDS.items():
        try:
            reports = payload[kind]["report"]
            if len(reports) != 1 or not isinstance(reports[0][kind], list):
                raise ValueError
            rows = reports[0][kind]
        except (KeyError, TypeError, ValueError):
            raise DiagnosticError(f"Missing or malformed {kind} report") from None
        if len(rows) > 1024:
            raise DiagnosticError("LVM report exceeds the row limit")
        result[kind] = []
        for row in rows:
            if not isinstance(row, dict) or set(fields.split(",")) - row.keys():
                raise DiagnosticError(f"Incomplete {kind} row")
            normalized = {}
            for key in fields.split(","):
                if key.endswith(("_size", "_free", "_free_count")):
                    normalized[key] = _integer(row[key])
                elif isinstance(row[key], str):
                    normalized[key] = row[key].strip()
                else:
                    raise DiagnosticError(f"Invalid {key}")
            size = normalized.get(f"{kind}_size")
            free = normalized.get(f"{kind}_free")
            if free is not None and free > size:
                raise DiagnosticError("Free capacity exceeds total capacity")
            if kind == "vg" and (not normalized["vg_name"] or
                normalized["vg_extent_size"] <= 0 or
                normalized["vg_free_count"] * normalized["vg_extent_size"] != free):
                raise DiagnosticError("Inconsistent VG extent evidence")
            result[kind].append(normalized)
    names = [row["vg_name"] for row in result["vg"]]
    if len(names) != len(set(names)):
        raise DiagnosticError("Duplicate VG evidence")
    if any(row["vg_name"] not in names for row in result["lv"]):
        raise DiagnosticError("LV has no matching VG report")
    if any(row["vg_name"] and row["vg_name"] not in names for row in result["pv"]):
        raise DiagnosticError("PV has no matching VG report")
    return result


async def _collect(session_factory, host):
    async with session_factory() as session:
        names = {item.name for item in (await session.list_tools()).tools}
        if not {"validate_script", "run_script"} <= names:
            raise DiagnosticError("Linux MCP gatekeeper tools are unavailable")
        validation = await session.call_tool("validate_script", {
            "host": host, "description": "Read LVM volume groups, logical volumes and physical volumes as JSON; no changes.",
            "script_type": "bash", "script": LVM_SCRIPT, "readonly": True,
        })
        data = getattr(validation, "structuredContent", None)
        if (getattr(validation, "isError", False) or not isinstance(data, dict) or
            data.get("needs_confirmation") is not False or
            not isinstance(data.get("token"), str) or not data["token"].strip()):
            raise DiagnosticError("Gatekeeper did not approve the fixed read-only diagnostic")
        execution = await session.call_tool("run_script", {"token": data["token"]})
        if getattr(execution, "isError", False):
            raise DiagnosticError("Linux MCP refused or failed the LVM diagnostic")
        text = "\n".join(item.text for item in execution.content if hasattr(item, "text"))
        if len(text) > 131072:
            raise DiagnosticError("LVM output exceeds 128 KiB")
        try:
            report = normalize_report(json.loads(text))
        except (json.JSONDecodeError, TypeError):
            # Some server versions return execution-error text with isError=false.
            raise DiagnosticError("Linux MCP returned an execution error or invalid LVM JSON") from None
        return {"success": True, "host": host, "observed_at": datetime.now(timezone.utc).isoformat(),
                "source": "Linux MCP validate_script(readonly=true) -> run_script",
                "units": "bytes", **report}


def inspect_lvm(session_factory, host, allowed_hosts=DEFAULT_HOSTS):
    """Inspect a configured host; unknown aliases fail before contacting MCP."""
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", host) or host not in allowed_hosts:
        raise DiagnosticError("Host is not in AI_DIAGNOSTIC_HOSTS")

    async def bounded():
        return await asyncio.wait_for(_collect(session_factory, host), timeout=180)
    return asyncio.run(bounded())
