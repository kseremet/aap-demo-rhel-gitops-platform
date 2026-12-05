"""Read SELinux labels and inodes for a path and its immediate parent."""

from datetime import datetime, timezone
from pathlib import PurePosixPath
import re
from shlex import quote

from crewai_guarded import DEFAULT_HOSTS, DiagnosticError, run_readonly


def inspect_selinux(session_factory, host, path, allowed_hosts=DEFAULT_HOSTS):
    """Read metadata only. The final component of each path is not dereferenced."""
    if (not isinstance(path, str) or len(path) > 1024
            or not re.fullmatch(r"(?:/[A-Za-z0-9_.-]+)+", path)
            or {".", ".."}.intersection(path.split("/"))):
        raise DiagnosticError("Provide an absolute file or directory path without traversal")

    paths = [path, str(PurePosixPath(path).parent)]
    script = "/usr/bin/stat --printf='%C %i\\n' -- " + " ".join(quote(item) for item in paths)
    output = run_readonly(
        session_factory, host, allowed_hosts, script,
        "Read SELinux labels and inode numbers for the path and its parent. No changes.",
        max_output=4096,
    )
    labels = []
    rows = output.splitlines()
    if len(rows) != len(paths):
        raise DiagnosticError("Linux MCP returned incomplete SELinux metadata")
    for item, row in zip(paths, rows):
        match = re.fullmatch(r"([^:\s]+:[^:\s]+:[^:\s]+:[^\s]+) ([0-9]+)", row)
        if not match:
            raise DiagnosticError("Linux MCP returned an unavailable or invalid SELinux label")
        labels.append({"path": item, "context": match[1], "inode": int(match[2])})
    return {"success": True, "host": host, "observed_at": datetime.now(timezone.utc).isoformat(),
            "source": "Linux MCP validate_script(readonly=true) -> run_script",
            "labels": labels}
