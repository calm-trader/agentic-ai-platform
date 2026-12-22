# ruff: noqa
import boto3


def next_step(state: dict) -> dict:
    boto3.client("s3").put_object(Bucket="letters", Key="a", Body=b"x")  # expect: CWL105
    return state
