"""CLO-86: the Claude kit in mcp/kit/ - its JSON files, a leash that allows nothing that writes, and the
hook that logs every call and blocks other MCP servers' tools.

Offline: no Claude Code session and no Snowflake connection. What Claude Code does with these files in a
live session is not tested here.
"""
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

MCP_DIR = Path(__file__).resolve().parents[1]
REPO = MCP_DIR.parent
KIT = MCP_DIR / "kit"
SETTINGS = KIT / ".claude" / "settings.json"
HOOK = KIT / ".claude" / "hooks" / "pre_tool_use.py"
LOG = Path(".claude") / "tool-log.txt"

SERVER = "insiders-snowflake"
TOOLS = {"flagged_companies", "company_timeline", "run_readonly_sql"}
MCP_TOOLS = {f"mcp__{SERVER}__{t}" for t in TOOLS}
NO_WRITE_TOOLS = {"Bash", "PowerShell", "Monitor", "WebFetch", "WebSearch", "Write", "NotebookEdit"}
MCP_RESOURCE_TOOLS = {"ListMcpResourcesTool", "ReadMcpResourceTool"}   # read any server's resources


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def frontmatter(path):
    _, head, body = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(head), body


def permissions():
    return load_json(SETTINGS)["permissions"]


def hook_entry():
    (entry,) = load_json(SETTINGS)["hooks"]["PreToolUse"]
    (hook,) = entry["hooks"]
    return entry["matcher"], hook


def test_kit_has_every_piece():
    pieces = [".mcp.json", ".claude/settings.json", ".claude/hooks/pre_tool_use.py",
              ".claude/agents/verifier.md", ".claude/skills/number-check/SKILL.md",
              ".claude/commands/plan-verify.md", "CLAUDE.md", "prompts.md", ".gitignore"]
    assert [p for p in pieces if not (KIT / p).is_file()] == []


def test_json_files_parse():
    for path in (SETTINGS, KIT / ".mcp.json"):
        assert isinstance(load_json(path), dict)


def test_mcp_json_starts_the_same_server_as_the_repo_root():
    (name, server), = load_json(KIT / ".mcp.json")["mcpServers"].items()
    (root_server,) = load_json(REPO / ".mcp.json")["mcpServers"].values()
    assert name == SERVER
    # Paths are relative to mcp/kit/, where Claude Code starts the server.
    assert Path(os.path.normpath(KIT / server["command"])) == REPO / ".venv" / "bin" / "python"
    assert [(KIT / a).resolve() for a in server["args"]] == [MCP_DIR / "server.py"]
    # Only the connection name goes to the server, the same way as the root .mcp.json.
    assert server["type"] == root_server["type"] == "stdio"
    assert server["env"] == root_server["env"] == {
        "SNOWFLAKE_DEFAULT_CONNECTION_NAME": "${SNOWFLAKE_DEFAULT_CONNECTION_NAME:-}"}
    assert load_json(SETTINGS)["enabledMcpjsonServers"] == [SERVER]


