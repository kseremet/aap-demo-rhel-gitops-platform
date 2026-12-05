"""Run a bounded read-only diagnostic through one Linux MCP session."""

import asyncio
import re


DEFAULT_HOSTS = ("web-01", "web-02", "db-01", "app-01")
SCRIPT_TOOLS = frozenset({
    "validate_script", "run_script", "run_script_with_confirmation",
    "run_script_interactive", "execute_script", "get_execution_details",
})


class DiagnosticError(ValueError):
    """A diagnostic was refused or did not return usable evidence."""


def run_readonly(session_factory, host, allowed_hosts, script, description, max_output):
    if (not isinstance(host, str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", host)
            or host not in allowed_hosts):
        raise DiagnosticError("Host is not in AI_DIAGNOSTIC_HOSTS")

    async def collect():
        # The validated token belongs to the same MCP session, including stdio.
        async with session_factory() as session:
            names = {item.name for item in (await session.list_tools()).tools}
            if not {"validate_script", "run_script"} <= names:
                raise DiagnosticError("Linux MCP gatekeeper tools are unavailable")
            validation = await session.call_tool("validate_script", {
                "host": host, "description": description,
                "script_type": "bash", "script": script, "readonly": True,
            })
            data = getattr(validation, "structuredContent", None)
            if (getattr(validation, "isError", False) or not isinstance(data, dict)
                    or data.get("needs_confirmation") is not False
                    or not isinstance(data.get("token"), str) or not data["token"].strip()):
                raise DiagnosticError("Gatekeeper did not approve the read-only diagnostic")
            execution = await session.call_tool("run_script", {"token": data["token"]})
            if getattr(execution, "isError", False):
                raise DiagnosticError("Linux MCP refused or failed the diagnostic")
            text = "\n".join(item.text for item in execution.content if hasattr(item, "text"))
            if len(text) > max_output:
                raise DiagnosticError("Linux MCP output exceeds the diagnostic limit")
            return text

    async def bounded():
        return await asyncio.wait_for(collect(), timeout=180)

    return asyncio.run(bounded())
