"""Stateful ECS handoff boundary shared by application and infrastructure tests."""
from copy import deepcopy
from types import SimpleNamespace

REPO = "123456789012.dkr.ecr.us-east-1.amazonaws.com/finbot-ingestion"
OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64


def definition(digest=OLD):
    return {"taskDefinitionArn": "old", "family": "finbot-ingestion", "networkMode": "awsvpc",
        "requiresCompatibilities": ["FARGATE"], "runtimePlatform": {"cpuArchitecture": "ARM64", "operatingSystemFamily": "LINUX"},
        "taskRoleArn": "task-role", "executionRoleArn": "execution-role", "cpu": "512", "memory": "1024",
        "containerDefinitions": [{"name": "ingestion", "essential": True, "image": REPO + "@" + digest,
            "user": "10001:10001", "readonlyRootFilesystem": True, "stopTimeout": 120,
            "healthCheck": {"startPeriod": 300, "command": ["CMD", "python", "-m", "finbot_ingestion.main", "--health-check"]},
            "environment": [{"name": "RUNTIME_SEC_STARTUP_QUIET_SECONDS", "value": "150"},
                {"name": "SEC_MAX_REQUESTS_PER_SECOND", "value": "5"}]}]}


class Clock:
    def __init__(self):
        self.now = 0
    def __call__(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds


class ECS:
    def __init__(self, *, count=1, failure=None):
        self.count, self.revision = count, "old"
        self.definitions = {"old": definition(), "baseline": definition()}
        self.definitions["baseline"]["taskDefinitionArn"] = "baseline"
        self.records = {"old-task": self.task("old-task", "old")} if count else {}
        self.trace, self.failure, self.failed = [], failure, False
        self.stopping_ticks = 0
        self.listed_empty_pages = 0

    def task(self, arn, revision):
        digest = self.definitions[revision]["containerDefinitions"][0]["image"].split("@")[1]
        return {"taskArn": arn, "taskDefinitionArn": revision, "lastStatus": "RUNNING", "healthStatus": "HEALTHY",
            "containers": [{"name": "ingestion", "imageDigest": digest, "healthStatus": "HEALTHY"}]}

    def describe_task_definition(self, taskDefinition):
        return {"taskDefinition": deepcopy(self.definitions[taskDefinition])}

    def describe_services(self, **kwargs):
        self.stopping_ticks += 1
        if self.stopping_ticks > 2 and self.failure != "never_stops":
            for task in self.records.values():
                if task["lastStatus"] == "STOPPING":
                    task["lastStatus"] = "STOPPED"
                    self.trace.append(("stopped", task["taskArn"]))
        rollout = "COMPLETED"
        if self.revision == "new" and self.count and self.failure == "circuit":
            rollout = "FAILED"
        return {"services": [{"status": "ACTIVE", "desiredCount": self.count, "taskDefinition": self.revision,
            "runningCount": sum(t["lastStatus"] == "RUNNING" for t in self.records.values()), "pendingCount": 0,
            "deploymentConfiguration": {"minimumHealthyPercent": 0, "maximumPercent": 100},
            "deployments": [{"status": "PRIMARY", "taskDefinition": self.revision, "rolloutState": rollout}]}]}

    def get_paginator(self, name):
        assert name == "list_tasks"
        def paginate(**kwargs):
            self.listed_empty_pages += 1
            yield {"taskArns": [], "nextToken": "more"}
            if kwargs["desiredStatus"] == "RUNNING":
                yield {"taskArns": [k for k, v in self.records.items() if v["lastStatus"] == "RUNNING"]}
            else:
                yield {"taskArns": [k for k, v in self.records.items() if v["lastStatus"] != "RUNNING"]}
        return SimpleNamespace(paginate=paginate)

    def describe_tasks(self, tasks, **kwargs):
        return {"tasks": [deepcopy(self.records[t]) for t in tasks]}

    def register_task_definition(self, **kwargs):
        self.trace.append(("register", "new"))
        self.definitions["new"] = {**deepcopy(kwargs), "taskDefinitionArn": "new"}
        return {"taskDefinition": deepcopy(self.definitions["new"])}

    def update_service(self, desiredCount, taskDefinition=None, **kwargs):
        self.trace.append(("update", desiredCount, taskDefinition))
        self.count = desiredCount
        if desiredCount == 0:
            self.stopping_ticks = 0
            for t in self.records.values():
                if t["lastStatus"] != "STOPPED":
                    t["lastStatus"] = "STOPPING"
        if taskDefinition:
            self.revision = taskDefinition
        if desiredCount:
            assert all(t["lastStatus"] == "STOPPED" for t in self.records.values()), "started before STOPPED"
            self.records[self.revision + "-task"] = self.task(self.revision + "-task", self.revision)
            if self.revision == "new" and self.failure == "wrong_digest":
                self.records["new-task"]["containers"][0]["imageDigest"] = OLD
            if self.revision == "new" and self.failure in ("lost_start_ack", "cancel") and not self.failed:
                self.failed = True
                if self.failure == "cancel":
                    raise KeyboardInterrupt()
                raise RuntimeError("lost acknowledgment")
        return {"service": {}}


class ECR:
    def describe_images(self, **kwargs):
        return {"imageDetails": [{"imageDigest": NEW,
            "imageManifestMediaType": "application/vnd.docker.distribution.manifest.v2+json"}]}