def test_allowed_mcp_tools_are_the_servers_three_tools():
    allowed = {r for r in permissions()["allow"] if r.startswith("mcp__")}
    spec = importlib.util.spec_from_file_location("kit_pre_tool_use", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    assert allowed == hook.ALLOWED_MCP_TOOLS == MCP_TOOLS

    pytest.importorskip("mcp.server.fastmcp")
    import asyncio

    import server
    assert {t.name for t in asyncio.run(server.mcp.list_tools())} == TOOLS


def test_leash_allows_nothing_that_writes():
    perms = permissions()
    assert set(perms) == {"allow", "deny", "blockWritesOutsideWorkingDirectories"}
    # The three read-only tools and edits to the lab notebook, nothing else.
    assert set(perms["allow"]) == MCP_TOOLS | {"Edit(./prompts.md)"}
    deny = perms["deny"]
    # Bare names deny every use: no shell, no web, no new files, no other server's resources.
    assert NO_WRITE_TOOLS | MCP_RESOURCE_TOOLS <= set(deny)
    # Every edit in the kit folder except prompts.md: the carve-out must come after the rule it cuts.
    assert deny.index("Edit(**)") < deny.index("Edit(!prompts.md)")
    assert not [r for r in deny if r.startswith("Edit(") and r not in ("Edit(**)", "Edit(!prompts.md)")]
    # Edits outside mcp/kit/ (server.py, the repo) are refused too.
    assert perms["blockWritesOutsideWorkingDirectories"] is True


def test_rules_are_tool_or_tool_with_content():
    perms = permissions()
    rule = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(\(.+\))?")
    assert [r for r in perms["allow"] + perms["deny"] if not rule.fullmatch(r)] == []


def test_secret_files_cannot_be_read():
    """Every secret pattern of the repo's .gitignore, anywhere on disk, plus ~/.snowflake/."""
    lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    start = lines.index("# Secrets — never commit") + 1
    secrets = []
    for line in lines[start:]:
        if not line.strip():
            break
        if not line.startswith("!"):   # !.env.example is not a secret
            secrets.append(line.strip())
    assert ".env" in secrets and "connections.toml" in secrets
    deny = set(permissions()["deny"])
    assert [s for s in secrets if f"Read(//**/{s})" not in deny] == []
    assert "Read(~/.snowflake/**)" in deny
    # PR #79 review item 3: gcloud's application default credentials (we use GCS), SSH and AWS keys.
    assert {"Read(//**/application_default_credentials.json)", "Read(~/.config/gcloud/**)",
            "Read(~/.ssh/**)", "Read(~/.aws/**)"} <= deny


def test_hook_matcher_and_command():
    matcher, hook = hook_entry()
    # Claude Code reads a matcher with characters other than letters, digits, _ - , | and spaces as an
    # unanchored JavaScript regex; this one is anchored, and simple enough to behave the same in Python.
    m = re.compile(matcher)
    for name in (sorted(MCP_TOOLS) + ["mcp__claude_ai_Linear__list_issues", *sorted(MCP_RESOURCE_TOOLS),
                                      "Agent", "Task", "Skill", "Edit"]):
        assert m.search(name), name
    for name in ["Read", "Grep", "Bash", "Write", "NotebookEdit", "TaskStop", "ToolSearch"]:
        assert not m.search(name), name

    assert hook["type"] == "command"
    # PR #79 review item 1: a hook that fails to start or times out blocks the call (Claude Code v2.1.295+).
    assert hook["onFailure"] == "block" and hook["timeout"] == 10
    python, script = shlex.split(hook["command"].replace("$CLAUDE_PROJECT_DIR", str(KIT)))
    assert Path(os.path.normpath(python)) == REPO / ".venv" / "bin" / "python"   # the server's python
    assert Path(script) == HOOK


@pytest.fixture
def run_hook(tmp_path):
    """Run the hook command exactly as settings.json has it, in a copy of the layout under tmp_path:
    <tmp>/.venv/bin/python -> this interpreter, <tmp>/mcp/kit/.claude/hooks/pre_tool_use.py."""
    if sys.platform == "win32":   # PR #79 review item 7: WinError 1314 on the symlink
        pytest.skip("the hook command is a POSIX path (.venv/bin/python), and a symlink needs a privilege on Windows")
    kit = tmp_path / "mcp" / "kit"
    (kit / ".claude" / "hooks").mkdir(parents=True)
    shutil.copy(HOOK, kit / ".claude" / "hooks" / HOOK.name)
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").symlink_to(sys.executable)
    _, hook = hook_entry()
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(kit)}

    def raw(text):
        return subprocess.run(["bash", "-c", hook["command"]], input=text, text=True,
                              capture_output=True, env=env, timeout=30)

    def run(event):
        return raw(json.dumps(event))

    run.raw = raw
    run.log = kit / LOG
    run.kit = kit
    return run


