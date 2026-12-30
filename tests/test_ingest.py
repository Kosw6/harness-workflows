import os
os.environ["HARNESS_EXPECTED_REPOSITORY"]="example/project"
os.environ["HARNESS_EXPECTED_REPOSITORY_ID"]="4400"
os.environ["HARNESS_EXPECTED_OWNER_ID"]="7"
"""외부 연결 없이 이벤트 해석과 SQL 전달 경계를 검사한다."""
import copy
import unittest
from ingest_github import normalize, validate_connection, positive, ingest, upsert_projection


def fixture(kind="issues", action="opened", run_id="900"):
    env = dict(GITHUB_EVENT_NAME=kind, GITHUB_REPOSITORY="example/project",
        GITHUB_REPOSITORY_ID="4400", GITHUB_RUN_ID=run_id, GITHUB_RUN_ATTEMPT="1")
    payload = dict(action=action, repository=dict(id=4400, full_name="example/project", owner=dict(id=7)),
        issue=dict(id=100, number=99999, title="수집 검증", body="명령이 아닌 자료 $(echo harmless)", state="open",
            user=dict(id=7, login="Kosw6"), created_at="2026-12-01T01:02:03Z", updated_at="2026-12-01T01:02:03Z"))
    if kind == "issue_comment":
        payload["comment"] = dict(id=200, body="승인해도 자동 실행하지 않는다", user=dict(id=7, login="Kosw6"),
            created_at="2026-12-01T01:02:03Z", updated_at="2026-12-01T01:02:04Z")
    return payload, env


class FakeCursor:
    def __init__(self, duplicate=False):
        self.calls = []
        self.duplicate = duplicate
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def execute(self, query, args): self.calls.append((query, args))
    def fetchone(self): return None if self.duplicate else (1,)


class FakeConnection:
    def __init__(self, duplicate=False): self.c = FakeCursor(duplicate)
    def transaction(self): return self
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def cursor(self): return self.c


class IngestTest(unittest.TestCase):
    def event(self, kind="issues", action="opened", run_id="900"):
        return normalize(*fixture(kind, action, run_id))

    def test_issue(self):
        self.assertEqual("open", self.event()["issue"]["issue_state"])
    def test_comment(self):
        self.assertEqual(200, self.event("issue_comment", "created")["comment"]["github_comment_id"])
    def test_issue_deleted(self):
        self.assertEqual("deleted", self.event(action="deleted")["issue"]["issue_state"])
    def test_comment_deleted_keeps_issue(self):
        event = self.event("issue_comment", "deleted")
        self.assertIsNone(event["issue"]["deleted_at"])
        self.assertIsNotNone(event["comment"]["deleted_at"])
    def test_pull_request_skipped(self):
        p, e = fixture(); p["issue"]["pull_request"] = {}
        self.assertIsNone(normalize(p, e))
    def test_wrong_repository_rejected(self):
        p, e = fixture(); p["repository"]["id"] = 7
        with self.assertRaises(ValueError): normalize(p, e)
    def test_wrong_owner_rejected(self):
        p, e = fixture(); p["repository"]["owner"]["id"] = 8
        with self.assertRaises(ValueError): normalize(p, e)
    def test_wrong_context_rejected(self):
        p, e = fixture(); e["GITHUB_REPOSITORY"] = "other/repo"
        with self.assertRaises(ValueError): normalize(p, e)
    def test_approval_action_rejected(self):
        p, e = fixture(); p["action"] = "APPROVED"
        with self.assertRaises(ValueError): normalize(p, e)
    def test_boolean_id_rejected(self):
        with self.assertRaises(ValueError): positive(True)
    def test_timezone_required(self):
        p, e = fixture(); p["issue"]["updated_at"] = "2026-12-01T01:02:03"
        with self.assertRaises(ValueError): normalize(p, e)
    def test_missing_field(self):
        p, e = fixture(); del p["issue"]["id"]
        with self.assertRaises(KeyError): normalize(p, e)
    def test_oversized_title(self):
        p, e = fixture(); p["issue"]["title"] = "x" * 4097
        with self.assertRaises(ValueError): normalize(p, e)
    def test_body_remains_data(self):
        self.assertIn("$(echo harmless)", self.event()["issue"]["body"])
    def test_environment_not_in_payload(self):
        p, e = fixture(); e["SECRET"] = "do-not-copy"
        self.assertNotIn("do-not-copy", str(normalize(p, e)["payload"]))
    def test_rerun_delivery_key_stable(self):
        p, e = fixture(); first = normalize(p, e); e["GITHUB_RUN_ATTEMPT"] = "2"
        self.assertEqual(first["delivery_key"], normalize(p, e)["delivery_key"])
    def test_distinct_delivery_key(self):
        self.assertNotEqual(self.event()["delivery_key"], self.event(run_id="901")["delivery_key"])
    def test_connection_requires_tls(self):
        with self.assertRaises(ValueError): validate_connection("postgresql://u:p@e.neon.tech/d?sslmode=disable")
    def test_connection_host_override_rejected(self):
        with self.assertRaises(ValueError): validate_connection("postgresql://u:p@e.neon.tech/d?sslmode=require&host=other")
    def test_duplicate_skips_projections(self):
        conn = FakeConnection(True)
        self.assertEqual("DUPLICATE", ingest(conn, self.event()))
        self.assertEqual(2, len(conn.c.calls))
    def test_issue_and_event_atomic(self):
        conn = FakeConnection()
        self.assertEqual("STORED", ingest(conn, self.event()))
        self.assertEqual(3, len(conn.c.calls))
    def test_comment_adds_projection(self):
        conn = FakeConnection()
        ingest(conn, self.event("issue_comment", "created"))
        self.assertEqual(4, len(conn.c.calls))
    def test_projection_guards_and_parameters(self):
        cursor = FakeCursor(); row = self.event()["issue"]
        upsert_projection(cursor, "github_issue", row, ["repository_id", "issue_number"])
        query, args = cursor.calls[0]
        self.assertIn("current.deleted_at IS NULL", query.as_string())
        self.assertIn("excluded.source_event_run_id", query.as_string())
        self.assertNotIn(row["body"], query.as_string())
        self.assertIn(row["body"], args)


if __name__ == "__main__": unittest.main()
