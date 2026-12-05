"""Fixed read-only LVM evidence collection through the Linux MCP gatekeeper.

The caller controls only an inventory alias. Validation and execution share one
session, including for stdio servers whose tokens belong to a single process.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from crewai_guarded import DEFAULT_HOSTS, DiagnosticError, run_readonly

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


def inspect_lvm(session_factory, host, allowed_hosts=DEFAULT_HOSTS):
    """Inspect a configured host; unknown aliases fail before contacting MCP."""
    text = run_readonly(
        session_factory, host, allowed_hosts, LVM_SCRIPT,
        "Read LVM volume groups, logical volumes and physical volumes as JSON; no changes.",
        max_output=131072,
    )
    try:
        report = normalize_report(json.loads(text))
    except (json.JSONDecodeError, TypeError):
        # Some server versions return execution-error text with isError=false.
        raise DiagnosticError("Linux MCP returned an execution error or invalid LVM JSON") from None
    return {"success": True, "host": host, "observed_at": datetime.now(timezone.utc).isoformat(),
            "source": "Linux MCP validate_script(readonly=true) -> run_script",
            "units": "bytes", **report}
