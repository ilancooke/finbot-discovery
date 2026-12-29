"""Offline comparison of private, original CloudFormation templates for the rename."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from scripts.delivery_core import FILINGS, DISCOVERY, Blocked, canonical, require, subject_for

ROLES = {
    "runtime": {"ReleaseRoleCAEFCF19": "production"},
    "access": {"PlanDAF4E53A": "production-plan", "InfrastructureE3CED866": "production-infrastructure"},
}
AUD = "token.actions.githubusercontent.com:aud"
SUB = "token.actions.githubusercontent.com:sub"


def check_templates(kind, before, after):
    """Compare in chronological forward order, even when reviewing a reversal."""
    expected = deepcopy(before)
    for logical, environment in ROLES[kind].items():
        role = expected["Resources"][logical]
        require(role["Type"] == "AWS::IAM::Role", "unexpected_resource")
        statements = role["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        require(len(statements) == 1, "unexpected_trust")
        statement = statements[0]
        suffix = ":environment:" + environment
        require(statement["Effect"] == "Allow" and statement["Action"] == "sts:AssumeRoleWithWebIdentity"
                and set(statement["Principal"]) == {"Federated"}
                and statement["Condition"] == {"StringEquals": {
                    AUD: "sts.amazonaws.com", SUB: subject_for(FILINGS) + suffix}}, "unexpected_trust")
        statement["Condition"]["StringEquals"][SUB] = subject_for(DISCOVERY) + suffix
    require(canonical(expected) == canonical(after), "unexpected_template_change")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for kind in ROLES:
        parser.add_argument("--" + kind, type=Path, nargs=2, required=True, metavar=("FILINGS", "DISCOVERY"))
    args = parser.parse_args()
    try:
        for kind in ROLES:
            check_templates(kind, *(json.loads(path.read_text()) for path in getattr(args, kind)))
    except (Blocked, KeyError, TypeError, ValueError, OSError):
        parser.error("Template check failed. Review both private template pairs.")
    print("Only the three expected OIDC subject strings differ.")


if __name__ == "__main__":
    main()
