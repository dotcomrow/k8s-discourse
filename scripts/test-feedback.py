"""Validate the deployed feedback writer against Discourse's external ID limit."""

import ast
import hashlib
import re
import sys

worker = ast.parse(sys.stdin.read())
names = {"STAFF_CATEGORY_ID", "FEEDBACK_KINDS", "UUID_V4"}
definitions = [
    node for node in worker.body
    if (isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id in names for target in node.targets
    )) or (isinstance(node, ast.FunctionDef) and node.name == "create_feedback")
]
topics = {}


def discourse_request(method, path, payload=None, **_options):
    if path == "/c/3/show.json":
        return {"category": {"slug": "staff", "read_restricted": True,
                             "group_permissions": [{"group_name": "staff"}]}}
    if path.startswith("/t/external_id/"):
        return topics.get(path)
    if method == "POST" and path == "/posts.json":
        external_id = payload["external_id"]
        assert len(external_id) <= 50, "Discourse would reject this external ID"
        topic = {"id": len(topics) + 1, "category_id": payload["category"], "tags": payload["tags"]}
        topics[f"/t/external_id/{external_id}.json"] = topic
        return {"topic_id": topic["id"]}
    return next(topic for topic in topics.values() if path == f"/t/{topic['id']}.json")


namespace = {"hashlib": hashlib, "re": re, "discourse_request": discourse_request}
exec(compile(ast.Module(body=definitions, type_ignores=[]), "worker.py", "exec"), namespace)
create_feedback = namespace["create_feedback"]
payload = {"submissionId": "22222222-2222-4222-8222-222222222222",
           "kind": "feedback", "subject": "Test submission", "message": "A message for the Signal team."}

for index, channel in enumerate(("preview", "production"), start=1):
    expected_receipt = {"reference": str(index)}
    assert create_feedback(channel, "google:test-user", payload) == expected_receipt
    assert create_feedback(channel, "google:test-user", payload) == expected_receipt
    assert len(topics) == index
    assert list(topics.values())[-1]["tags"] == ["signal", channel]

print("Signal feedback IDs are valid, stable for retries, and distinct per environment")
