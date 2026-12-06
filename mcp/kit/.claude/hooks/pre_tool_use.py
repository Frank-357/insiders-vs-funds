"""PreToolUse hook of the Claude kit (CLO-86): log every call, refuse what the kit does not allow.

Claude Code runs this before each MCP, subagent, skill and edit call in a session started in mcp/kit/
(see ../settings.json). It reads the hook input (JSON) on stdin, then:

  1. Decides, from the tool name (and for Edit the file path) alone:
     - an MCP tool that is not one of the insiders-snowflake server's three read-only tools, or one of
       Claude Code's MCP resource tools (ListMcpResourcesTool, ReadMcpResourceTool), is blocked;
     - an edit of any file other than this folder's prompts.md is blocked. The permission rules in
       ../settings.json say the same, but a relative Edit rule only reaches the folder Claude was started
       in (PR #79 review, item 2), so the hook checks the resolved path itself.
     Permission rules cannot say "no MCP tool except these three" (a deny rule wins over every allow
     rule); this can.
  2. Appends one line to .claude/tool-log.txt under the project folder (git-ignored, mcp/kit/.gitignore):
     UTC time, kind, tool, which agent made the call (main or the subagent's name) and what was asked
     (the SQL for run_readonly_sql, the arguments for the other allowed tools). Only the input is written,
     and for a blocked call only the names of its arguments, not their values (another connector's
     arguments can be an e-mail or an issue's text; review item 6). The hook runs before the tool, so no
     result ever reaches the log.
  3. Exits 2 to block (Claude Code then refuses the call and shows Claude the message on stderr), 0 to let
     the call through. Anything that goes wrong in the hook (input it cannot read, a log it cannot write)
     also exits 2, so a broken hook blocks instead of letting the call through (review item 1). The hook's
     entry in ../settings.json has "onFailure": "block" for the failures this file cannot catch itself
     (the interpreter missing, a timeout; Claude Code v2.1.295 or later).

Standard library only. Run by hand:
  echo '{"tool_name": "Agent", "tool_input": {"subagent_type": "verifier"}}' \
    | CLAUDE_PROJECT_DIR=. python .claude/hooks/pre_tool_use.py
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

SERVER = "insiders-snowflake"   # the server name in mcp/kit/.mcp.json
ALLOWED_MCP_TOOLS = {f"mcp__{SERVER}__{name}"
                     for name in ("flagged_companies", "company_timeline", "run_readonly_sql")}
# Claude Code's own tools that read any connected MCP server's resources (not named mcp__*).
MCP_RESOURCE_TOOLS = {"ListMcpResourcesTool", "ReadMcpResourceTool"}
LOG = Path(".claude") / "tool-log.txt"
NOTEBOOK = "prompts.md"   # the one file Claude may edit, in the project folder


# The tools the hook's matcher in ../settings.json sends here, besides mcp__* and the resource tools:
# kind and the input fields logged. Agent is the subagent tool; Task is its older name (the Week 5 kit
# matches both).
KINDS = {"Agent": ("SUBAGENT", ("subagent_type",)),
         "Task": ("SUBAGENT", ("subagent_type",)),
         "Skill": ("SKILL", ("skill", "args")),
         "Edit": ("EDIT", ("file_path",))}


def project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR", "."))


def decide(tool_name, tool_input):
    """The kind of call: BLOCKED, or MCP / SUBAGENT / SKILL / EDIT for a call the kit allows.

    A tool name the hook does not know raises KeyError, and main() blocks the call.
    """
    if tool_name.startswith("mcp__"):
        return "MCP" if tool_name in ALLOWED_MCP_TOOLS else "BLOCKED"
    if tool_name in MCP_RESOURCE_TOOLS:
        return "BLOCKED"
    kind, _ = KINDS[tool_name]
    if kind == "EDIT":
        target = (project_dir() / str(tool_input["file_path"])).resolve()
        if target != (project_dir() / NOTEBOOK).resolve():
            return "BLOCKED"
    return kind


def describe(kind, tool_name, tool_input):
    """What was asked, for one log line. A blocked call keeps only the names of its arguments."""
    if kind == "BLOCKED":
        detail = "arguments: " + ", ".join(sorted(str(k) for k in tool_input))
    elif tool_name.startswith("mcp__"):
        detail = tool_input["sql"] if "sql" in tool_input else json.dumps(tool_input, sort_keys=True)
    else:
        _, fields = KINDS[tool_name]
        detail = " ".join(str(tool_input[k]) for k in fields if k in tool_input)
    return " ".join(str(detail).split())   # one line per call, whatever the SQL's line breaks


def block(message):
    print(f"Blocked by mcp/kit/.claude/hooks/pre_tool_use.py: {message}", file=sys.stderr)
    return 2


def main():
    try:
        event = json.load(sys.stdin)
        tool_name, tool_input = event["tool_name"], event["tool_input"]
        kind = decide(tool_name, tool_input)
    except Exception as e:   # nothing known about the call, so nothing lets it through
        return block(f"the hook could not read this call ({type(e).__name__}: {e}), so it is blocked.")

    try:
        agent = event.get("agent_type", "main")   # Claude Code adds agent_type only inside a subagent
        when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"{when}  {kind}  {tool_name}  [{agent}]  {describe(kind, tool_name, tool_input)}\n"
        log = project_dir() / LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception as e:   # every call is logged before it runs, or it does not run
        return block(f"the hook could not log this call ({type(e).__name__}: {e}), so it is blocked.")

    if kind == "BLOCKED":
        if tool_name == "Edit":
            return block(f"in this kit Claude may edit only {NOTEBOOK} in this folder.")
        return block(f"in this kit Claude may call only the read-only tools of the {SERVER} MCP server "
                     f"({', '.join(sorted(ALLOWED_MCP_TOOLS))}). {tool_name} is not one of them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
