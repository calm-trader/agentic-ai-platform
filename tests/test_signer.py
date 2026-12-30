"""One signer, with every use kept apart from the others."""

from __future__ import annotations

import builtins
import importlib
import importlib.util
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.authority import DelegationIssuer, DelegationVerifier, EcdsaSigner, HmacSigner, Signer
from causeway.authority.signer import SIGN_CONTEXTS
from causeway.errors import ConfigurationError, SignatureInvalid
from store_helpers import KEY, PURPOSES, record

HAS_CRYPTO = importlib.util.find_spec("cryptography") is not None
needs_crypto = pytest.mark.skipif(
    not HAS_CRYPTO, reason="the optional 'cryptography' package is not installed"
)


@pytest.fixture(params=["hmac", pytest.param("ecdsa", marks=needs_crypto)])
def signer(request: pytest.FixtureRequest) -> Signer:
    if request.param == "hmac":
        return HmacSigner({"k1": KEY}, "k1")
    private, _ = EcdsaSigner.generate()
    return EcdsaSigner(active_key_id="k1", private_key=private, tag_key=KEY)


def test_a_signature_holds_only_for_what_was_signed(signer: Signer) -> None:
    assert isinstance(signer, Signer)
    body = {"amount": Decimal("1.0"), "to": "é"}
    signature, key_id = signer.sign("vote", body)
    assert key_id == signer.active_key_id == "k1"
    assert signer.verify("vote", {"to": "é", "amount": Decimal("1.0")}, signature, key_id)
    assert not signer.verify("vote", {**body, "to": "e\u0301"}, signature, key_id)
    assert not signer.verify("vote", {**body, "amount": Decimal("9.0")}, signature, key_id)
    assert not signer.verify("vote", body, signature, "k2")
    for garbage in ("", "zz", "é", signature[:-2], signature + "00"):
        assert not signer.verify("vote", body, garbage, key_id)


def test_a_signature_does_not_cross_contexts(signer: Signer) -> None:
    signature, key_id = signer.sign("vote", {"a": 1})
    for context in SIGN_CONTEXTS - {"vote"}:
        assert not signer.verify(context, {"a": 1}, signature, key_id)


def test_an_unknown_context_is_a_mistake_not_a_no(signer: Signer) -> None:
    for call in (
        lambda: signer.sign("votes", {}),
        lambda: signer.sign("subject", {}),
        lambda: signer.verify("votes", {}, "", "k1"),
        lambda: signer.tag("vote", "x"),
    ):
        with pytest.raises(ConfigurationError):
            call()


def test_tags_are_stable_keyed_and_separate(signer: Signer) -> None:
    tag = signer.tag("subject", "cust-1")
    assert re.fullmatch("[0-9a-f]{64}", tag)
    assert tag == signer.tag("subject", "cust-1")
    assert tag != signer.tag("token", "cust-1")
    assert tag != signer.tag("subject", "cust-2")
    assert tag != HmacSigner({"k1": KEY[::-1]}, "k1").tag("subject", "cust-1")


def test_rotation_keeps_old_signatures_and_all_tags() -> None:
    signer = HmacSigner({"k1": KEY}, "k1")
    old = signer.sign("vote", {})
    tag = signer.tag("subject", "cust-1")
    signer.add_key("k2", KEY[::-1])
    signer.rotate_to("k2")
    new = signer.sign("vote", {})
    assert new[1] == "k2" and new[0] != old[0]
    assert signer.verify("vote", {}, *old) and signer.verify("vote", {}, *new)
    assert signer.tag("subject", "cust-1") == tag
    with pytest.raises(ConfigurationError):
        signer.add_key("k1", KEY[::-1])


def test_weak_or_ambiguous_keys_are_refused() -> None:
    for build in (
        lambda: HmacSigner({"k1": b"password"}, "k1"),
        lambda: HmacSigner({"k1": KEY}, "k2"),
        lambda: HmacSigner({"k1": KEY, "k2": KEY[::-1]}, "k1"),
        lambda: HmacSigner({"k1": KEY}, "k1", tag_key=b"short"),
        lambda: HmacSigner({"k1": KEY}, "k1").rotate_to("k9"),
    ):
        with pytest.raises(ConfigurationError):
            build()


def test_an_envelope_works_end_to_end_with_either_signer(signer: Signer) -> None:
    body = record().delegation.body
    issuer = DelegationIssuer(signer, purposes=PURPOSES)
    root = issuer.root(
        principal=body.principal,
        workload=body.workload,
        run_id="run-1",
        domain="payments",
        capabilities=frozenset({"pay", "look"}),
        purpose="service",
        audience="guard",
        policy_version="1",
    )
    child = issuer.attenuate(root, capabilities=frozenset({"pay"}), purpose="refund")
    now = child.body.issued_at
    DelegationVerifier(signer).verify(child, audience="guard", capability="pay", now=now)
    with pytest.raises(SignatureInvalid):
        DelegationVerifier(HmacSigner()).verify(child, audience="guard", capability="pay", now=now)


@needs_crypto
def test_a_public_key_can_check_but_not_sign() -> None:
    private, public = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="k1", private_key=private)
    checker = EcdsaSigner(active_key_id="k1", public_keys={"k1": public})
    signature = signer.sign("anchor", {"n": 1})
    assert checker.verify("anchor", {"n": 1}, *signature)
    assert signer.shared_secret is checker.shared_secret is False
    assert HmacSigner().shared_secret is True
    with pytest.raises(ConfigurationError, match="only public keys"):
        checker.sign("anchor", {})
    with pytest.raises(ConfigurationError, match="tag_key"):
        signer.tag("subject", "x")


@needs_crypto
def test_only_p256_keys_are_accepted() -> None:
    ec = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ec")
    serial = importlib.import_module("cryptography.hazmat.primitives.serialization")
    other = ec.generate_private_key(ec.SECP384R1()).private_bytes(
        serial.Encoding.PEM, serial.PrivateFormat.PKCS8, serial.NoEncryption()
    )
    for key in (other, b"not a key"):
        with pytest.raises(ConfigurationError):
            EcdsaSigner(active_key_id="k1", private_key=key)


def test_a_missing_package_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.import_module

    def absent(name: str, *rest: Any) -> Any:
        if name.startswith("cryptography"):
            raise ImportError(name)
        return real(name, *rest)

    monkeypatch.setattr(importlib, "import_module", absent)
    with pytest.raises(ConfigurationError, match=r"pip install -e '\.\[crypto\]'"):
        EcdsaSigner(active_key_id="k1")


def test_no_other_module_uses_hmac() -> None:
    source = Path(builtins.__import__("causeway").__file__).parent
    users = {
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if re.search(r"^\s*(import hmac|from hmac)", path.read_text(), re.MULTILINE)
    }
    assert users == {"authority/signer.py"}


def test_empty_key_id() -> None:
    _, public = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="one", public_keys={"one": public})
    assert signer.public_key() == public
    with pytest.raises(ConfigurationError, match="key"):
        signer.public_key("")
