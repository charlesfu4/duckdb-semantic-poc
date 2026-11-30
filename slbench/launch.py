"""Starts one self-terminating spot instance per tier run, and reaps strays. Not Terraform-managed: it lives for
one run. The launch template (infra/modules/bench-runner) supplies AMI, instance profile, SG and
InstanceInitiatedShutdownBehavior=terminate; this module supplies instance type, subnet, spot and user-data."""
from __future__ import annotations

import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass

from botocore.exceptions import ClientError

from slbench.tiers import Ec2Runner, Tier

DEADMAN_MINUTES = 360        # user-data schedules `shutdown -h +360` before anything else
TEMPLATE_NAME = "sl-poc-runner"
SUBNET_NAME_FILTER = "sl-poc-public-*"
_NO_SPOT_CAPACITY = {"InsufficientInstanceCapacity", "SpotMaxPriceTooLow", "MaxSpotInstanceCountExceeded",
                     "InsufficientFreeAddressesInSubnet", "Unsupported"}
_LIVE_STATES = ["pending", "running", "stopping", "stopped"]

_USER_DATA = """#!/bin/bash
# Rendered by slbench.launch.render_user_data. Runs once as root at first boot.
shutdown -h +{deadman}                    # dead-man switch first: whatever fails below, the box dies
set -uxo pipefail
exec > >(tee /var/log/slbench-run.log) 2>&1
export HOME=/root AWS_DEFAULT_REGION={region}

# Instance-store NVMe is the warehouse and spill disk. It is wiped at stop/terminate, which is the point.
dev=$(ls /dev/disk/by-id/nvme-Amazon_EC2_NVMe_Instance_Storage_* 2>/dev/null | head -1)
[ -n "$dev" ] || dev=/dev/$(lsblk -dno NAME,MODEL | awk '/Instance Storage/ {{print $1; exit}}')
mkfs.xfs -f "$dev" && mkdir -p /mnt/nvme && mount -o noatime "$dev" /mnt/nvme || echo "NO NVME, using EBS" >&2
mkdir -p /mnt/nvme/code /mnt/nvme/uv-cache /mnt/nvme/tmp

export SL_ON_EC2=1 SL_ACCOUNT_ID={account_id} SL_RUN_ID={run_id} SL_GIT_SHA={git_sha}
export SL_WAREHOUSE_DIR=/mnt/nvme/warehouse UV_CACHE_DIR=/mnt/nvme/uv-cache TMPDIR=/mnt/nvme/tmp
RESULTS=s3://{bucket}/results/run_id={run_id}

rc=1
sync_results() {{
  [ -d /mnt/nvme/code/results ] && aws s3 cp --recursive --exclude '*' --include '*.jsonl' \\
      /mnt/nvme/code/results/ s3://{bucket}/results/
}}
finish() {{
  aws s3 cp /var/log/slbench-run.log "$RESULTS/run.log"
  sync_results
  echo "rc=$rc" > /tmp/_DONE && aws s3 cp /tmp/_DONE "$RESULTS/_DONE"   # last, so its presence means complete
  shutdown -h now
}}
trap finish EXIT
( while sleep 300; do sync_results; done ) &   # partial results survive the dead-man shutdown

aws s3 cp {code_uri} - | tar -xz -C /mnt/nvme/code
cd /mnt/nvme/code
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH=/root/.local/bin:$PATH
uv sync --frozen && uv run slbench run --tier {tier}
rc=$?
"""


@dataclass(frozen=True)
class Launched:
    instance_id: str
    market: str            # "spot" or "on-demand" (spot capacity was unavailable)
    subnet_id: str


def render_user_data(*, tier_name: str, run_id: str, git_sha: str, bucket: str, account_id: str,
                     code_uri: str, region: str = "eu-north-1") -> str:
    q = shlex.quote
    return _USER_DATA.format(deadman=DEADMAN_MINUTES, region=region, bucket=bucket, account_id=q(account_id),
                             run_id=q(run_id), git_sha=q(git_sha), code_uri=q(code_uri), tier=q(tier_name))


def _subnets(ec2) -> list[str]:
    r = ec2.describe_subnets(Filters=[{"Name": "tag:Name", "Values": [SUBNET_NAME_FILTER]}])
    ids = sorted(s["SubnetId"] for s in r["Subnets"])
    if not ids:
        raise RuntimeError("no sl-poc subnets found: run `make infra` first")
    return ids


def launch(sess, tier: Tier, runner: Ec2Runner, *, run_id: str, git_sha: str, bucket: str, account_id: str,
           code_uri: str) -> Launched:
    """Spot first, trying each subnet (one per AZ); if no AZ has spot capacity, on-demand once."""
    ec2 = sess.client("ec2")
    user_data = render_user_data(tier_name=tier.name, run_id=run_id, git_sha=git_sha, bucket=bucket,
                                 account_id=account_id, code_uri=code_uri)
    tags = [{"Key": "Project", "Value": "sl-poc"}, {"Key": "Tier", "Value": tier.name},
            {"Key": "RunId", "Value": run_id}, {"Key": "Name", "Value": f"sl-poc-{tier.name}"}]
    base = dict(LaunchTemplate={"LaunchTemplateName": TEMPLATE_NAME, "Version": "$Latest"},
                InstanceType=runner.instance_type, MinCount=1, MaxCount=1, UserData=user_data,
                TagSpecifications=[{"ResourceType": "instance", "Tags": tags},
                                   {"ResourceType": "volume", "Tags": tags}])
    spot = {"MarketType": "spot", "SpotOptions": {"SpotInstanceType": "one-time",
                                                  "InstanceInterruptionBehavior": "terminate"}}
    last: ClientError | None = None
    subnets = _subnets(ec2)
    for market, opts in (("spot", {"InstanceMarketOptions": spot}), ("on-demand", {})):
        for subnet in subnets:
            try:
                r = ec2.run_instances(**base, **opts, SubnetId=subnet)
            except ClientError as e:
                if e.response["Error"]["Code"] not in _NO_SPOT_CAPACITY:
                    raise
                last = e
                continue
            return Launched(r["Instances"][0]["InstanceId"], market, subnet)
    raise RuntimeError(f"no capacity for {runner.instance_type} in any AZ, spot or on-demand: {last}")


def instance_state(sess, instance_id: str) -> str:
    r = sess.client("ec2").describe_instances(InstanceIds=[instance_id])
    return r["Reservations"][0]["Instances"][0]["State"]["Name"]


def reap(sess) -> list[str]:
    """Terminate every live instance tagged Project=sl-poc. Idempotent: a second call finds nothing."""
    ec2 = sess.client("ec2")
    ids: list[str] = []
    pages = ec2.get_paginator("describe_instances").paginate(Filters=[
        {"Name": "tag:Project", "Values": ["sl-poc"]}, {"Name": "instance-state-name", "Values": _LIVE_STATES}])
    for page in pages:
        ids += [i["InstanceId"] for r in page["Reservations"] for i in r["Instances"]]
    if ids:
        ec2.terminate_instances(InstanceIds=ids)
    return ids


def wait_done(read_done: Callable[[], str | None], state: Callable[[], str], *, timeout_s: float,
              interval_s: float = 30, sleep=time.sleep, clock=time.monotonic) -> str | None:
    """Poll for the _DONE marker. None when the instance is gone without writing it, or on timeout."""
    deadline = clock() + timeout_s
    while clock() < deadline:
        if (done := read_done()) is not None:
            return done
        if state() in ("shutting-down", "terminated"):
            return read_done()                     # the marker may have landed just before termination
        sleep(interval_s)
    return None
