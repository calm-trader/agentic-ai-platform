"""The MCP server as a real process, and a client that lies to it."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from causeway.adapters.mcp import MAX_MESSAGE, McpServer
from causeway.adapters.session import Session, load_session
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError
from causeway.sdk.platform import Platform
from causeway.templates.general.app import build, staff

ROOT = Path(__file__).parents[1]
VERSION = "io.modelcontextprotocol/protocolVersion"
CLIENT = "io.modelcontextprotocol/clientCapabilities"
META = {VERSION: "2026-07-28", CLIENT: {}}
ORDER = {"order_id": "ORD-1001", "customer_id": "CUS-1001"}
REFUND = ORDER | {"amount": "25"}
SESSION: dict[str, Any] = {
    "id": "conversation-1",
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

    def raw(self, line: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(line + b"\n")
        self.process.stdin.flush()

    def read(self) -> dict[str, Any]:
        assert self.process.stdout is not None
        found: dict[str, Any] = json.loads(self.process.stdout.readline())
        assert found["jsonrpc"] == "2.0"
        return found

    def ask(self, method: str, params: Any = None, **meta: Any) -> dict[str, Any]:
        self.count += 1
        body = {**(params or {}), "_meta": META | meta}
        message = {"jsonrpc": "2.0", "id": self.count, "method": method, "params": body}
        self.raw(json.dumps(message).encode())
        answer = self.read()
        assert answer["id"] == self.count
        return answer

    def call(self, name: str, arguments: Any, **meta: Any) -> dict[str, Any]:
        result = self.ask("tools/call", {"name": name, "arguments": arguments}, **meta)["result"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        content: dict[str, Any] = result["structuredContent"]
        assert result["isError"] is (content["status"] == "refused")
        return content


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CAUSEWAY_TEST_FOLDER", str(tmp_path))
    return tmp_path


@pytest.fixture
def client(folder: Path) -> Iterator[Client]:
    yield from serve(folder, SESSION)


def serve(folder: Path, session: dict[str, Any]) -> Iterator[Client]:
    file = folder / "session.json"
    file.write_text(json.dumps(session))
    environment = os.environ | {"PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT / 'tests'}"}
    command = [sys.executable, "-m", "causeway.cli", "serve-mcp"]
    with (
        (folder / "server.log").open("wb") as log,
        subprocess.Popen(
            [*command, "--app", "adapters_app:platform", "--session", str(file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            env=environment,
        ) as process,
    ):
        client = Client(process)
        yield client
        assert process.stdin is not None and process.stdout is not None
        process.stdin.close()
        assert process.wait(timeout=20) == 0  # it leaves when the pipe closes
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

    assert send(1, "ping", {})["result"] == {}
    opening = {"protocolVersion": asked, "capabilities": {}, "clientInfo": {"name": "t"}}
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
    session = Session(staff("agent-1", "care_agent"), load_workload(), "customer_service")
    server = McpServer(platform, session)
    params = {"name": "refund_issue", "arguments": REFUND, "_meta": META}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
    answer = server.answer(line.encode())
    assert answer is not None and answer["error"]["message"] == "Unknown tool"
    (refused,) = [e for e in platform.store.events() if e.event_type == "policy.denied"]
    assert refused.action_id is not None
    why = platform.why(refused.action_id, reader=staff("operator", "operator"), reason="test")
    assert why == "prohibited_autonomy"


@pytest.mark.parametrize(
    ("line", "code"),
    [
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
    ],
)
def test_malformed_input_is_answered_and_the_next_message_still_works(
    client: Client, line: bytes, code: int
) -> None:
    client.raw(line)
    assert client.read()["error"]["code"] == code
    assert client.ask("tools/list")["result"]["tools"]


def test_notifications_replies_and_blank_lines_get_no_answer(client: Client) -> None:
    client.raw(b"")
    client.raw(b"   ")
    client.raw(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1}}')
    client.raw(b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"refund_issue"}}')
    client.raw(b'{"jsonrpc":"2.0","id":9,"result":{}}')
    assert client.ask("tools/list")["id"] == 1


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
        max_tool_calls=3,
    )
    server = McpServer(platform, session)

    def read() -> dict[str, Any]:
        params = {"name": "order_read", "arguments": ORDER, "_meta": META}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        out = io.BytesIO()
        server.serve(io.BytesIO(line.encode()), out)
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
    "about nobody": {"subject": "CUS-1002"},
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
    folder: Path,
) -> None:
    """The agent's host starts servers, so a start says nothing about the person."""
    signed_in = datetime.now(UTC)
    file = folder / "session.json"

    def lives(sign_in: datetime, now: datetime) -> bool:
        principal = SESSION["principal"] | {"authenticated_at": sign_in.isoformat()}
        file.write_text(json.dumps({**SESSION, "principal": principal}))
        built = reviewer(folder)
        platform = Platform.build(
            built.spec, store=built.store, signer=built.signer, clock=lambda: now
        )
        server = McpServer(platform, load_session(file))
        params = {"name": "order_read", "arguments": ORDER, "_meta": META}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        answer = server.answer(line.encode())
        assert answer is not None
        return "session has ended" not in answer["result"]["structuredContent"].get("next", "")

    assert lives(signed_in, signed_in + timedelta(minutes=1))
    assert lives(signed_in, signed_in + timedelta(minutes=59))
    for later in (timedelta(minutes=60), timedelta(days=30)):
        assert not lives(signed_in, signed_in + later)
    again = signed_in + timedelta(minutes=70)
    assert lives(again, again), "a new sign-in continues the same conversation"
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
