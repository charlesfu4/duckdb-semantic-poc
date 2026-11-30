"""The only place an AWS session is built, and the S3 helpers shared by lake, launch and the CLI.

Laptop: the session comes from the SL_AWS_PROFILE env var, never from the default profile or AWS_PROFILE.
On the runner box (SL_ON_EC2=1, set by user-data) there is no profile; credentials come from the instance role.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

REGION = "eu-north-1"
PROFILE_VAR = "SL_AWS_PROFILE"
ON_EC2_VAR = "SL_ON_EC2"


class MissingProfile(SystemExit):
    pass


def session() -> boto3.Session:
    if os.environ.get(ON_EC2_VAR) == "1":
        return boto3.Session(region_name=REGION)
    profile = os.environ.get(PROFILE_VAR)
    if not profile:
        raise MissingProfile(f"{PROFILE_VAR} is not set. Export the name of the scoped AWS profile "
                             f"(for example `export {PROFILE_VAR}=sl-poc`); slbench never uses the default profile.")
    return boto3.Session(profile_name=profile, region_name=REGION)


def account_id(sess: boto3.Session) -> str:
    return sess.client("sts").get_caller_identity()["Account"]


def bucket_name(acct: str) -> str:
    return f"sl-poc-lake-{acct}"


def split_s3(uri: str) -> tuple[str, str]:
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    return bucket, key


def exists(s3, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def read_text(s3, bucket: str, key: str) -> str | None:
    try:
        return s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode()
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def git_archive(root: Path) -> bytes:
    """The committed tree as a tar.gz. Uncommitted edits are not shipped, on purpose: the run_id carries the sha."""
    return subprocess.run(["git", "archive", "--format=tar.gz", "HEAD"], cwd=root, check=True,
                          capture_output=True).stdout


def upload_code(s3, bucket: str, key: str, root: Path) -> str:
    s3.put_object(Bucket=bucket, Key=key, Body=git_archive(root))
    return f"s3://{bucket}/{key}"


def pull_results(s3, bucket: str, dest: Path, prefix: str = "results/") -> int:
    """Download every object under prefix that is missing locally or differs in size. Returns files fetched."""
    n = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            f = dest / o["Key"].removeprefix(prefix)
            if f.exists() and f.stat().st_size == o["Size"]:
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, o["Key"], str(f))
            n += 1
    return n
