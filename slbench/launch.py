"""Starts one self-terminating spot instance per tier run. Not Terraform-managed: it lives for one run."""
from __future__ import annotations

from slbench.tiers import Ec2Runner, Tier

DEADMAN_MINUTES = 360        # user-data schedules `shutdown -h +360` before anything else


def launch(tier: Tier, runner: Ec2Runner, code_uri: str) -> str:
    """Returns the instance id. Uses the launch template from infra/ (instance profile, SG with no ingress,
    InstanceInitiatedShutdownBehavior=terminate), overriding only instance_type and user-data.

    User-data: shutdown -h +DEADMAN; mkfs+mount NVMe at /mnt/nvme; fetch code_uri (git archive on S3);
    `uv sync --frozen`; `slbench run --tier {name}`; upload logs; shutdown -h now.
    """
    # TODO: ec2.run_instances(LaunchTemplate=..., InstanceType=runner.instance_type,
    #        InstanceMarketOptions={"MarketType": "spot", "SpotOptions": {"SpotInstanceType": "one-time",
    #                                "InstanceInterruptionBehavior": "terminate"}},
    #        TagSpecifications=[Project=sl-poc, Tier=tier.name], UserData=render(...))
    #   fall back to on-demand once if spot capacity is unavailable; record which in RunContext.
    raise NotImplementedError


def reap() -> list[str]:
    """Terminate every running instance tagged Project=sl-poc. Idempotent."""
    raise NotImplementedError
