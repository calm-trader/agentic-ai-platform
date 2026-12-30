"""One signer for everything the platform signs.

Policy packs have a digest. Delegations, votes and anchors use signatures. Each names
its context. A signature made over a vote is therefore never valid as a signature
over a delegation, even if someone finds two bodies that encode the same.

``HmacSigner`` is for the sandbox and for tests. Its key is shared, so whoever can
check a signature can also make one. ``EcdsaSigner`` (``causeway.authority.ecdsa``)
separates the two. No other module in the package uses ``hmac``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Mapping, Sequence
from typing import Any, Final, Protocol, runtime_checkable

from ..canonical import canonical_bytes
from ..errors import ConfigurationError

SIGN_CONTEXTS: Final = frozenset({"delegation", "vote", "anchor", "sign_in"})
TAG_CONTEXTS: Final = frozenset({"subject", "party", "token", "idempotency"})
MIN_KEY_BYTES: Final = 32
"""HMAC-SHA256 is only as strong as its key. A pass phrase is not a key."""


@runtime_checkable
class Signer(Protocol):
    """Signs, verifies and tags."""

    @property
    def algorithm(self) -> str:
        """Identifier recorded alongside every signature."""
        ...

    @property
    def active_key_id(self) -> str:
        """The key new signatures are made with."""
        ...

    @property
    def shared_secret(self) -> bool:
        """Whether verifying needs the same key as signing. Production refuses that."""
        ...

    def sign(self, context: str, body: Any) -> tuple[str, str]:
        """Return ``(signature, key_id)`` for ``body`` in ``context``."""
        ...

    def verify(self, context: str, body: Any, signature: str, key_id: str) -> bool:
        """Whether ``signature`` was made for ``body``, in ``context``, by ``key_id``."""
        ...

    def tag(self, context: str, value: str) -> str:
        """A keyed stand-in for ``value``: 64 lower-case hex characters.

        The same value always gives the same tag, so records about one person can be
        found together. Without the key nobody can test guesses against it.

        The tag key is part of idempotency: a stored idempotency key is a tag. Keep it for
        as long as the store, also when signing keys rotate. With another tag key every
        repeat looks new, and the effect happens twice.
        """
        ...


def mac_matches(secret: bytes, message: bytes, given: Sequence[bytes]) -> bool:
    """Whether one of ``given`` is the HMAC-SHA256 of a message that another system signed."""
    own = hmac.new(secret, message, hashlib.sha256).digest()
    return any([hmac.compare_digest(own, one) for one in given])


def signing_input(context: str, body: Any) -> bytes:
    """The exact bytes a signature covers."""
    if context not in SIGN_CONTEXTS:
        raise ConfigurationError(f"unknown signing context {context!r}")
    return f"causeway/1/sign/{context}\n".encode() + canonical_bytes(body)


def row_tag(key: bytes, row: bytes) -> str:
    """Authenticate the complete encoded row in the ledger."""
    return hmac.digest(key, row, "sha256").hex()


def keyed_tag(key: bytes, context: str, value: str) -> str:
    """The tag computation every signer shares."""
    if context not in TAG_CONTEXTS:
        raise ConfigurationError(f"unknown tag context {context!r}")
    message = f"causeway/1/tag/{context}\n".encode() + canonical_bytes(value)
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def check_key(name: str, key: bytes) -> bytes:
    """Refuse a key too short to be one."""
    if len(key) < MIN_KEY_BYTES:
        raise ConfigurationError(f"{name} needs at least {MIN_KEY_BYTES} random bytes")
    return key


def is_weak(key: bytes) -> bool:
    """Whether a key is plainly not random, such as one byte 32 times. Of 32 random bytes,
    practically never fewer than eight are different."""
    return len(key) < MIN_KEY_BYTES or len(set(key)) < 8


class HmacSigner:
    """HMAC-SHA256 with keys held in this process. Sandbox and tests only.

    Without ``keys`` it makes one up, which is gone when the process ends. A platform
    refuses to put such a signer on a durable store.

    The tag key is separate from the signing keys and does not rotate with them. If it
    did, a person's history would split in two on the day of the rotation, and a repeat
    of an old request would run again. Give ``tag_key`` from the start if signing keys
    will rotate. Left out, it follows from the first key.
    """

    def __init__(
        self,
        keys: Mapping[str, bytes] | None = None,
        active_key_id: str = "local-1",
        *,
        tag_key: bytes | None = None,
    ) -> None:
        self._made_up = keys is None
        self._keys: dict[str, bytes] = {}
        initial = dict(keys) if keys is not None else {
            active_key_id: secrets.token_bytes(MIN_KEY_BYTES)
        }
        self._install(initial, active_key_id)
        if tag_key is None:
            if len(self._keys) > 1:
                raise ConfigurationError("with several keys, say which tag_key to use")
            tag_key = hmac.new(
                self._keys[active_key_id], b"causeway/1/tag-key", hashlib.sha256
            ).digest()
        self._tag_key = check_key("tag_key", tag_key)

    @property
    def algorithm(self) -> str:
        """HMAC with SHA-256."""
        return "HS256"

    @property
    def active_key_id(self) -> str:
        """The key new signatures are made with."""
        return self._active_key_id

    @property
    def shared_secret(self) -> bool:
        """Always ``True``: a verifier could forge."""
        return True

    @property
    def made_up(self) -> bool:
        """Whether the key was generated for this process and nobody else has it."""
        return self._made_up

    @property
    def weak_key(self) -> bool:
        """Whether a key is plainly not random. A platform in production refuses that."""
        return any(is_weak(key) for key in (self._tag_key, *self._keys.values()))

    @staticmethod
    def _check_entry(key_id: str, secret: bytes) -> None:
        if not isinstance(key_id, str) or not key_id.strip():
            raise ConfigurationError("key id: blank: use a nonempty key id")
        check_key(f"key {key_id!r}", secret)

    def add_key(self, key_id: str, secret: bytes) -> None:
        """Add a key for verification without signing with it.

        A platform looks at ``weak_key`` only when it starts. So a signer whose keys are
        good takes no weak one later.
        """
        self._check_entry(key_id, secret)
        if key_id in self._keys:
            raise ConfigurationError(f"key {key_id!r} exists; a new key needs a new id")
        if is_weak(secret) and not self.weak_key:
            raise ConfigurationError(
                f"key {key_id!r} is not random; make one with secrets.token_bytes(32)"
            )
        self._install({key_id: secret})

    def rotate_to(self, key_id: str) -> None:
        """Sign with ``key_id`` from now on. Older signatures still verify."""
        if key_id not in self._keys:
            raise ConfigurationError(f"cannot rotate to unknown key {key_id!r}")
        self._install({}, key_id)

    def _install(self, keys: Mapping[str, bytes], active: str | None = None) -> None:
        if not keys and not self._keys:
            raise ConfigurationError("keys: empty keyring: use at least one named key")
        for name, secret in keys.items():
            self._check_entry(name, secret)
        if not self._keys and (active is None or active not in keys):
            raise ConfigurationError(f"active key {active!r} is not in the keyring")
        self._keys.update(keys)
        if active is not None:
            self._active_key_id = active

    def sign(self, context: str, body: Any) -> tuple[str, str]:
        """Return ``(signature, key_id)`` for ``body`` in ``context``."""
        key_id = self._active_key_id
        return self._mac(self._keys[key_id], context, body), key_id

    def verify(self, context: str, body: Any, signature: str, key_id: str) -> bool:
        """Whether the signature holds. An unknown key is a plain no."""
        key = self._keys.get(key_id)
        if key is None:
            return False
        # Constant time, and on bytes: compare_digest raises on non-ASCII text.
        return hmac.compare_digest(
            self._mac(key, context, body).encode(), signature.encode("utf-8", "replace")
        )

    def tag(self, context: str, value: str) -> str:
        """A keyed stand-in for ``value``. See ``Signer.tag``."""
        return keyed_tag(self._tag_key, context, value)

    @staticmethod
    def _mac(key: bytes, context: str, body: Any) -> str:
        return hmac.new(key, signing_input(context, body), hashlib.sha256).hexdigest()
