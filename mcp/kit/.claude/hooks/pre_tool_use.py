"""PreToolUse hook of the Claude kit (CLO-86): log every call, refuse other MCP servers' tools.

Claude Code runs this before each MCP, subagent, skill and edit call in a session started in mcp/kit/
(see ../settings.json). It reads the hook input (JSON) on stdin, then:

  1. Appends one line to .claude/tool-log.txt under the project folder (git-ignored, mcp/kit/.gitignore):
     UTC time, kind, tool, which agent made the call (main or the subagent's name) and what was asked
     (the SQL for run_readonly_sql, the arguments for the other tools). Only the input is written. The
     hook runs before the tool, so no result ever reaches the log.
  2. Exits 2 for an MCP tool that is not one of the insiders-snowflake server's three read-only tools.
     Claude Code then blocks the call and shows Claude the message on stderr. Permission rules cannot
     say "no MCP tool except these three" (a deny rule wins over every allow rule); this can.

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
LOG = Path(".claude") / "tool-log.txt"


# The tools the hook's matcher in ../settings.json sends here, besides mcp__*: kind and the input fields
# logged. Agent is the subagent tool; Task is its older name (the Week 5 kit matches both).
KINDS = {"Agent": ("SUBAGENT", ("subagent_type",)),
         "Task": ("SUBAGENT", ("subagent_type",)),
         "Skill": ("SKILL", ("skill", "args")),
         "Edit": ("EDIT", ("file_path",))}


def describe(tool_name, tool_input):
    """Kind of call and what was asked, for one log line."""
    if tool_name.startswith("mcp__"):
        kind = "MCP" if tool_name in ALLOWED_MCP_TOOLS else "BLOCKED"
        detail = tool_input["sql"] if "sql" in tool_input else json.dumps(tool_input, sort_keys=True)
    else:
        kind, fields = KINDS[tool_name]
        detail = " ".join(str(tool_input[k]) for k in fields if k in tool_input)
    return kind, " ".join(detail.split())   # one line per call, whatever the SQL's line breaks


def main():
    event = json.load(sys.stdin)
    tool_name = event["tool_name"]
    kind, detail = describe(tool_name, event["tool_input"])
    agent = event.get("agent_type", "main")   # Claude Code adds agent_type only inside a subagent
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    log = Path(os.environ.get("CLAUDE_PROJECT_DIR", ".")) / LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(f"{when}  {kind}  {tool_name}  [{agent}]  {detail}\n")

    if kind == "BLOCKED":
        print(f"Blocked by mcp/kit/.claude/hooks/pre_tool_use.py: in this kit Claude may call only the "
              f"read-only tools of the {SERVER} MCP server ({', '.join(sorted(ALLOWED_MCP_TOOLS))}). "
              f"{tool_name} is not one of them.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
