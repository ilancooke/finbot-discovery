"""Offline repository cutover checks for both stack owners and the active pin."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts import delivery_core as core, deliver, image_manifest, transition_policy, delivery_aws
from scripts.check_repository_rename import AUD, SUB, ROLES, check_templates


def test_active_identity_matches_runtime_and_ci(monkeypatch):
    config = Path(__file__).resolve().parents[2] / "infra/cdk/config.prod.json"
    assert json.loads(config.read_text())["github_subject"] == core.SUBJECT + ":environment:production"
    assert delivery_aws.SUBJECT == transition_policy.SUBJECT == core.SUBJECT
    assert deliver.REPOSITORY == image_manifest.REPOSITORY == transition_policy.REPOSITORY == core.REPOSITORY
    for name in {core.FILINGS, core.DISCOVERY, "other/finbot-discovery"} - {core.REPOSITORY}:
        monkeypatch.setenv("GITHUB_REPOSITORY", name)
        with pytest.raises(core.Blocked, match="wrong_repository"):
            image_manifest.main()
        with pytest.raises(core.Blocked, match="untrusted_workflow"):
            deliver.verify_github("a"*40)


@pytest.mark.parametrize("kind", ["runtime", "access"])
def test_template_change_is_subject_only(kind):
    def template(repo):
        resources = {}
        for name, env in ROLES[kind].items():
            claims = {AUD: "sts.amazonaws.com", SUB: core.subject_for(repo) + ":environment:" + env}
            statement = dict(Effect="Allow", Action="sts:AssumeRoleWithWebIdentity",
                             Principal={"Federated": "provider"}, Condition={"StringEquals": claims})
            resources[name] = {"Type": "AWS::IAM::Role", "Properties": {
                "AssumeRolePolicyDocument": {"Statement": [statement]}}}
        return {"Resources": resources}

    before, after = template(core.FILINGS), template(core.DISCOVERY)
    check_templates(kind, before, after)
    for invalid in (before, dict(after, Outputs={"Extra": {}})):
        with pytest.raises(core.Blocked):
            check_templates(kind, before, invalid)
    changed = deepcopy(after)
    role = next(iter(changed["Resources"].values()))
    claims = role["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]["StringEquals"]
    claims[SUB] = "*"
    with pytest.raises(core.Blocked):
        check_templates(kind, before, changed)