def test_hook_logs_one_line_per_call_and_blocks_other_servers(run_hook):
    real_log = KIT / LOG
    before = real_log.read_bytes() if real_log.exists() else None
    sql = "SELECT COUNT(*)\nFROM INSIDERS.MART.SIGNAL_EVENT_V\nWHERE quarter = '2025Q3'"
    notebook = str(run_hook.kit / "prompts.md")
    calls = [
        ({"tool_name": f"mcp__{SERVER}__run_readonly_sql", "tool_input": {"sql": sql, "max_rows": 10}}, 0),
        ({"tool_name": f"mcp__{SERVER}__flagged_companies", "tool_input": {"quarter": "2025Q3"}}, 0),
        ({"tool_name": "Agent", "tool_input": {"subagent_type": "verifier", "description": "check",
                                               "prompt": "Recompute the cell count."}}, 0),
        ({"tool_name": f"mcp__{SERVER}__run_readonly_sql", "tool_input": {"sql": "SELECT 1"},
          "agent_type": "verifier"}, 0),
        ({"tool_name": "Skill", "tool_input": {"skill": "number-check", "args": "n_sell_buy from flagged_companies"}}, 0),
        ({"tool_name": "Edit", "tool_input": {"file_path": notebook, "old_string": "a", "new_string": "b"}}, 0),
        ({"tool_name": "Edit", "tool_input": {"file_path": "prompts.md", "old_string": "a", "new_string": "b"}}, 0),
        ({"tool_name": "mcp__claude_ai_Linear__list_issues", "tool_input": {"query": "CLO-86"}}, 2),
    ]
    results = [(run_hook(event), code) for event, code in calls]
    assert [r.returncode for r, _ in results] == [code for _, code in calls]
    assert results[-1][0].stderr.startswith("Blocked by mcp/kit/.claude/hooks/pre_tool_use.py")
    assert all(r.stderr == "" for r, _ in results[:-1])

    lines = run_hook.log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(calls)
    assert all(re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ  ", line) for line in lines)
    rest = [line.split("  ", 1)[1] for line in lines]
    assert rest == [
        f"MCP  mcp__{SERVER}__run_readonly_sql  [main]  "
        "SELECT COUNT(*) FROM INSIDERS.MART.SIGNAL_EVENT_V WHERE quarter = '2025Q3'",
        f'MCP  mcp__{SERVER}__flagged_companies  [main]  {{"quarter": "2025Q3"}}',
        "SUBAGENT  Agent  [main]  verifier",
        f"MCP  mcp__{SERVER}__run_readonly_sql  [verifier]  SELECT 1",
        "SKILL  Skill  [main]  number-check n_sell_buy from flagged_companies",
        f"EDIT  Edit  [main]  {notebook}",
        "EDIT  Edit  [main]  prompts.md",
        "BLOCKED  mcp__claude_ai_Linear__list_issues  [main]  arguments: query",
    ]
    # Inputs only: what an edit writes and what a subagent is told stay out of the log.
    assert "new_string" not in run_hook.log.read_text(encoding="utf-8")
    assert "Recompute" not in run_hook.log.read_text(encoding="utf-8")
    # The test wrote under tmp_path, not into the kit's own log.
    assert (real_log.read_bytes() if real_log.exists() else None) == before


def test_hook_blocks_edits_of_any_other_file(run_hook):
    # PR #79 review item 2: Edit(**) is relative to the folder Claude was started in, so ../server.py and
    # the rest of the repo are refused here, from the resolved path, whatever the permission rules reach.
    kit = run_hook.kit
    for path in (kit.parent / "server.py", kit / ".." / "server.py", kit / "sub" / "prompts.md",
                 kit / ".claude" / "settings.json", kit.parents[1] / "CLAUDE.md", Path("/tmp/prompts.md")):
        r = run_hook({"tool_name": "Edit", "tool_input": {"file_path": str(path), "old_string": "secret-old",
                                                          "new_string": "secret-new"}})
        assert r.returncode == 2, path
        assert "may edit only prompts.md" in r.stderr
    log = run_hook.log.read_text(encoding="utf-8")
    assert log.count("BLOCKED  Edit  [main]  arguments: file_path, new_string, old_string") == 6
    assert "secret" not in log and "server.py" not in log


def test_hook_blocks_the_mcp_resource_tools_and_logs_no_argument_values(run_hook):
    # Review items 4 and 6: the resource tools read other servers' resources; a blocked call's values
    # (an e-mail, an issue's text) stay out of the log.
    calls = [{"tool_name": "ReadMcpResourceTool", "tool_input": {"server": "gmail", "uri": "mail://inbox/1"}},
             {"tool_name": "ListMcpResourcesTool", "tool_input": {}},
             {"tool_name": "mcp__claude_ai_Gmail__send", "tool_input": {"body": "private text", "to": "x@y.z"}}]
    assert [run_hook(c).returncode for c in calls] == [2, 2, 2]
    lines = [line.split("  ", 1)[1] for line in run_hook.log.read_text(encoding="utf-8").splitlines()]
    assert lines == ["BLOCKED  ReadMcpResourceTool  [main]  arguments: server, uri",
                     "BLOCKED  ListMcpResourcesTool  [main]  arguments:",
                     "BLOCKED  mcp__claude_ai_Gmail__send  [main]  arguments: body, to"]


def test_hook_blocks_when_it_fails(run_hook):
    # Review item 1: Claude Code lets the call through on any exit code but 2, so every failure exits 2.
    # Input the hook cannot read.
    for event in ("not json", {"tool_input": {}}, {"tool_name": "Edit"}, {"tool_name": "Read", "tool_input": {}}):
        r = run_hook(event) if isinstance(event, dict) else run_hook.raw(event)
        assert r.returncode == 2 and "could not read this call" in r.stderr, event
    # A null sql (another server's tool) no longer raises before the decision.
    r = run_hook({"tool_name": "mcp__other__run_sql", "tool_input": {"sql": None}})
    assert r.returncode == 2 and "is not one of them" in r.stderr
    r = run_hook({"tool_name": f"mcp__{SERVER}__run_readonly_sql", "tool_input": {"sql": None}})
    assert r.returncode == 0
    assert run_hook.log.read_text(encoding="utf-8").splitlines()[-1].endswith("run_readonly_sql  [main]  None")
    # A log it cannot write: even an allowed call is blocked, since every call is logged before it runs.
    run_hook.log.unlink()
    run_hook.log.mkdir()
    for event in ({"tool_name": f"mcp__{SERVER}__flagged_companies", "tool_input": {}},
                  {"tool_name": "mcp__other__tool", "tool_input": {}}):
        r = run_hook(event)
        assert r.returncode == 2 and "could not log this call" in r.stderr, event


def test_log_is_git_ignored_and_not_tracked():
    for path in ("mcp/kit/.claude/tool-log.txt", "mcp/kit/.claude/settings.local.json"):
        assert subprocess.run(["git", "check-ignore", "-q", path], cwd=REPO).returncode == 0, path
        tracked = subprocess.run(["git", "ls-files", path], cwd=REPO, capture_output=True, text=True)
        assert tracked.stdout == ""


def test_verifier_has_fewer_tools_and_preloads_number_check():
    meta, body = frontmatter(KIT / ".claude" / "agents" / "verifier.md")
    assert meta["name"] == "verifier" and meta["description"]
    assert {t.strip() for t in meta["tools"].split(",")} == {"Read", f"mcp__{SERVER}__run_readonly_sql"}
    assert meta["skills"] == ["number-check"]
    skill, _ = frontmatter(KIT / ".claude" / "skills" / "number-check" / "SKILL.md")
    assert skill["name"] == "number-check" and skill["description"]
    assert "MATCH" in body and "DIFF" in body


def test_plan_verify_takes_the_question_and_has_three_steps():
    meta, body = frontmatter(KIT / ".claude" / "commands" / "plan-verify.md")
    assert meta["description"] and meta["argument-hint"]
    assert "$ARGUMENTS" in body
    assert [s for s in ("**PLAN**", "**RUN**", "**VERIFY**", "verifier") if s not in body] == []
