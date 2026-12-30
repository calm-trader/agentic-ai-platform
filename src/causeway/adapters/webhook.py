"""Take in a signed webhook, and refuse every other one.

A signature shows who sent a message. It does not show that the message is right, still
true, or safe for a model to read. So a delivery is a hint to look something up, and not a
fact: ask the other system for the record before money moves.

The default form is the open one called Standard Webhooks: the headers ``webhook-id``,
``webhook-timestamp`` and ``webhook-signature``, with HMAC-SHA256 over id, time and body.
For another form, give ``read``: a function that finds the same parts elsewhere. The
comparison and the time window are the same for every form.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import chain
from typing import Any, Final, Never

from ..authority.signer import mac_matches
from ..canonical import digest, utc
from ..errors import CausewayError, ConfigurationError, ContractViolation

MIN_SECRET_BYTES: Final = 24
MAX_SIGNATURES: Final = 16
_ID: Final = re.compile(r"[A-Za-z0-9_\-]{1,200}")
_SECONDS: Final = re.compile(r"[0-9]{1,11}")


class WebhookRefused(CausewayError):
    """This delivery is not accepted. Answer 401, and send none of ``detail`` back: it would
    tell whoever is trying doors how far they got."""

    reason_code = "webhook_refused"

    def __init__(self, detail: str) -> None:
        super().__init__("webhook refused")
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Signed:
    """The parts of one delivery, before anything was checked."""

    id: str
    """The sender's id of the event, or an empty text. Only for the log if you wrote ``read``:
    many senders put it in a header that they do not sign."""
    sent_at: datetime | None
    """When it was sent, taken from the signed bytes. ``None`` if this sender signs no time:
    anybody can write a new time into a header that is not signed."""
    message: bytes = field(repr=False)
    """The exact bytes that the signature covers. The body has to be in them."""
    signatures: tuple[bytes, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Delivery:
    """A message that the owner of the secret did send."""

    source: str
    id: str
    sent_at: datetime | None
    body: bytes = field(repr=False)
    key: str
    """Pass it as ``key=`` to ``run.act``. Senders repeat a delivery until they get an
    answer, and an attacker can repeat one too. The guard then does the action once for each
    person that it acts for. Open the run with ``platform.run_id_for(delivery.key, ...)``, so
    that a repeat after an approval finds the request that waited."""

    def json(self) -> Any:
        """The body as JSON. A name that stands there twice is refused: two programs could
        read two different values."""
        try:
            return json.loads(
                self.body, object_pairs_hook=_once, parse_constant=_no_constant,
                parse_float=_finite,
            )
        except (ValueError, RecursionError):
            pass
        raise WebhookRefused("the body is not plain JSON")


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a name stands there twice")
    return dict(pairs)


def _finite(text: str) -> float:
    if math.isinf(number := float(text)):
        raise ValueError("a number is too large")
    return number


def _no_constant(name: str) -> Never:
    raise ValueError(f"{name} is not JSON")


def standard(headers: Mapping[str, str], body: bytes) -> Signed:
    """Find the parts of a delivery in the Standard Webhooks form."""
    event, seconds, given = (
        headers.get(f"webhook-{name}", "") for name in ("id", "timestamp", "signature")
    )
    # The parts are joined with dots. A dot in the id could move text from one to the next.
    if not _ID.fullmatch(event) or not _SECONDS.fullmatch(seconds):
        raise WebhookRefused("webhook-id or webhook-timestamp is missing or malformed")
    signatures = []
    for part in given.split(" ")[:MAX_SIGNATURES]:
        version, _, value = part.partition(",")
        if version == "v1":
            try:
                signatures.append(base64.b64decode(value, validate=True))
            except (binascii.Error, ValueError):
                continue
    return Signed(
        event, datetime.fromtimestamp(int(seconds), UTC),
        f"{event}.{seconds}.".encode() + body, tuple(signatures),
    )


class Webhooks:
    """The deliveries of one sender."""

    def __init__(
        self,
        source: str,
        secrets: Sequence[str | bytes],
        *,
        read: Callable[[Mapping[str, str], bytes], Signed] = standard,
        tolerance: timedelta | None = timedelta(minutes=5),
        max_bytes: int = 1_000_000,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """``secrets`` holds two while you change from one to the next. A secret that begins
        with ``whsec_`` is decoded first. ``tolerance`` is how old, or how far ahead, the
        signed time may be. Only ``None`` accepts a sender that signs no time: then an old
        delivery can be repeated for ever, and only ``Delivery.key`` stops it."""
        if not source.strip():
            raise ConfigurationError("webhook: name the source, such as 'billing'")
        if isinstance(secrets, str | bytes) or not secrets:
            raise ConfigurationError("webhook: give a list of secrets: secrets=[...]")
        if tolerance is not None and not timedelta(0) < tolerance <= timedelta(hours=1):
            raise ConfigurationError("webhook: tolerance is more than zero and at most an hour")
        if max_bytes < 1:
            raise ConfigurationError("webhook: max_bytes is the largest body: at least 1")
        if clock().tzinfo is None:
            raise ConfigurationError("webhook: the clock has no time zone: datetime.now(UTC)")
        self._source = source
        self._secrets = tuple(map(_secret, secrets))
        self._read = read
        self._tolerance = tolerance
        self._max_bytes = max_bytes
        self._clock = clock

    def __repr__(self) -> str:
        return f"Webhooks({self._source!r})"

    def receive(
        self, headers: Mapping[Any, Any] | Iterable[tuple[Any, Any]] | Any, body: bytes
    ) -> Delivery:
        """Check one request. ``body`` is the bytes as they came, before any parsing: JSON that
        was read and written again has other bytes, and no signature fits them."""
        if not isinstance(body, bytes):
            raise ContractViolation("webhook: pass the raw bytes of the request, not parsed JSON")
        if len(body) > self._max_bytes:
            raise WebhookRefused(f"the body is larger than {self._max_bytes} bytes")
        # Some servers give a mapping, some an object with items(), some a list of pairs.
        listed = getattr(headers, "items", None)
        pairs = listed() if callable(listed) else headers
        named: dict[str, str] = {}
        for pair in pairs:
            name, value = map(_words, pair)
            name = name.lower()
            if name.startswith("http_"):  # as a WSGI server spells it
                name = name.removeprefix("http_").replace("_", "-")
            # Two values: nobody can say which one was signed.
            named[name] = "" if name in named else value
        signed, fault = None, ""
        try:
            signed = self._read(named, body)
        except (WebhookRefused, ConfigurationError):
            raise
        except Exception as exc:  # nothing is signed yet, so anybody can send what it chokes on
            fault = type(exc).__name__
        if signed is None:
            raise WebhookRefused(f"read= could not take the delivery apart ({fault})")
        if not any(
            [mac_matches(secret, signed.message, signed.signatures[:MAX_SIGNATURES])
             for secret in chain(*self._secrets)]
        ):
            raise WebhookRefused("no signature fits: check the secret and pass the raw body")
        if body not in signed.message:
            raise ConfigurationError("webhook: the signature that read= found covers no body")
        if self._tolerance is not None:
            if signed.sent_at is None:
                raise WebhookRefused("no signed time: tolerance=None accepts such a sender")
            if signed.sent_at.tzinfo is None:
                raise ConfigurationError("webhook: read= gives a time without a zone: add UTC")
            if abs(utc(self._clock()) - utc(signed.sent_at)) > self._tolerance:
                raise WebhookRefused("the signed time is too far from now")
        # Whether another form signs its id cannot be seen here, and with an id that is not
        # signed one delivery could act many times. A repeat has the same body.
        same = ["id", signed.id] if self._read is standard else ["body", body.hex()]
        key = digest(["webhook", self._source, *same])
        return Delivery(self._source, signed.id, signed.sent_at, body, key)


def _words(value: object) -> str:
    return value.decode("latin-1") if isinstance(value, bytes) else str(value)


def _secret(value: str | bytes) -> tuple[bytes, ...]:
    """Every reading of a secret. Without the prefix it may be base64 or the bytes themselves."""
    if isinstance(value, bytes) and value.isascii() and value.decode().strip().isprintable():
        value = value.decode()  # a text that came as bytes, from a file or a secret store
    if isinstance(value, str) and value != value.strip():
        raise ConfigurationError("webhook: a secret has a space or line break at its end: strip it")
    if isinstance(value, str) and not value.startswith("whsec_"):
        with suppress(binascii.Error, ValueError, ConfigurationError):
            return value.encode(), *_secret("whsec_" + value)
    if isinstance(value, str) and value.startswith("whsec_"):
        try:
            value = base64.b64decode(value.removeprefix("whsec_"), validate=True)
        except (binascii.Error, ValueError):
            value = b""
    raw = value.encode() if isinstance(value, str) else value
    if len(raw) < MIN_SECRET_BYTES or len(set(raw)) < 8:
        raise ConfigurationError(
            f"webhook: a secret is {MIN_SECRET_BYTES} or more random bytes from the sender"
        )
    return (raw,)
