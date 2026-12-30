"""Only what the owner of the secret sent, only now, and one action for it."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.message import Message
from typing import Any

import pytest

from causeway.adapters.webhook import Signed, WebhookRefused, Webhooks
from causeway.errors import ApprovalRequired, ConfigurationError, ContractViolation
from guard_kit import CLERK, LEND, REFUND, Desk

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
SECRET = "whsec_" + base64.b64encode(bytes(range(32))).decode()
BODY = b'{"order": "ORD-7", "state": "paid"}'


def sign(body: bytes = BODY, *, name: str = "evt_1", at: datetime = NOW, secret: str = SECRET,
         ) -> dict[str, str]:
    seconds = str(int(at.timestamp()))
    key = base64.b64decode(secret.removeprefix("whsec_"))
    mac = hmac.new(key, f"{name}.{seconds}.".encode() + body, hashlib.sha256).digest()
    return {"Webhook-Id": name, "Webhook-Timestamp": seconds,
            "Webhook-Signature": "v1," + base64.b64encode(mac).decode()}


def hooks(*secrets: Any, **how: Any) -> Webhooks:
    return Webhooks("billing", secrets or (SECRET,), **{"clock": lambda: NOW, **how})


def test_a_signed_delivery_comes_in() -> None:
    delivery = hooks().receive(sign(), BODY)
    assert delivery.json() == {"order": "ORD-7", "state": "paid"} and delivery.id == "evt_1"
    assert "paid" not in repr(delivery) and "whsec" not in repr(hooks())
    # The published example of the open standard, so that real senders fit.
    known = Webhooks("x", ["whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"], clock=lambda: datetime(
        2021, 2, 25, 15, 2, tzinfo=UTC))
    assert known.receive({
        "webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek", "webhook-timestamp": "1614265330",
        "webhook-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
    }, b'{"test": 2432232314}').id == "msg_p5jXN8AQM9LWM0D4loKWxJek"


OTHER = "whsec_" + base64.b64encode(bytes(range(40, 72))).decode()


@pytest.mark.parametrize("headers, body", [
    (sign(), BODY.replace(b"paid", b"open")),
    (sign(secret=OTHER), BODY),
    (sign(at=NOW - timedelta(minutes=6)), BODY),
    (sign(at=NOW + timedelta(minutes=6)), BODY),
    ({**sign(), "Webhook-Id": "evt_2"}, BODY),
    ({**sign(), "webhook-id": "evt_1"}, BODY),  # the same header twice
    ({**sign(), "Webhook-Signature": ""}, BODY),
    ({**sign(), "Webhook-Signature": sign()["Webhook-Signature"].replace("v1,", "v0,")}, BODY),
    ({**sign(), "Webhook-Timestamp": "-1"}, BODY),
    ({}, BODY),
    (sign(b"x" * 1_000_001), b"x" * 1_000_001),
])
def test_everything_else_is_refused(headers: dict[str, str], body: bytes) -> None:
    with pytest.raises(WebhookRefused) as caught:
        hooks().receive(headers, body)
    assert str(caught.value) == "webhook refused" and caught.value.detail


def test_text_cannot_move_from_the_id_to_the_body() -> None:
    headers = sign(b"5.tail", name="evt.7")
    with pytest.raises(WebhookRefused):
        hooks().receive(headers, b"5.tail")


def test_a_secret_can_be_changed_without_losing_a_delivery() -> None:
    both = hooks(OTHER, SECRET)
    assert both.receive(sign(), BODY).key == both.receive(sign(secret=OTHER), BODY).key
    two = {**sign(), "Webhook-Signature": "v1,bm8= " + sign()["Webhook-Signature"]}
    assert hooks().receive(two, BODY)


@pytest.mark.parametrize("wrong", ["short", "whsec_!!", "x" * 40, b""])
def test_a_weak_secret_does_not_start(wrong: Any) -> None:
    with pytest.raises(ConfigurationError, match="24 or more random bytes"):
        hooks(wrong)


def test_a_mistake_in_the_setup_is_said() -> None:
    for wrong in dict(secrets=[]), dict(secrets=SECRET), dict(source=" "):
        with pytest.raises(ConfigurationError, match="webhook"):
            Webhooks(**{"source": "billing", "secrets": [SECRET], **wrong})  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError, match="at most an hour"):
        hooks(tolerance=timedelta(days=1))
    with pytest.raises(ContractViolation, match="raw bytes"):
        hooks().receive(sign(), json.loads(BODY))


@pytest.mark.parametrize("body", [b'{"a": 1, "a": 2}', b"[NaN]", b"[" * 100_000, b"\xff", b""])
def test_a_body_that_two_programs_could_read_differently_is_refused(body: bytes) -> None:
    delivery = hooks().receive(sign(body), body)
    with pytest.raises(WebhookRefused):
        delivery.json()


def by_mac(headers: Any, body: bytes) -> Signed:
    """A sender that signs the body only, and names the event in a header."""
    return Signed(headers.get("x-id", ""), None, body, (bytes.fromhex(headers["x-mac"]),))


PLAIN = "a-long-Secret-0123456789-from-them"


def test_a_sender_with_another_form() -> None:
    headers = {"X-Mac": hmac.new(PLAIN.encode(), BODY, hashlib.sha256).hexdigest(), "X-Id": "e-1"}
    with pytest.raises(WebhookRefused) as caught:
        hooks(PLAIN, read=by_mac).receive(headers, BODY)
    assert "tolerance=None" in caught.value.detail
    theirs = hooks(PLAIN, read=by_mac, tolerance=None)
    first = theirs.receive(headers, BODY)
    # The id is not signed, so another one makes no new event. Another body does.
    for name in "e-2", "paid", "ORD-7":
        assert theirs.receive({**headers, "X-Id": name}, BODY).key == first.key
    other = {"X-Mac": hmac.new(PLAIN.encode(), b"{}", hashlib.sha256).hexdigest()}
    assert theirs.receive(other, b"{}").key != first.key
    with pytest.raises(ConfigurationError, match="covers no body"):
        hooks(PLAIN, read=lambda h, b: replace(by_mac(h, BODY)), tolerance=None).receive(
            headers, b"something else")


def raw(headers: dict[str, str]) -> list[tuple[bytes, bytes]]:
    return [(name.lower().encode(), value.encode()) for name, value in headers.items()]


def test_headers_come_as_each_server_gives_them() -> None:
    message = Message()
    for name, value in sign().items():
        message[name] = value
    wsgi = {"HTTP_" + name.upper().replace("-", "_"): value for name, value in sign().items()}
    for headers in raw(sign()), message, {**wsgi, "wsgi.errors": object()}, list(sign().items()):
        assert hooks().receive(headers, BODY).id == "evt_1"
    with pytest.raises(WebhookRefused):
        hooks().receive([*raw(sign()), (b"HTTP_WEBHOOK_ID", b"evt_1")], BODY)


def test_a_secret_without_its_prefix_still_fits() -> None:
    bare = SECRET.removeprefix("whsec_")
    for secret in bare, bare.encode(), SECRET.encode(), bytes(range(32)):
        assert hooks(secret).receive(sign(), BODY)


def test_a_repeated_delivery_acts_once(store: Any) -> None:
    desk = Desk(store)
    first = hooks().receive(sign(), BODY)
    again = hooks().receive(sign(at=NOW + timedelta(minutes=2)), BODY)  # the sender tries again
    for delivery in first, again:
        desk.run().act("lend_tool", LEND, key=delivery.key)
    assert desk.library.did("lend_tool") == 1
    keys = {Webhooks(source, [SECRET], clock=lambda: NOW).receive(sign(name=name), BODY).key
            for source in ("billing", "shipping") for name in ("evt_1", "evt_2")}
    assert len(keys) == 4


def test_a_repeat_after_the_approval_finds_what_waited(store: Any) -> None:
    desk = Desk(store)
    delivery = hooks().receive(sign(), BODY)

    def handle() -> Any:
        run_id = desk.platform.run_id_for(delivery.key, principal=CLERK, subject="M-1001")
        return desk.run(run_id=run_id).act("refund_deposit", REFUND, key=delivery.key)

    with pytest.raises(ApprovalRequired) as pause:
        handle()
    desk.vote(pause.value.approval_id)
    assert handle().result_class.value == "success"
    assert desk.library.did("refund_deposit") == 1


def test_what_a_reader_chokes_on_is_a_refused_delivery() -> None:
    """The reader sees the body before anybody has checked a signature."""
    def by_field(headers: Any, body: bytes) -> Signed:
        return Signed(json.loads(body)["id"], None, body, ())

    for body in b"junk", b"{}", b"[]":
        with pytest.raises(WebhookRefused) as caught:
            hooks(PLAIN, read=by_field, tolerance=None).receive({}, body)
        assert "read=" in caught.value.detail and caught.value.__context__ is None


def test_a_setting_that_refuses_every_delivery_does_not_start() -> None:
    for wrong in PLAIN + "\n", SECRET + " ", (SECRET + "\n").encode():
        with pytest.raises(ConfigurationError, match="strip it"):
            hooks(wrong)
    with pytest.raises(ConfigurationError, match="at least 1"):
        hooks(max_bytes=0)
    def without_zone(headers: Any, body: bytes) -> Signed:
        return replace(by_mac(headers, body), sent_at=NOW.replace(tzinfo=None))

    mac = {"X-Mac": hmac.new(PLAIN.encode(), BODY, hashlib.sha256).hexdigest()}
    with pytest.raises(ConfigurationError, match="without a zone"):
        hooks(PLAIN, read=without_zone).receive(mac, BODY)
    with pytest.raises(ConfigurationError, match="no time zone"):
        hooks(clock=lambda: NOW.replace(tzinfo=None))
    assert Webhooks("billing", [SECRET.encode()], clock=lambda: NOW).receive(sign(), BODY)


def test_a_number_that_no_program_can_hold_is_refused() -> None:
    body = b'{"amount": 1e999}'
    with pytest.raises(WebhookRefused):
        hooks().receive(sign(body=body), body).json()


def test_many_signatures_cost_one_reading_of_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    headers = {**sign(), "Webhook-Signature": " ".join(["v1,AAAA"] * 16)}
    read, new = [], hmac.new

    def count(*args: Any) -> Any:
        read.append(args)
        return new(*args)

    monkeypatch.setattr(hmac, "new", count)
    with pytest.raises(WebhookRefused):
        hooks().receive(headers, BODY)
    assert len(read) == 1


def test_local_clock() -> None:
    from zoneinfo import ZoneInfo

    from causeway.adapters.webhook import standard

    zone = ZoneInfo("America/Los_Angeles")
    at = datetime(2026, 11, 1, 8, 59, tzinfo=UTC)

    def local(headers, body):
        signed = standard(headers, body)
        return replace(signed, sent_at=signed.sent_at.astimezone(zone))

    def clock():
        return (at + timedelta(minutes=2)).astimezone(zone)

    headers = [(k.encode(), v.encode()) for k, v in sign(at=at).items()]
    assert hooks(read=local, clock=clock).receive(headers, BODY).id == "evt_1"
    with pytest.raises(WebhookRefused):
        hooks(read=local, clock=clock).receive(sign(at=at - timedelta(minutes=60)), BODY)
