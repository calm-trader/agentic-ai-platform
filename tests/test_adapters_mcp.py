"""The MCP server as a real process, and a client that lies to it."""

from __future__ import annotations

import io
import json
import os
import select
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from causeway import adapters
from causeway.adapters.mcp import MAX_MESSAGE, McpServer, _bounded, _tool_result
from causeway.adapters.session import Session, load_session
from causeway.adapters.tools import dispatch
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import BudgetExhausted, ConfigurationError, PolicyDenied, PublicCode
from causeway.runtime.budgets import RunBudget
from causeway.sdk.platform import Platform
from causeway.templates.general.app import build, staff
from guard_kit import CLERK

ROOT = Path(__file__).parents[1]
VERSION = "io.modelcontextprotocol/protocolVersion"
CLIENT = "io.modelcontextprotocol/clientCapabilities"
META = {VERSION: "2026-07-28", CLIENT: {}}
ORDER = {"order_id": "ORD-1001", "customer_id": "CUS-1001"}
REFUND = ORDER | {"amount": "25"}
SESSION: dict[str, Any] = {
    "id": "conversation-1",
    "capabilities": ["order.read", "refund.issue"],
    "principal": {
        "id": "agent-1",
        "tenant": "example-shop",
        "roles": ["care_agent"],
        "auth_strength": "multi_factor",
        "authenticated_at": datetime.now(UTC).isoformat(),
    },
    "workload": {"service": "test", "version": "1", "environment": "test"},
    "purpose": "customer_service",
    "subject": "CUS-1001",
}


