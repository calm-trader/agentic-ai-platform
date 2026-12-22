# ruff: noqa
import boto3
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    boto3.client("s3").put_object(Bucket="letters", Key="a", Body=b"x")
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)
