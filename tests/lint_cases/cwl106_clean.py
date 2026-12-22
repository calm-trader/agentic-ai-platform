# ruff: noqa
import smtplib
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    smtplib.SMTP("mail.example.test").sendmail("a@example.test", "b@example.test", "x")
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)