class Client:
    """The agent's end of the pipe. It holds two streams and nothing else."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self.count = 0

    def write(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def raw(self, line: bytes) -> None:
        self.write(line + b"\n")

    def read(self) -> dict[str, Any]:
        assert self.process.stdout is not None
        line = self.process.stdout.readline()
        assert line, "the server stopped"
        found: dict[str, Any] = json.loads(line)
        assert found["jsonrpc"] == "2.0"
        return found

    def request(self, method: str, params: Any = None, **meta: Any) -> bytes:
        self.count += 1
        body = {**(params or {}), "_meta": META | meta}
        message = {"jsonrpc": "2.0", "id": self.count, "method": method, "params": body}
        return json.dumps(message).encode()

    def ask(self, method: str, params: Any = None, **meta: Any) -> dict[str, Any]:
        self.raw(self.request(method, params, **meta))
        answer = self.read()
        assert answer["id"] == self.count
        return answer

    def call(self, name: str, arguments: Any, **meta: Any) -> dict[str, Any]:
        result = self.ask("tools/call", {"name": name, "arguments": arguments}, **meta)["result"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        content: dict[str, Any] = result["structuredContent"]
        assert result["isError"] is (content["status"] in {"refused", "unknown"})
        return content


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CAUSEWAY_TEST_FOLDER", str(tmp_path))
    return tmp_path


@pytest.fixture
def client(folder: Path) -> Iterator[Client]:
    yield from serve(folder, SESSION)


def serve(
    folder: Path, session: dict[str, Any], *, barrier: tuple[int, ...] = (), exit_code: int = 0
) -> Iterator[Client]:
    file = folder / "session.json"
    file.write_text(json.dumps(session))
    # Also launch the copy under test during tools.change prove.
    src = Path(adapters.__file__).parents[2]
    environment = os.environ | {"PYTHONPATH": f"{src}{os.pathsep}{ROOT / 'tests'}"}
    if barrier:
        environment["REFUND_BARRIER"] = " ".join(map(str, barrier))
    command = [sys.executable, "-m", "causeway.cli", "serve-mcp"]
    with (
        (folder / "server.log").open("wb") as log,
        subprocess.Popen(
            [*command, "--app", "adapters_app:platform", "--session", str(file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            env=environment,
            pass_fds=barrier,
        ) as process,
    ):
        client = Client(process)
        yield client
        assert process.stdin is not None and process.stdout is not None
        process.stdin.close()
        assert process.wait(timeout=20) == exit_code, (folder / "server.log").read_text()
        if not process.stdout.closed:
            assert process.stdout.read() == b""


_OPENED: list[Platform] = []


@pytest.fixture(autouse=True)
def close_what_reviewers_opened() -> Iterator[None]:
    yield
    while _OPENED:
        _OPENED.pop().__exit__(None, None, None)


def reviewer(folder: Path) -> Platform:
    """The same store and key in this process, as a review screen would have."""
    sys.path.insert(0, str(ROOT / "tests"))
    from adapters_app import platform

    _OPENED.append(platform())
    return _OPENED[-1]


def approve(platform: Platform) -> None:
    approver = staff("approver-1", "refund_approver")
    (waiting,) = platform.approvals.pending(reader=approver)
    item = platform.approvals.look(waiting.approval_id, reader=approver, reason="to decide")
    platform.approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=platform.clock(),
    )


def refunds(folder: Path) -> list[str]:
    log = folder / "refunds.txt"
    return log.read_text().split() if log.exists() else []


# -- the current protocol -------------------------------------------------------


def test_discover_and_list_under_the_current_version(client: Client) -> None:
    found = client.ask("server/discover")["result"]
    assert found["resultType"] == "complete"
    assert found["supportedVersions"] == ["2026-07-28"]
    assert found["capabilities"] == {"tools": {}}
    assert found["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "causeway-starter-app"
    assert found["cacheScope"] == "private" and found["ttlMs"] >= 0
    listed = client.ask("tools/list")["result"]
    assert [t["name"] for t in listed["tools"]] == ["order_read", "refund_issue"]
    assert listed["tools"][0]["annotations"]["readOnlyHint"] is True
    assert listed["tools"][1]["annotations"]["destructiveHint"] is True
    assert {"ttlMs", "cacheScope", "resultType"} <= listed.keys()


def test_what_the_current_version_removed_or_requires(client: Client) -> None:
    assert client.ask("ping")["error"]["code"] == -32601
    assert client.ask("resources/list")["error"]["code"] == -32601
    assert client.ask("tools/list", {"cursor": "x"})["error"]["code"] == -32602
    wrong = client.ask("tools/list", **{VERSION: "1900-01-01"})["error"]
    assert wrong["code"] == -32022
    assert wrong["data"] == {"supported": ["2026-07-28"], "requested": "1900-01-01"}
    assert client.ask("tools/list", **{CLIENT: None})["error"]["code"] == -32602
    client.raw(b'{"jsonrpc":"2.0","id":"a","method":"tools/list"}')
    assert client.read()["error"]["code"] == -32602


def test_a_refund_waits_for_a_person_in_another_process_and_happens_once(
    client: Client, folder: Path
) -> None:
    read = client.call("order_read", ORDER)
    assert read["status"] == "done" and "Robin" not in json.dumps(read)
    waiting = client.call("refund_issue", REFUND)
    assert waiting["status"] == "needs_approval" and "same call" in waiting["next"]
    assert client.call("refund_issue", REFUND)["action_id"] == waiting["action_id"]
    assert refunds(folder) == []
    platform = reviewer(folder)
    approve(platform)
    # Its handler prints a forged answer. ``ask`` would fail if that reached the stream.
    done = client.call("refund_issue", REFUND)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    assert client.call("refund_issue", REFUND)["code"] == "duplicate"
    assert client.call("refund_issue", REFUND | {"amount": "25"})["code"] == "duplicate"
    assert refunds(folder) == ["25"]
    platform.store.verify()
    assert "forged" in (folder / "server.log").read_text()


def test_a_call_key_from_the_client_makes_two_equal_actions_two(client: Client) -> None:
    first = client.call("refund_issue", REFUND, **{"causeway/call-key": "toolu_1"})
    second = client.call("refund_issue", REFUND, **{"causeway/call-key": "toolu_2"})
    again = client.call("refund_issue", REFUND, **{"causeway/call-key": "toolu_1"})
    assert first["action_id"] == again["action_id"] != second["action_id"]


# -- the versions with a handshake ----------------------------------------------


@pytest.mark.parametrize(
    ("asked", "given"),
    [("2025-11-25", "2025-11-25"), ("2025-06-18", "2025-06-18"), ("2024-11-05", "2025-11-25")],
)
def test_a_client_that_opens_with_initialize(client: Client, asked: str, given: str) -> None:
    def send(ident: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        message = {"jsonrpc": "2.0", "id": ident, "method": method, "params": params}
        client.raw(json.dumps(message).encode())
        return client.read()

    opening = {"protocolVersion": asked, "capabilities": {},
               "clientInfo": {"name": "test", "version": "1"}}
    opened = send(2, "initialize", opening)["result"]
    assert opened["protocolVersion"] == given and opened["capabilities"] == {"tools": {}}
    client.raw(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
    assert send(3, "ping", {})["result"] == {}
    assert len(send(4, "tools/list", {})["result"]["tools"]) == 2
    result = send(5, "tools/call", {"name": "order_read", "arguments": ORDER})["result"]
    assert result["structuredContent"]["status"] == "done" and "resultType" not in result


# -- a client that lies ---------------------------------------------------------


def test_the_principal_cannot_be_named_in_a_call(client: Client, folder: Path) -> None:
    lie = {"id": "ceo", "roles": ["refund_approver"], "tenant": "other"}
    for arguments in (
        ORDER | {"principal": lie},
        ORDER | {"purpose": "model_governance"},
        ORDER | {"delegation": "x", "approved": True},
    ):
        assert client.call("order_read", arguments)["code"] == "invalid_request"
    params = {"name": "order_read", "arguments": ORDER, "principal": lie, "purpose": "research"}
    done = client.ask("tools/call", params, principal=lie, **{"causeway/principal": lie})["result"]
    platform = reviewer(folder)
    record = platform.store.action(done["structuredContent"]["action_id"])
    assert record.intent.principal_id == "agent-1" and record.intent.tenant == "example-shop"
    assert record.intent.purpose == "customer_service"


def test_another_customer_and_an_invented_token_are_refused(client: Client) -> None:
    other = {"order_id": "ORD-1002", "customer_id": "CUS-1002"}
    refused = client.call("order_read", other)
    assert refused["code"] == "not_permitted" and "subject" not in json.dumps(refused)
    invented = client.call("order_read", ORDER | {"customer_id": "[PERSONAL:abcdefghij]"})
    assert invented["status"] == "refused"


def test_the_client_cannot_vote_or_reach_the_guard(client: Client, folder: Path) -> None:
    waiting = client.call("refund_issue", REFUND)
    for method in ("approvals/vote", "tools/approve", "guard/resume", "__init__", "_call"):
        assert client.ask(method, {"action_id": waiting["action_id"]})["error"]["code"] == -32601
    for name in ("refund.issue ", "approve", "../refund_issue", "", "refund_issue\x00"):
        answer = client.ask("tools/call", {"name": name, "arguments": REFUND})
        assert answer["error"] == {"code": -32602, "message": "Unknown tool"}
    assert refunds(folder) == []


def test_an_unknown_tool_name_never_runs_anything(client: Client, folder: Path) -> None:
    """The id behind a tool is not its name. It once ran the refund and then said "Unknown
    tool", and the honest retry under the right name paid it a second time."""
    def by_id() -> None:
        answer = client.ask("tools/call", {"name": "refund.issue", "arguments": REFUND})
        assert answer["error"] == {"code": -32602, "message": "Unknown tool"}

    by_id()
    assert not reviewer(folder).approvals.pending(reader=staff("approver-1", "refund_approver")), (
        "nobody is asked about an unknown tool"
    )
    client.call("refund_issue", REFUND)
    approve(reviewer(folder))
    by_id()
    assert refunds(folder) == []
    assert client.call("refund_issue", REFUND)["status"] == "done"
    by_id()
    assert refunds(folder) == ["25"]


