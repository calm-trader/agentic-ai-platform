"""ECDSA P-256 signatures, so that checking a signature does not allow making one.

Needs the ``cryptography`` package, which is the optional extra ``crypto``. The core
stays free of dependencies, so it is imported only when a signer is built.

Private keys live in this process's memory. Where they must live in an HSM or a key
service, implement ``Signer`` against that service instead.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from ..errors import ConfigurationError
from ..strict import text
from .signer import check_key, is_weak, keyed_tag, signing_input


def _library() -> Any:
    try:
        return SimpleNamespace(
            ec=importlib.import_module("cryptography.hazmat.primitives.asymmetric.ec"),
            hashes=importlib.import_module("cryptography.hazmat.primitives.hashes"),
            serialization=importlib.import_module("cryptography.hazmat.primitives.serialization"),
            InvalidSignature=importlib.import_module("cryptography.exceptions").InvalidSignature,
        )
    except ImportError as exc:
        raise ConfigurationError(
            "EcdsaSigner needs the 'cryptography' package. In your copy of the Causeway "
            "repository: pip install -e '.[crypto]'"
        ) from exc


class EcdsaSigner:
    """ES256 over the canonical encoding.

    Give it ``private_key`` to sign. Give it only ``public_keys`` for a service that
    must check signatures and must not be able to make them.
    """

    def __init__(
        self,
        *,
        active_key_id: str,
        private_key: bytes | None = None,
        public_keys: Mapping[str, bytes] | None = None,
        tag_key: bytes | None = None,
    ) -> None:
        self._lib = _library()
        self._active_key_id = text(active_key_id, "active_key_id")
        self._private: Any = None
        self._public: dict[str, Any] = {
            text(key_id, "public key id"): self._load(pem, private=False)
            for key_id, pem in (public_keys or {}).items()
        }
        if private_key is not None:
            if active_key_id in self._public:
                raise ConfigurationError(
                    f"key {active_key_id!r} is given twice; its public half is derived"
                )
            self._private = self._load(private_key, private=True)
            self._public[active_key_id] = self._private.public_key()
        if active_key_id not in self._public:
            raise ConfigurationError(f"no key was given for {active_key_id!r}")
        self._tag_key = None if tag_key is None else check_key("tag_key", tag_key)
        self._weak = tag_key is not None and is_weak(tag_key)

    @staticmethod
    def generate() -> tuple[bytes, bytes]:
        """A new ``(private, public)`` pair as PEM. The private half is not encrypted."""
        lib = _library()
        key = lib.ec.generate_private_key(lib.ec.SECP256R1())
        serial = lib.serialization
        private: bytes = key.private_bytes(
            serial.Encoding.PEM, serial.PrivateFormat.PKCS8, serial.NoEncryption()
        )
        public: bytes = key.public_key().public_bytes(
            serial.Encoding.PEM, serial.PublicFormat.SubjectPublicKeyInfo
        )
        return private, public

    @property
    def algorithm(self) -> str:
        """ECDSA on P-256 with SHA-256."""
        return "ES256"

    @property
    def active_key_id(self) -> str:
        """The key new signatures are made with."""
        return self._active_key_id

    @property
    def shared_secret(self) -> bool:
        """Always ``False``: the public key cannot sign."""
        return False

    @property
    def weak_key(self) -> bool:
        """Whether the tag key is plainly not random. A platform in production refuses that."""
        return self._weak

    def public_key(self, key_id: str | None = None) -> bytes:
        """The public half as PEM: what an auditor needs, and all they need."""
        key = self._public.get(self._active_key_id if key_id is None else key_id)
        if key is None:
            raise ConfigurationError(f"there is no key {key_id!r}")
        serial = self._lib.serialization
        pem: bytes = key.public_bytes(serial.Encoding.PEM, serial.PublicFormat.SubjectPublicKeyInfo)
        return pem

    def sign(self, context: str, body: Any) -> tuple[str, str]:
        """Return ``(signature, key_id)`` for ``body`` in ``context``."""
        message = signing_input(context, body)
        if self._private is None:
            raise ConfigurationError("this signer holds only public keys, so it cannot sign")
        signature: bytes = self._private.sign(message, self._scheme())
        return signature.hex(), self._active_key_id

    def verify(self, context: str, body: Any, signature: str, key_id: str) -> bool:
        """Whether the signature holds. An unknown key or a garbled signature is a no."""
        message = signing_input(context, body)
        key = self._public.get(key_id)
        if key is None:
            return False
        try:
            key.verify(bytes.fromhex(signature), message, self._scheme())
        except (self._lib.InvalidSignature, ValueError):
            return False
        return True

    def tag(self, context: str, value: str) -> str:
        """A keyed stand-in for ``value``. Needs ``tag_key``.

        ECDSA cannot do this: its signatures differ each time, and anyone holding
        the public key could test guesses.
        """
        if self._tag_key is None:
            raise ConfigurationError("tags need a secret: give EcdsaSigner a tag_key")
        return keyed_tag(self._tag_key, context, value)

    def _scheme(self) -> Any:
        return self._lib.ec.ECDSA(self._lib.hashes.SHA256())

    def _load(self, pem: bytes, *, private: bool) -> Any:
        serial = self._lib.serialization
        try:
            key = (
                serial.load_pem_private_key(pem, password=None)
                if private
                else serial.load_pem_public_key(pem)
            )
        except (ValueError, TypeError) as exc:
            raise ConfigurationError("a key is not readable PEM") from exc
        if getattr(getattr(key, "curve", None), "name", None) != "secp256r1":
            raise ConfigurationError("keys must be on the P-256 curve")
        return key
