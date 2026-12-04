"""CLO-85: mcp/server.py registers three read-only tools and opens an AGENT-only Snowflake session.

snowflake.connector.connect is replaced by a fake, so no Snowflake account is needed.
"""
import asyncio
import inspect

import pytest

pytest.importorskip("mcp.server.fastmcp")

import server  # noqa: E402  (after the importorskip on purpose)
import signal_tools as T  # noqa: E402


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        self.conn.executed.append(sql)

    def fetchone(self):
        return self.conn.session

    def close(self):
        pass


class FakeConnection:
    def __init__(self, session):
        self.session, self.executed, self.closed = session, [], False

    def cursor(self):
        return FakeCursor(self)

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True


@pytest.fixture
def fake_connect(monkeypatch):
    """Replace snowflake.connector.connect; returns the list of kwargs it was called with."""
    calls = []
    state = {"session": ("AGENT", '{"roles":"","value":""}')}

    def connect(**kwargs):
        calls.append(kwargs)
        state["conn"] = FakeConnection(state["session"])
        return state["conn"]

    monkeypatch.setattr(server.snowflake.connector, "connect", connect)
    monkeypatch.setattr(server, "_conn", None)
    monkeypatch.setenv(server.CONNECTION_ENV, "my_connection")
    return calls, state


def test_three_read_only_tools():
    tools = asyncio.run(server.mcp.list_tools())
    assert sorted(t.name for t in tools) == ["company_timeline", "flagged_companies", "run_readonly_sql"]
    for tool in tools:
        assert tool.annotations.readOnlyHint is True and tool.annotations.destructiveHint is False


def test_connection_comes_from_the_named_connection_only(fake_connect):
    calls, state = fake_connect
    server._connect()
    (kwargs,) = calls
    assert kwargs["connection_name"] == "my_connection"
    assert kwargs["role"] == "AGENT" and kwargs["warehouse"] == "TEAM6_WH"
    # Account, user and credentials stay in connections.toml.
    assert not {"account", "user", "password", "private_key_file", "token"} & set(kwargs)


def test_statement_timeout_is_set_on_the_session(fake_connect):
    calls, state = fake_connect
    server._connect()
    params = calls[0]["session_parameters"]
    assert params["STATEMENT_TIMEOUT_IN_SECONDS"] == T.STATEMENT_TIMEOUT_SECONDS == 60
    assert params["QUERY_TAG"] == server.QUERY_TAG
    assert params["MULTI_STATEMENT_COUNT"] == 1         # Snowflake refuses a second statement too


def test_secondary_roles_are_turned_off_and_checked(fake_connect):
    calls, state = fake_connect
    conn = server._connect()
    assert conn.executed[0] == "USE SECONDARY ROLES NONE"
    assert "CURRENT_SECONDARY_ROLES()" in conn.executed[1]
    assert server._connect() is conn and len(calls) == 1      # reused, not reopened


@pytest.mark.parametrize("session", [
    ("AGENT", '{"roles":"TRANSFORMER,ACCOUNTADMIN","value":"ALL"}'),
    ("TRANSFORMER", '{"roles":"","value":""}'),
])
def test_refuses_a_session_that_is_not_agent_only(fake_connect, session):
    calls, state = fake_connect
    state["session"] = session
    with pytest.raises(RuntimeError, match="not read-only"):
        server._connect()
    assert state["conn"].closed and server._conn is None


def test_missing_connection_name_stops_before_connecting(fake_connect, monkeypatch):
    calls, state = fake_connect
    monkeypatch.delenv(server.CONNECTION_ENV)
    with pytest.raises(RuntimeError, match=server.CONNECTION_ENV):
        server._connect()
    assert calls == []


def test_sql_tool_docstring_states_the_timeout():
    doc = inspect.getdoc(server.run_readonly_sql)
    assert f"{T.STATEMENT_TIMEOUT_SECONDS} seconds" in doc
    assert "single SELECT or WITH" in doc


def test_connector_info_logs_are_off():
    # Its INFO lines carry the login URL (the account identifier) into Claude Code's MCP log.
    import logging
    assert logging.getLogger("snowflake.connector").getEffectiveLevel() >= logging.WARNING
