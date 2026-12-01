"""The EC2 path, offline: botocore Stubber for EC2, an in-memory fake for S3. No test touches AWS."""
import json
import re
import subprocess
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from slbench import aws, launch
from slbench.lake import ensure_tpcds
from slbench.tiers import Ec2Runner, Tier, load_tiers

ROOT = Path(__file__).resolve().parent.parent


class FakeSession:
    def __init__(self, stubbed_ec2):
        self._ec2 = stubbed_ec2

    def client(self, name):
        assert name == "ec2"
        return self._ec2


def _ec2():
    c = boto3.Session(aws_access_key_id="x", aws_secret_access_key="x", region_name="eu-north-1").client("ec2")
    return c, Stubber(c)


class FakeS3:
    """Just enough S3 for lake._publish, read_manifest and pull_results; records every write in order."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.writes: list[str] = []

    def _err(self, op):
        return ClientError({"Error": {"Code": "NoSuchKey", "Message": ""}}, op)

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self._err("GetObject")
        import io
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body
        self.writes.append(Key)

    def upload_file(self, path, Bucket, Key):
        self.objects[Key] = Path(path).read_bytes()
        self.writes.append(Key)

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)

    def get_paginator(self, op):
        assert op == "list_objects_v2"
        outer = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k, "Size": len(v)} for k, v in outer.objects.items()
                                    if k.startswith(Prefix)]}
        return P()


def test_session_fails_fast_without_profile(monkeypatch):
    monkeypatch.delenv("SL_AWS_PROFILE", raising=False)
    monkeypatch.delenv("SL_ON_EC2", raising=False)
    monkeypatch.setenv("AWS_PROFILE", "default")          # must not be used as a fallback
    with pytest.raises(SystemExit, match="SL_AWS_PROFILE is not set"):
        aws.session()


def test_session_uses_the_named_profile(monkeypatch, tmp_path):
    cfg = tmp_path / "credentials"
    cfg.write_text("[scoped]\naws_access_key_id=a\naws_secret_access_key=b\n")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(cfg))
    monkeypatch.setenv("SL_AWS_PROFILE", "scoped")
    assert aws.session().profile_name == "scoped"


def _ud(**kw):
    args = dict(tier_name="m", run_id="20260101T000000Z-m-abc1234", git_sha="abc1234", bucket="sl-poc-lake-1",
                account_id="123456789012", code_uri="s3://sl-poc-lake-1/code/x.tar.gz")
    return launch.render_user_data(**{**args, **kw})


def test_user_data_orders_deadman_then_mount_then_run_then_done(tmp_path):
    ud = _ud()
    order = [ud.index(s) for s in ("shutdown -h +360", "mkfs.xfs", "mount -o noatime", "trap finish EXIT",
                                   "uv sync --frozen", "slbench run --tier m")]
    assert order == sorted(order)
    assert ud.index("$RESULTS/_DONE") < ud.index("shutdown -h now")      # marker first, then the box dies
    assert "SL_WAREHOUSE_DIR=/mnt/nvme/warehouse" in ud and "SL_RUN_ID=20260101T000000Z-m-abc1234" in ud
    assert "results/run_id=$" not in ud and "s3://sl-poc-lake-1/results/run_id=20260101T000000Z-m-abc1234" in ud
    f = tmp_path / "ud.sh"
    f.write_text(ud)
    assert subprocess.run(["bash", "-n", str(f)], capture_output=True, text=True).returncode == 0


def test_user_data_quotes_hostile_values():
    assert "'; rm -rf /'" not in _ud(tier_name="m'; rm -rf /'").replace("'\"'\"'", "")


def _tier():
    return load_tiers(ROOT / "tiers.yml", "123456789012")["m"]


def _launch(ec2_stub_client):
    t = _tier()
    return launch.launch(FakeSession(ec2_stub_client), t, t.runner, run_id="r", git_sha="abc1234",
                         bucket="b", account_id="123456789012", code_uri="s3://b/code/r.tar.gz")


SUBNETS = {"Subnets": [{"SubnetId": "subnet-b"}, {"SubnetId": "subnet-a"}]}


def test_launch_spot_from_template_overrides_type_and_subnet():
    c, st = _ec2()
    st.add_response("describe_subnets", SUBNETS,
                    {"Filters": [{"Name": "tag:Name", "Values": ["sl-poc-public-*"]}]})
    st.add_response("run_instances", {"Instances": [{"InstanceId": "i-1"}]}, {
        "LaunchTemplate": {"LaunchTemplateName": "sl-poc-runner", "Version": "$Latest"},
        "InstanceType": "r7gd.xlarge", "MinCount": 1, "MaxCount": 1, "UserData": ANY, "SubnetId": "subnet-a",
        "InstanceMarketOptions": {"MarketType": "spot", "SpotOptions": {
            "SpotInstanceType": "one-time", "InstanceInterruptionBehavior": "terminate"}},
        "TagSpecifications": [{"ResourceType": rt, "Tags": [
            {"Key": "Project", "Value": "sl-poc"}, {"Key": "Tier", "Value": "m"}, {"Key": "RunId", "Value": "r"},
            {"Key": "Name", "Value": "sl-poc-m"}]} for rt in ("instance", "volume")]})
    with st:
        got = _launch(c)
    assert got == launch.Launched("i-1", "spot", "subnet-a")


def _capacity_error(st):
    st.add_client_error("run_instances", "InsufficientInstanceCapacity")


def test_launch_falls_back_to_on_demand_once_when_no_az_has_spot():
    c, st = _ec2()
    st.add_response("describe_subnets", SUBNETS)
    _capacity_error(st)
    _capacity_error(st)
    st.add_response("run_instances", {"Instances": [{"InstanceId": "i-2"}]},
                    {k: ANY for k in ("LaunchTemplate", "InstanceType", "MinCount", "MaxCount", "UserData",
                                      "TagSpecifications")} | {"SubnetId": "subnet-a"})   # no InstanceMarketOptions
    with st:
        got = _launch(c)
    assert (got.instance_id, got.market) == ("i-2", "on-demand")


def test_launch_does_not_swallow_other_errors():
    c, st = _ec2()
    st.add_response("describe_subnets", SUBNETS)
    st.add_client_error("run_instances", "UnauthorizedOperation")
    with st, pytest.raises(ClientError, match="UnauthorizedOperation"):
        _launch(c)


def test_reap_filters_on_project_tag_and_live_states_then_terminates():
    c, st = _ec2()
    st.add_response("describe_instances", {"Reservations": [{"Instances": [{"InstanceId": "i-1"}, {"InstanceId": "i-2"}]}]},
                    {"Filters": [{"Name": "tag:Project", "Values": ["sl-poc"]},
                                 {"Name": "instance-state-name",
                                  "Values": ["pending", "running", "stopping", "stopped"]}]})
    st.add_response("terminate_instances", {}, {"InstanceIds": ["i-1", "i-2"]})
    with st:
        assert launch.reap(FakeSession(c)) == ["i-1", "i-2"]


def test_reap_with_nothing_running_terminates_nothing():
    c, st = _ec2()
    st.add_response("describe_instances", {"Reservations": []})
    with st:                                   # an unexpected terminate_instances call would raise
        assert launch.reap(FakeSession(c)) == []
        st.assert_no_pending_responses()


def test_wait_done_returns_marker_or_none():
    seen = iter([None, None, "rc=0"])
    assert launch.wait_done(lambda: next(seen), lambda: "running", timeout_s=100, sleep=lambda s: None) == "rc=0"
    t = iter(range(0, 1000, 40))
    assert launch.wait_done(lambda: None, lambda: "running", timeout_s=100, sleep=lambda s: None,
                            clock=lambda: next(t)) is None
    assert launch.wait_done(lambda: None, lambda: "terminated", timeout_s=100, sleep=lambda s: None) is None


def _s3_tier(sf=0.01):
    return Tier("t", sf, Ec2Runner("r7gd.large"), ("1GB",), 2, f"s3://bkt/tpcds/v2/sf={sf:g}", 60, 1)


def test_ensure_tpcds_writes_manifest_last_and_skips_when_present(tmp_path):
    s3, tier = FakeS3(), _s3_tier()
    m = ensure_tpcds(tier, str(tmp_path / "scratch"), s3=s3)
    assert s3.writes[-1] == "tpcds/v2/sf=0.01/_manifest.json" and len(s3.writes) > 24
    assert json.loads(s3.objects["tpcds/v2/sf=0.01/_manifest.json"])["row_counts"]["store_sales"] == m.row_counts["store_sales"]
    n = len(s3.writes)
    again = ensure_tpcds(tier, str(tmp_path / "scratch2"), s3=s3)
    assert again == m and len(s3.writes) == n and not (tmp_path / "scratch2").exists()


def test_ensure_tpcds_clears_files_left_by_a_crashed_run(tmp_path):
    s3 = FakeS3()
    s3.objects["tpcds/v2/sf=0.01/store_sales/stale_9.parquet"] = b"junk"        # no manifest: a crash
    ensure_tpcds(_s3_tier(), str(tmp_path / "scratch"), s3=s3)
    assert "tpcds/v2/sf=0.01/store_sales/stale_9.parquet" not in s3.objects


def test_pull_results_skips_files_already_local(tmp_path):
    s3 = FakeS3()
    s3.objects["results/run_id=a/results.jsonl"] = b"{}\n"
    s3.download_file = lambda b, k, dst: Path(dst).write_bytes(s3.objects[k])
    assert aws.pull_results(s3, "b", tmp_path) == 1
    assert aws.pull_results(s3, "b", tmp_path) == 0
    assert (tmp_path / "run_id=a/results.jsonl").read_text() == "{}\n"


def test_disabled_tiers_are_skipped_by_bench_all():
    tiers = load_tiers(ROOT / "tiers.yml", "1")
    assert [n for n, t in tiers.items() if t.enabled] == ["xs", "s", "m", "l", "taxi_xs"]
    assert not tiers["taxi_s"].enabled and not tiers["taxi_m"].enabled
    assert tiers["l"].runner == Ec2Runner("r7gd.xlarge") and tiers["l"].memory_limits == ("24GB", "12GB")
    assert tiers["m"].memory_limits == ("24GB", "4GB", "1GB", "512MB")


def test_runbook_policy_is_valid_json():
    text = (ROOT / "RUNBOOK.md").read_text()
    policy = json.loads(re.search(r"```json\n(.*?)```", text, re.S).group(1))
    assert policy["Version"] == "2012-10-17" and policy["Statement"]