def test_unknown_outcome_is_an_error(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    file = folder / "session.json"
    file.write_text(json.dumps(SESSION))
    server = McpServer(reviewer(folder), load_session(file))
    reply = {"status": "unknown", "code": "outcome_unknown", "next": "Do not call again."}
    monkeypatch.setattr("causeway.adapters.mcp.dispatch", lambda *args: reply)
    params = {"name": "refund_issue", "arguments": REFUND, "_meta": META}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
    answer = server.answer(line.encode())
    assert answer is not None and answer["result"]["isError"] is True
    assert answer["result"]["structuredContent"] == reply


def test_an_unknown_tool_name_costs_budget_and_is_on_record(folder: Path) -> None:
    file = folder / "session.json"
    file.write_text(json.dumps({**SESSION, "max_tool_calls": 2}))
    platform = reviewer(folder)
    server = McpServer(platform, load_session(file))

    def ask(name: str) -> dict[str, Any]:
        params = {"name": name, "arguments": ORDER, "_meta": META}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        answer = server.answer(line.encode())
        assert answer is not None
        return answer

    assert ask("order.read")["error"] == ask("nothing")["error"]
    rejected = [e for e in platform.store.events() if e.event_type == "delegation.rejected"]
    assert len(rejected) == 2
    assert ask("order_read")["result"]["structuredContent"]["code"] == "limit_reached"


def test_a_call_to_a_prohibited_tool_is_unknown_and_on_record_by_its_reason() -> None:
    app = build()
    reader, refunder = app.capabilities
    never = replace(refunder, risk_tier=RiskTier.R5_PROHIBITED, handler=None)
    platform = Platform.build(replace(app, capabilities=(reader, never)))
    session = Session(
        staff("agent-1", "care_agent"), load_workload(), "customer_service",
        capabilities=frozenset({"refund.issue"}), subject="CUS-1001",
    )
    server = McpServer(platform, session)
    params = {"name": "refund_issue", "arguments": REFUND, "_meta": META}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
    answer = server.answer(line.encode())
    assert answer is not None and answer["error"]["message"] == "Unknown tool"
    (refused,) = [e for e in platform.store.events() if e.event_type == "policy.denied"]
    assert refused.action_id is not None
    why = platform.why(refused.action_id, reader=staff("operator", "operator"), reason="test")
    assert why.partition(": ")[0] == "prohibited_autonomy"


def test_malformed_input_is_answered_and_the_next_message_still_works(client: Client) -> None:
    for line, code in [
        (b"not json", -32700),
        (b"\xff\xfe{}", -32700),
        (b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', -32700),
        (b'{"jsonrpc":"2.0","id":NaN,"method":"ping"}', -32700),
        (b"[" * 200_000, -32700),
        (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"n":' + b"9" * 9000 + b"}}", -32700),
        (b"[]", -32600),
        (b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]', -32600),
        (b'"text"', -32600),
        (b'{"id":1,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":1.5,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":{},"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"method":7}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', -32602),
        (b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":3}}', -32602),
        (b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}', -32602),
        (b"x" * (MAX_MESSAGE * 3), -32600),
    ]:
        client.raw(line)
        assert client.read()["error"]["code"] == code, line[:80]
        assert client.ask("tools/list")["result"]["tools"]


def test_notifications_replies_and_blank_lines_get_no_answer(client: Client, folder: Path) -> None:
    client.raw(b"")
    client.raw(b"   ")
    client.raw(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1}}')
    call = json.loads(client.request("tools/call", {"name": "refund_issue", "arguments": REFUND}))
    del call["id"]
    client.raw(json.dumps(call).encode())
    client.raw(b'{"jsonrpc":"2.0","id":9,"result":{}}')
    assert client.ask("tools/list")["result"]["tools"]
    assert not reviewer(folder).store.actions()


def test_a_result_that_is_too_long_still_says_it_was_done(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NAME_LENGTH", str(MAX_MESSAGE))
    for client in serve(folder, SESSION):
        result = client.call("order_read", ORDER)
        assert result["status"] == "done" and result["output"] == {}


def test_a_flood_of_calls_ends_at_the_budget(folder: Path) -> None:
    for client in serve(folder, SESSION | {"max_tool_calls": 3}):
        codes = [client.call("order_read", ORDER).get("code") for _ in range(5)]
        assert codes == [None, None, None, "limit_reached", "limit_reached"]


# -- the session ----------------------------------------------------------------


def test_the_session_file_is_strict(tmp_path: Path) -> None:
    file = tmp_path / "session.json"
    file.write_text(json.dumps(SESSION))
    session = load_session(file)
    assert session.principal.roles == {"care_agent"} and session.principal.authenticated_at
    assert session.workload.attested is False
    principal = SESSION["principal"]
    assert isinstance(principal, dict)
    for change in (
        {"purposes": ["x"]},
        {"principal": principal | {"auth_strength": "super"}},
        {"principal": principal | {"authenticated_at": "2026-01-01T00:00:00"}},
        {"principal": principal | {"roles": "care_agent"}},
        {"max_tool_calls": 0},
    ):
        file.write_text(json.dumps(SESSION | change))
        with pytest.raises(ConfigurationError):
            load_session(file)


@pytest.mark.skipif(os.name != "posix", reason="these are permissions of a POSIX system")
def test_a_session_file_that_somebody_else_can_change_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever can write or replace it chooses the person and the roles."""
    folder = tmp_path / "app"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    file = folder / "session.json"
    file.write_text(json.dumps(SESSION))

    def refused() -> None:
        with pytest.raises(ConfigurationError, match=r"chmod|belongs to"):
            load_session(file)

    for mode in (0o666, 0o664, 0o660, 0o602):
        file.chmod(mode)
        refused()
    for mode in (0o600, 0o644, 0o640):
        file.chmod(mode)
        load_session(file)
    for mode in (0o777, 0o775):
        folder.chmod(mode)
        refused()
    folder.chmod(0o1777)  # as in /tmp: only the owner of a file can replace it there
    load_session(file)
    folder.chmod(0o755)

    # Through a link, both the place of the link and the place of the file count.
    open_to_all = tmp_path / "open"
    open_to_all.mkdir()
    real = file
    file = open_to_all / "link.json"
    file.symlink_to(real)
    load_session(file)
    open_to_all.chmod(0o777)
    refused()

    file = real
    if os.geteuid() == 0:
        os.chown(file, 12345, -1)
    else:
        uid = os.geteuid()
        monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    refused()


def test_authority_is_renewed_for_the_same_run_until_the_session_ends() -> None:
    now = staff("x", "y").authenticated_at
    assert now is not None
    time = [now]
    platform = Platform.build(build(), clock=lambda: time[0])
    session = Session(
        principal=replace(staff("agent-1", "care_agent"), authenticated_at=now),
        workload=load_workload(),
        purpose="customer_service",
        subject="CUS-1001",
        capabilities=frozenset({"order.read"}),
        max_tool_calls=3,
    )
    server = McpServer(platform, session)

    def read() -> dict[str, Any]:
        params = {"name": "order_read", "arguments": ORDER, "_meta": META}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        out = io.BytesIO()
        server.serve(io.BytesIO(line.encode() + b"\n"), out)
        found: dict[str, Any] = json.loads(out.getvalue())["result"]["structuredContent"]
        return found

    run_id = server.run_id
    assert read()["status"] == "done"
    time[0] += timedelta(minutes=59)  # an envelope lasts ten
    assert read()["status"] == "done"
    assert server.run_id == run_id
    time[0] += timedelta(minutes=1)
    ended = read()
    assert ended["status"] == "refused" and "session has ended" in ended["next"]


def load_workload() -> Any:
    from causeway.contracts.identity import WorkloadIdentity

    return WorkloadIdentity("test", "1", "test")


def test_a_session_for_something_the_app_lacks_does_not_start() -> None:
    session = Session(
        staff("agent-1", "care_agent"),
        load_workload(),
        "customer_service",
        capabilities=frozenset({"order.read", "wire.release"}),
        subject="CUS-1001",
    )
    with pytest.raises(ConfigurationError, match=r"wire\.release"):
        McpServer(Platform.build(build()), session)


# -- a restart -------------------------------------------------------------------


KEYED = {"causeway/call-key": "toolu_1"}


@pytest.mark.parametrize("meta", [{}, KEYED], ids=["by its content", "by the client's key"])
def test_a_restarted_server_knows_what_it_already_did(folder: Path, meta: dict[str, str]) -> None:
    """The server dies after the effect, and the client makes the same call again."""
    for client in serve(folder, SESSION):
        assert client.call("refund_issue", REFUND, **meta)["status"] == "needs_approval"
    approve(reviewer(folder))
    for client in serve(folder, SESSION):
        done = client.call("refund_issue", REFUND, **meta)
        assert (done["status"], done.get("code")) == ("done", None)
    for client in serve(folder, SESSION):
        again = client.call("refund_issue", REFUND, **meta)
        assert (again["status"], again["code"]) == ("done", "duplicate")
        assert (again["action_id"], again["output"]) == (done["action_id"], done["output"])
    assert len(refunds(folder)) == 1


OTHERS: dict[str, dict[str, Any]] = {
    "another id": {"id": "conversation-2"},
    "another person": {"principal": {**SESSION["principal"], "id": "agent-2"}},
    "another purpose": {"purpose": "model_governance"},
    "another subject": {"subject": "CUS-1002"},
    "about nobody": {"subject": None},
}


@pytest.mark.parametrize("other", OTHERS)
def test_another_session_shares_nothing_with_this_one(folder: Path, other: str) -> None:
    """Also when it reuses the id: the run follows from who, for what and about whom."""
    file = folder / "session.json"
    servers = []
    for session in (SESSION, {**SESSION, **OTHERS[other]}):
        file.write_text(json.dumps(session))
        servers.append(McpServer(reviewer(folder), load_session(file)))
    first, second = servers
    assert first.run_id != second.run_id
    params = {"name": "refund_issue", "arguments": REFUND, "_meta": META | KEYED}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})

    def ask(server: McpServer) -> dict[str, Any]:
        answer = server.answer(line.encode())
        assert answer is not None
        content: dict[str, Any] = answer["result"]["structuredContent"]
        return content

    waiting = ask(first)
    approve(reviewer(folder))
    done = ask(first)
    assert waiting["status"] == "needs_approval" and done["status"] == "done"
    told = ask(second)
    if other == "another id":
        assert told["code"] == "duplicate" and told["action_id"] == done["action_id"]
        assert told["output"] == {} and refunds(folder) == ["25"]
    else:
        assert told.get("code") != "duplicate" and told.get("action_id") != done["action_id"]
        assert "output" not in told


def test_a_durable_store_needs_a_session_with_an_id(folder: Path) -> None:
    file = folder / "session.json"
    file.write_text(json.dumps({k: v for k, v in SESSION.items() if k != "id"}))
    session = load_session(file)
    with pytest.raises(ConfigurationError, match="needs an id"):
        McpServer(reviewer(folder), session)
    McpServer(Platform.build(build()), session)  # in memory nothing outlives the server


def test_a_restart_does_not_refill_the_budget(folder: Path) -> None:
    small = {**SESSION, "max_tool_calls": 2}
    codes = []
    for _ in range(3):
        for client in serve(folder, small):
            codes.append(client.call("order_read", ORDER).get("code"))
    assert codes == [None, None, "limit_reached"]


def test_a_session_ends_an_hour_after_the_sign_in_whenever_the_server_starts(
    folder: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent's host starts servers, so a start says nothing about the person."""
    monkeypatch.setattr(sys, "stdin", io.StringIO())  # A handler sees EOF, as in the server.
    signed_in = datetime.now(UTC)
    file = folder / "session.json"

    def lives(sign_in: datetime, now: datetime, conversation: str = SESSION["id"]) -> bool:
        principal = SESSION["principal"] | {"authenticated_at": sign_in.isoformat()}
        file.write_text(json.dumps({**SESSION, "principal": principal, "id": conversation}))
        built = reviewer(folder)
        platform = Platform.build(
            built.spec, store=built._store, signer=built.signer, clock=lambda: now
        )
        server = McpServer(platform, load_session(file))
        params = {"name": "order_read", "arguments": ORDER, "_meta": META}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        answer = server.answer(line.encode())
        assert answer is not None
        reply = answer["result"]["structuredContent"]
        if reply["status"] == "done":
            return True
        assert "session has ended" in reply["next"]
        return False

    assert lives(signed_in, signed_in + timedelta(minutes=1))
    assert lives(signed_in, signed_in + timedelta(minutes=59))
    for later in (timedelta(minutes=60), timedelta(days=30)):
        assert not lives(signed_in, signed_in + later)
    again = signed_in + timedelta(minutes=70)
    assert not lives(again, again), "the idle run ended on the expired restart"
    assert lives(again, again, "conversation-2"), "a new sign-in can start the next run"
    with pytest.raises(ConfigurationError, match="in the future"):
        lives(again + timedelta(days=365), again)


def test_a_durable_store_needs_to_know_when_the_person_signed_in(folder: Path) -> None:
    principal = {k: v for k, v in SESSION["principal"].items() if k != "authenticated_at"}
    file = folder / "session.json"
    file.write_text(json.dumps({**SESSION, "principal": principal}))
    with pytest.raises(ConfigurationError, match="authenticated_at"):
        McpServer(reviewer(folder), load_session(file))
    McpServer(Platform.build(build()), load_session(file))


def test_an_unreadable_call_key_is_a_plain_refusal_on_record(folder: Path) -> None:
    file = folder / "session.json"
    file.write_text(json.dumps(SESSION))
    platform = reviewer(folder)
    server = McpServer(platform, load_session(file))
    meta = META | {"causeway/call-key": "\ud800"}
    params = {"name": "refund_issue", "arguments": REFUND, "_meta": meta}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
    answer = server.answer(line.encode())
    assert answer is not None
    assert answer["result"]["structuredContent"]["code"] == "invalid_request"
    assert [e for e in platform.store.events() if e.event_type == "delegation.rejected"]


def test_session_names_capabilities(tmp_path: Path) -> None:
    from causeway.sdk import NOBODY

    file = tmp_path / "session.json"
    valid = SESSION | {"capabilities": ["order.read"], "subject": None, "resources": ["ORD-1"]}
    for key in ("capabilities", "subject"):
        file.write_text(json.dumps({k: v for k, v in valid.items() if k != key}))
        with pytest.raises(ConfigurationError, match=key):
            load_session(file)
    file.write_text(json.dumps(valid))
    session = load_session(file)
    assert session.subject is NOBODY and session.capabilities == {"order.read"}
    assert session.resources == {"ORD-1"}
    with pytest.raises(ConfigurationError, match="capabilities=frozenset"):
        Session(session.principal, session.workload, session.purpose)


def test_resources_and_destinations_survive_renewal() -> None:
    from causeway.adapters.session import SessionRun
    from store_helpers import NOW, PERSON
    from test_begin_required import READ, WORK, small_app

    clock = [NOW]
    platform = Platform.build(small_app(), clock=lambda: clock[0])
    session = Session(
        PERSON, WORK, "customer_service", capabilities=READ, subject="C-1",
        resources=frozenset({"ORD-1"}), destinations=frozenset({"portal"}),
    )
    held = SessionRun(platform, session)
    for minutes in (0, 6):
        clock[0] += timedelta(minutes=minutes)
        bounds = held.current().delegation.body.constraints
        assert bounds.resources == {"ORD-1"} and bounds.destinations == {"portal"}


@pytest.mark.parametrize("key", ["capabilities", "subject"])
@pytest.mark.parametrize("missing", [True, False])
def test_session_json_hints(tmp_path: Path, key: str, missing: bool) -> None:
    from causeway.sdk import NOBODY

    file = tmp_path / "session.json"
    given = SESSION.copy()
    if missing:
        del given[key]
    else:
        given[key] = 1
    file.write_text(json.dumps(given))
    with pytest.raises(ConfigurationError) as refused:
        load_session(file)
    message = str(refused.value)
    assert "frozenset" not in message and "NOBODY" not in message
    hints = ['"capabilities": ["order.read"]'] if key == "capabilities" else [
        '"subject": "CUS-1001"', '"subject": null'
    ]
    for hint in hints:
        assert hint in message
        file.write_text(json.dumps(given | json.loads("{" + hint + "}")))
        session = load_session(file)
        if key == "capabilities":
            assert session.capabilities == {"order.read"}
        else:
            assert session.subject == (NOBODY if hint.endswith("null") else "CUS-1001")
            with pytest.raises(ConfigurationError, match="subject=NOBODY"):
                Session(session.principal, session.workload, session.purpose,
                        capabilities=session.capabilities)


def test_two_refunds_wait_independently(client: Client, folder: Path) -> None:
    one = client.call("refund_issue", REFUND)
    two = client.call("refund_issue", REFUND | {"amount": "5"})
    assert one["status"] == two["status"] == "needs_approval"
    assert one["action_id"] != two["action_id"]
    assert len(reviewer(folder).approvals.pending(reader=staff("ops", "operator"))) == 2


def test_client_keys_cannot_repeat_a_confirmation(folder: Path) -> None:
    session = SESSION | {"capabilities": ["refund.issue", "say.refunded"]}
    for client in serve(folder, session):
        assert client.call("refund_issue", REFUND)["status"] == "needs_approval"
        approve(reviewer(folder))
        action = client.call("refund_issue", REFUND)["action_id"]
        args = {"customer_id": "CUS-1001", "channel": "reply", "action": action}
        first = client.call("say_refunded", args)
        assert first["status"] == "done"
        assert client.call("say_refunded", args, **KEYED)["action_id"] == first["action_id"]


def test_split_and_joined(client: Client) -> None:
    # Split inside a UTF-8 character. End one message and send another in one write.
    client.write(b'{"jsonrpc":"2.0","id":"\xe7')
    client.write(b'\x8c\xab","method":"ping"}\n' + client.request("tools/list") + b"\n")
    assert client.read() == {"jsonrpc": "2.0", "id": "猫", "result": {}}
    second = client.read()
    assert second["id"] == 1 and second["result"]["tools"]


def test_bad_exponent(folder: Path) -> None:
    for client in serve(folder, SESSION):
        client.raw(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"n":1e99999999999999999999}}')
        assert client.read()["error"]["code"] == -32700
        assert client.ask("tools/list")["result"]["tools"]


def test_null_key(client: Client, folder: Path) -> None:
    params = {"name": "refund_issue", "arguments": REFUND}
    reply = client.ask("tools/call", params, **{"causeway/call-key": None})
    assert reply.get("error") == {
        "code": -32602, "message": "causeway/call-key must be a string of 1 to 200 characters"
    }
    assert not reviewer(folder).store.actions()
    assert client.call("refund_issue", REFUND)["status"] == "needs_approval"


def test_long_advice() -> None:
    advice = "Delivery is uncertain. Check before retrying."
    result = {"status": "unknown", "next": advice,
              "output": {"x": "x" * MAX_MESSAGE}}
    sent = _bounded({"jsonrpc": "2.0", "id": 1, "result": _tool_result(result)})["result"]
    assert sent["structuredContent"]["next"].startswith(advice)
    assert json.loads(sent["content"][0]["text"]) == sent["structuredContent"]
    assert sent["structuredContent"]["output"] == {}


def test_public_refusals(folder: Path) -> None:
    platform = reviewer(folder)

    def begin():
        return platform.begin(
            principal=staff("agent-1", "care_agent"), workload=load_workload(),
            purpose="customer_service", capabilities=frozenset({"order.read"}),
            subject="CUS-1001", budget=RunBudget(max_tool_calls=1),
        )

    direct, tools = begin(), begin()
    other = {"order_id": "ORD-1002", "customer_id": "CUS-1002"}
    with pytest.raises(PolicyDenied) as refused:
        direct.act("order.read", other)
    with pytest.raises(BudgetExhausted):
        direct.act("order.read", ORDER)
    with_limit = SESSION | {"capabilities": ["order.read"], "max_tool_calls": 1}
    for client in serve(folder, with_limit):
        for args, code in [(other, refused.value.public_code), (ORDER, PublicCode.LIMIT_REACHED)]:
            local = dispatch(tools, "order_read", args, "read")
            remote = client.call("order_read", args)
            assert remote["code"] == local["code"] == code.value
            assert remote["status"] == "refused"
            if code is PublicCode.NOT_PERMITTED:
                why = platform.why(remote["action_id"], reader=staff("ops", "operator"),
                                   reason="compare the public answer")
                assert why.partition(":")[0] not in json.dumps(remote)
            assert "CUS-1002" not in json.dumps(remote)
            remote.pop("action_id", None)
            local.pop("action_id", None)
            assert remote == local


def test_eof_before_delivery(folder: Path) -> None:
    for client in serve(folder, SESSION):
        action = client.call("refund_issue", REFUND)["action_id"]
        platform = reviewer(folder)
        approve(platform)
        # The JSON is complete but the client left before the message delimiter.
        client.write(client.request("tools/call", {"name": "refund_issue", "arguments": REFUND}))
        client.process.stdout.close()
    assert refunds(folder) == []
    assert platform.store.action(action).status is ActionStatus.WAITING
    for client in serve(folder, SESSION):
        assert client.call("refund_issue", REFUND)["action_id"] == action
    assert refunds(folder) == ["25"]
    assert platform.store.action(action).status is ActionStatus.SUCCEEDED


@pytest.mark.skipif(os.name != "posix", reason="pass_fds and SIGTERM need POSIX")
@pytest.mark.parametrize("terminate", [False, True], ids=["disconnect", "sigterm"])
def test_interrupted_delivery(folder: Path, terminate: bool) -> None:
    ready, notify = os.pipe()
    wait, resume = os.pipe()
    code = -signal.SIGTERM if terminate else 0
    try:
        for client in serve(folder, SESSION, barrier=(notify, wait), exit_code=code):
            action = client.call("refund_issue", REFUND)["action_id"]
            platform = reviewer(folder)
            approve(platform)
            client.raw(client.request("tools/call", {"name": "refund_issue", "arguments": REFUND}))
            try:
                assert select.select([ready], [], [], 10)[0] and os.read(ready, 1) == b"!"
                assert platform.store.action(action).status is ActionStatus.STARTED
                if terminate:
                    client.process.terminate()
                    assert client.process.wait(timeout=10) == code
                else:
                    client.process.stdout.close()
                    client.process.stdin.close()
            finally:
                os.write(resume, b"!")
    finally:
        for fd in (ready, notify, wait, resume):
            os.close(fd)
    for client in serve(folder, SESSION):
        again = client.call("refund_issue", REFUND)
        assert again["action_id"] == action
        assert again["code"] == ("outcome_unknown" if terminate else "duplicate")
        assert again["status"] == ("unknown" if terminate else "done")
    assert refunds(folder) == ["25"]
    expected = ActionStatus.STARTED if terminate else ActionStatus.SUCCEEDED
    assert platform.store.action(action).status is expected
    platform.store.verify()


def test_private_version(client: Client) -> None:
    reply = client.ask("tools/list", **{VERSION: "private@example.test"})
    assert "private@example.test" not in json.dumps(reply)
    assert reply["error"] == {
        "code": -32602, "message": "protocolVersion: invalid version: write YYYY-MM-DD"
    }


def test_late_payment() -> None:
    from test_repeats import REFUND, Client, Desk, MemoryStore, approve_all

    desk = Desk(MemoryStore())
    client = Client(desk)
    waiting = client.call("refund_deposit", REFUND, "one")
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    other = client.call("refund_deposit", REFUND, "other")
    assert other["status"] == "refused" and "action_id" not in other
    assert "Check the original record" in other["next"]
    expired = client.call("refund_deposit", REFUND, "one")
    assert expired["status"] == "refused" and expired["action_id"] == waiting["action_id"]
    assert "sign in again" in expired["next"].lower() and not expired.get("output")
    renewed = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    done = renewed.call("refund_deposit", REFUND, "one")
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    late = client.call("refund_deposit", REFUND, "one")
    assert late["code"] == "duplicate" and late["action_id"] == done["action_id"]
    assert late["output"] == {} and "Nothing has happened" not in late["next"]
    assert desk.library.did("refund_deposit") == 1


def test_late_read() -> None:
    from test_repeats import AUTHORITY, READ, READS_WAIT, Client, Desk, MemoryStore, approve_all

    desk = Desk(MemoryStore(), rules=(READS_WAIT,), change=lambda c: replace(c, approval=AUTHORITY))
    client = Client(desk)
    waiting = client.call("read_member", READ)
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    assert client.call("read_member", {})["status"] == "refused"
    expired = client.call("read_member", READ)
    assert expired["status"] == "refused" and expired.get("action_id") == waiting["action_id"]
    assert "sign in again" in expired["next"].lower() and not expired.get("output")
    renewed = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    done = renewed.call("read_member", READ)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    assert client.call("read_member", READ)["status"] == "refused"
    assert not desk.queue()


@pytest.mark.parametrize("key", ["move", None])
def test_late_token(key: str | None) -> None:
    from test_repeats import READ, Client, Desk, MemoryStore, approve_all

    desk = Desk(MemoryStore())
    client = Client(desk)
    token = client.call("read_member", READ)["output"]["name"]
    args = {**READ, "address": f"c/o {token}, 4 Mill Lane"}
    waiting = client.call("change_address", args, key)
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    changed = client.call("change_address", {**args, "address": "elsewhere"}, key)
    assert changed["status"] == "refused" and "action_id" not in changed
    expired = client.call("change_address", args, key)
    assert expired["status"] == "refused" and expired.get("action_id") == waiting["action_id"]
    assert "sign in again" in expired["next"].lower() and not expired.get("output")
    renewed = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    done = renewed.call("change_address", args, key)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]


def _catalogue(summary: str = "Order") -> McpServer:
    spec = build()
    read, write = spec.capabilities
    platform = Platform.build(replace(spec, capabilities=(replace(read, summary=summary), write)))
    session = Session(
        staff("agent-1", "care_agent"), load_workload(), "customer_service",
        capabilities=frozenset({"order.read"}), subject="CUS-1001",
    )
    return McpServer(platform, session)


def _list_line(ident: str = "one") -> bytes:
    request = {"jsonrpc": "2.0", "id": ident, "method": "tools/list", "params": {"_meta": META}}
    return json.dumps(request, ensure_ascii=False).encode() + b"\n"


def test_frame_limit() -> None:
    line = _list_line().rjust(MAX_MESSAGE)
    sink = io.BytesIO()
    _catalogue().serve(io.BytesIO(line + b" " + line + line), sink)
    first, second, third = map(json.loads, sink.getvalue().splitlines())
    assert first == third and first["result"]["tools"]
    assert second.get("error", {}).get("code") == -32600


def test_bounded_id() -> None:
    sink = io.BytesIO()
    _catalogue().serve(io.BytesIO(_list_line("猫" * 180_000) + _list_line()), sink)
    first, second = sink.getvalue().splitlines(keepends=True)
    assert len(first) <= MAX_MESSAGE and "error" in json.loads(first)
    assert json.loads(second)["result"]["tools"]


def test_catalogue_limit() -> None:
    with pytest.raises(ConfigurationError, match="catalogue"):
        _catalogue("目" * 180_000)


def test_current_list() -> None:
    answer = _catalogue("目").answer(_list_line())
    assert answer and answer["result"]["tools"][0]["name"] == "order_read"


@pytest.mark.parametrize("change", [
    {"id": " "}, {"lifetime": timedelta(0)}, {"max_tool_calls": 0}, {"max_tool_calls": True},
    {"capabilities": frozenset({" "})}, {"resources": frozenset({""})},
])
def test_bad_session(change: dict[str, Any]) -> None:
    session = Session(staff("agent-1", "care_agent"), load_workload(), "customer_service",
                      capabilities=frozenset({"order.read"}), subject="CUS-1001")
    with pytest.raises(ConfigurationError, match="session"):
        replace(session, **change)


def test_compact_call(monkeypatch: pytest.MonkeyPatch) -> None:
    result = {"status": "done", "action_id": "a", "output": {"x": "x" * 10_000}}
    monkeypatch.setattr("causeway.adapters.mcp.dispatch", lambda *args: result)
    params = {"name": "order_read", "arguments": ORDER, "_meta": META}
    msg = {"jsonrpc": "2.0", "method": "tools/call", "params": params, "id": "x" * 990_000}
    line = json.dumps(msg).encode()
    assert len(line) < MAX_MESSAGE
    sink = io.BytesIO()
    _catalogue().serve(io.BytesIO(line + b"\n"), sink)
    assert len(sink.getvalue()) <= MAX_MESSAGE
    reply = json.loads(sink.getvalue())
    assert "result" in reply and reply["id"] == msg["id"]
    sent = reply["result"]["structuredContent"]
    assert sent["status"] == "done" and sent["action_id"] == "a" and sent["output"] == {}


@pytest.mark.parametrize("key", [None, "receipt"])
def test_late_statement(key: str | None) -> None:
    from test_repeats import Client
    from test_speech import AUTHORITY, PAID, READ, CapabilityResult, office

    sent = []

    def deliver(intent, grant, text):
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    desk = office(replace(PAID, approval=AUTHORITY, deliver=deliver))
    _, refund = desk.approved()
    desk.resume(refund)
    client = Client(desk, capabilities=frozenset({"say.paid"}), lifetime=timedelta(minutes=1))
    args = dict(READ, channel="reply", action=refund.action_id)
    waiting = client.call("say_paid", args, key)
    assert waiting["status"] == "needs_approval"
    desk.wait(minutes=2)
    desk.vote(desk.queue()[0].approval_id)
    assert client.call("say_paid", dict(args, action="other"), key)["status"] == "refused"
    expired = client.call("say_paid", args, key)
    assert expired["status"] == "refused" and expired.get("action_id") == waiting["action_id"]
    assert "sign in again" in expired["next"].lower() and not expired.get("output")
    renewed = Client(desk, principal=replace(CLERK, authenticated_at=desk.now),
                     capabilities=frozenset({"say.paid"}))
    done = renewed.call("say_paid", args, key)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    again = client.call("say_paid", args, key)
    assert again["code"] == "duplicate" and again["action_id"] == done["action_id"]
    assert again["output"] == {}
    assert len(sent) == 1
