"""Validate the deployed feedback writer against Discourse's external ID limit."""

import ast
import hashlib
import json
import re
import sys
from types import SimpleNamespace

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

from datetime import datetime, timedelta, timezone

reply_nodes = [
    node for node in worker.body if (
        isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in {"FEEDBACK_TOPIC_ID", "FEEDBACK_OWNER"}
            for target in node.targets
        )
        or isinstance(node, ast.FunctionDef) and node.name in {"create_staff_reply", "find_staff_reply"}
    )
]
reply_posts = [{"id": 1, "topic_id": 81, "username": "staff-user", "raw": "Original feedback"}]

def reply_discourse(method, path, payload=None, params=None, **options):
    if path == "/c/3/show.json":
        return discourse_request(method, path, payload)
    if path == "/t/81.json":
        return {"id": 81, "category_id": 3, "tags": ["signal", "preview"],
                "post_stream": {"stream": [post["id"] for post in reply_posts]}}
    if path == "/t/81/posts.json":
        return {"post_stream": {"posts": [post for post in reply_posts if post["id"] in params["post_ids[]"]]}}
    assert (method, path) == ("POST", "/posts.json")
    post = {"id": len(reply_posts)+1, "topic_id": payload["topic_id"], "username": "staff-user", "raw": payload["raw"]}
    reply_posts.append(post)
    return post

namespace.update(discourse_request=reply_discourse, API_USERNAME="staff-user", datetime=datetime, timezone=timezone)
exec(compile(ast.Module(body=reply_nodes, type_ignores=[]), "worker.py", "exec"), namespace)
reply = namespace["create_staff_reply"]
reply_payload = {"topicId": "81", "recipient_user_id": "google:feedback-owner", "message": "Thanks!"}
reply_id = "33333333-3333-4333-8333-333333333333"
now = datetime.now(timezone.utc)
first = reply("preview", reply_id, reply_payload, now + timedelta(minutes=2))
assert first["message"] == "Thanks!"
assert first["recipient_user_id"] == "google:feedback-owner"
assert reply("preview", reply_id, reply_payload, now - timedelta(seconds=1)) == first
assert len(reply_posts) == 2
try:
    reply("production", reply_id, reply_payload, now + timedelta(minutes=2))
except ValueError:
    pass
else:
    raise AssertionError("Production cannot route to a preview feedback thread")
print("Signal staff replies are scoped to the originating environment and safe to replay")

staff_nodes = [
    node for node in worker.body if (
        isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in {"FEEDBACK_STAFF", "FEEDBACK_STAFF_TOPICS"}
            for target in node.targets
        )
        or isinstance(node, ast.FunctionDef) and node.name == "handle_staff_reply"
    )
]
published = []
notifications = []
namespace.update(json=json, timedelta=timedelta, log=lambda *_: None, commit=lambda *_: None,
                 publish=lambda *args, **_kwargs: published.append((args[3], args[4])))
exec(compile(ast.Module(body=staff_nodes, type_ignores=[]), "worker.py", "exec"), namespace)
envelope = {
    "spec_version": "async.request.v1", "request_id": reply_id, "client_id": "github:12345",
    "route": {"handler": "signal-preview-feedback-staff", "operation": "reply"},
    "options": {"reply_topic": "signal.preview.feedback.staff.responses.v1",
                "expires_at": (now + timedelta(minutes=2)).isoformat()},
    "metadata": {"operation_type": "signal.preview.feedback.staff.reply", "operation_version": "1.0.0"},
    "payload": reply_payload,
}
def send_notification(topic, **data):
    notifications.append((topic, data))
    return SimpleNamespace(get=lambda **_kwargs: None)

producer = SimpleNamespace(send=send_notification)
record = SimpleNamespace(topic="signal.preview.feedback.staff.requests.v1", value=json.dumps(envelope))
assert namespace["handle_staff_reply"](None, producer, record)
assert published == [("github:12345", "succeeded")]
assert notifications[0][0] == "signal.preview.feedback.reply-notifications.v1"
assert json.loads(notifications[0][1]["value"])["recipient_user_id"] == "google:feedback-owner"
record.value = json.dumps({**envelope, "client_id": "local:internal:staff"})
assert namespace["handle_staff_reply"](None, producer, record)
assert len(published) == len(notifications) == 1
