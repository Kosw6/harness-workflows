"""GitHub 메타데이터만 수집한다. 승인 해석, 명령 실행, Codex 호출은 하지 않는다."""
import json
import os
import sys
import time
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

REPOSITORY_ID = int(os.environ.get("HARNESS_EXPECTED_REPOSITORY_ID", "0"))
OWNER_ID = int(os.environ.get("HARNESS_EXPECTED_OWNER_ID", "0"))
REPOSITORY = os.environ.get("HARNESS_EXPECTED_REPOSITORY", "")
ACTIONS = {"issues": {"opened", "edited", "closed", "reopened", "deleted"},
           "issue_comment": {"created", "edited", "deleted"}}


def positive(value):
    if isinstance(value, bool) or not str(value).isdigit() or int(value) <= 0:
        raise ValueError("POSITIVE_ID_REQUIRED")
    return int(value)


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("TIMEZONE_REQUIRED")
    return result


def text(value, limit):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
        raise ValueError("TEXT_INVALID_OR_TOO_LARGE")
    return value


def normalize(payload, env):
    """신뢰하는 저장소 ID와 이벤트 형식을 확인하고 SQL에 넣을 자료만 만든다."""
    kind = env["GITHUB_EVENT_NAME"]
    if kind not in ACTIONS or payload.get("action") not in ACTIONS[kind]:
        raise ValueError("UNSUPPORTED_EVENT")
    repo = payload["repository"]
    if (positive(repo["id"]) != REPOSITORY_ID
        or positive(repo["owner"]["id"]) != OWNER_ID
        or repo["full_name"] != REPOSITORY
        or env["GITHUB_REPOSITORY"] != REPOSITORY
        or positive(env["GITHUB_REPOSITORY_ID"]) != REPOSITORY_ID):
        raise ValueError("REPOSITORY_NOT_ALLOWED")
    issue = payload["issue"]
    if "pull_request" in issue:
        return None
    number = positive(issue["number"])
    run_id = positive(env["GITHUB_RUN_ID"])
    action = payload["action"]
    deleted = datetime.now(timezone.utc) if action == "deleted" else None
    user = issue.get("user") or {}
    issue_row = dict(repository_id=REPOSITORY_ID, issue_number=number,
        github_issue_id=positive(issue["id"]), title=text(issue["title"], 4096),
        body=text(issue.get("body"), 1_000_000), issue_state=issue["state"],
        author_id=user.get("id"), author_login=user.get("login"),
        source_created_at=timestamp(issue["created_at"]),
        source_updated_at=timestamp(issue["updated_at"]),
        deleted_at=deleted if kind == "issues" else None, source_event_run_id=run_id)
    if issue_row["issue_state"] not in {"open", "closed"}:
        raise ValueError("ISSUE_STATE_INVALID")
    if issue_row["deleted_at"]:
        issue_row["issue_state"] = "deleted"
    comment_row = None
    if kind == "issue_comment":
        comment = payload["comment"]
        author = comment.get("user") or {}
        comment_row = dict(repository_id=REPOSITORY_ID, issue_number=number,
            github_comment_id=positive(comment["id"]),
            author_id=positive(author["id"]) if author.get("id") else 0,
            author_login=text(author.get("login") or "[unknown]", 256),
            body=text(comment.get("body"), 1_000_000),
            source_created_at=timestamp(comment["created_at"]),
            source_updated_at=timestamp(comment["updated_at"]),
            deleted_at=deleted, source_event_run_id=run_id)
    # API 이벤트의 필요한 메타데이터만 보존한다. 실행 환경과 인증값은 넣지 않는다.
    audit = {key: payload[key] for key in ("action", "issue", "comment", "changes", "sender") if key in payload}
    audit["repository"] = {"id": REPOSITORY_ID, "full_name": REPOSITORY, "owner": {"id": OWNER_ID}}
    return dict(issue=issue_row, comment=comment_row, payload=audit,
        delivery_key=f"github-actions:{REPOSITORY_ID}:{run_id}",
        event_type=kind, event_action=action, workflow_run_id=run_id,
        workflow_run_attempt=positive(env["GITHUB_RUN_ATTEMPT"]))


def validate_connection(value):
    parsed = urlsplit(value)
    query = dict(parse_qsl(parsed.query))
    if (parsed.scheme not in {"postgres", "postgresql"}
        or not (parsed.hostname or "").endswith(".neon.tech")
        or parsed.port not in {None, 5432} or not re.fullmatch(r"harness_ingest_[a-z0-9_]+",parsed.username or "") or not parsed.password
        or not parsed.path.strip("/") or parsed.fragment
        or query.get("sslmode") not in {"require", "verify-ca", "verify-full"}
        or set(query) - {"sslmode", "channel_binding", "connect_timeout", "application_name"}):
        raise ValueError("NEON_TLS_CONNECTION_REQUIRED")
    return value


def upsert_projection(cursor, table, row, key):
    """오래된 이벤트가 최신 내용 또는 삭제 표식을 되돌리지 않게 저장한다."""
    from psycopg import sql
    columns = list(row)
    query = sql.SQL("""INSERT INTO harness.{table} AS current ({columns}) VALUES ({values})
        ON CONFLICT ({key}) DO UPDATE SET {updates}
        WHERE current.deleted_at IS NULL AND (
          excluded.deleted_at IS NOT NULL OR
          (excluded.source_updated_at, excluded.source_event_run_id) >=
          (current.source_updated_at, current.source_event_run_id))""").format(
        table=sql.Identifier(table), columns=sql.SQL(",").join(map(sql.Identifier, columns)),
        values=sql.SQL(",").join(sql.Placeholder() for _ in columns),
        key=sql.SQL(",").join(map(sql.Identifier, key)),
        updates=sql.SQL(",").join(sql.SQL("{} = excluded.{}").format(sql.Identifier(c), sql.Identifier(c))
            for c in columns if c not in key) + sql.SQL(",recorded_at=now()"))
    cursor.execute(query, [row[c] for c in columns])


def ingest(connection, event):
    """이벤트 이력과 현재 표시 데이터를 같은 트랜잭션에 저장한다."""
    from psycopg.types.json import Jsonb
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO harness.repository (github_repository_id, full_name) VALUES (%s,%s) "
                "ON CONFLICT (github_repository_id) DO UPDATE SET full_name=excluded.full_name",
                (REPOSITORY_ID, REPOSITORY))
            cursor.execute("""INSERT INTO harness.github_event
                (repository_id,delivery_key,event_type,event_action,issue_number,github_comment_id,
                 workflow_run_id,workflow_run_attempt,payload)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (delivery_key) DO NOTHING RETURNING event_id""",
                (REPOSITORY_ID, event["delivery_key"], event["event_type"], event["event_action"],
                 event["issue"]["issue_number"], (event["comment"] or {}).get("github_comment_id"),
                 event["workflow_run_id"], event["workflow_run_attempt"], Jsonb(event["payload"])))
            if cursor.fetchone() is None:
                return "DUPLICATE"
            upsert_projection(cursor, "github_issue", event["issue"], ["repository_id", "issue_number"])
            if event["comment"]:
                upsert_projection(cursor, "github_comment", event["comment"], ["repository_id", "github_comment_id"])
    return "STORED"


def main():
    import psycopg
    try:
        path = Path(os.environ["GITHUB_EVENT_PATH"])
        if path.stat().st_size > 2_000_000:
            raise ValueError("EVENT_TOO_LARGE")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if os.environ['GITHUB_EVENT_NAME']=='workflow_dispatch' and payload.get('inputs',{}).get('issue_number'):
            from shared.issue_snapshot import snapshot_issue
            return snapshot_issue(payload,os.environ)
        kind = os.environ['GITHUB_EVENT_NAME']
        is_pr = kind in {'pull_request_target','pull_request_review','pull_request_review_comment','workflow_dispatch'} or (
            kind == 'issue_comment' and 'pull_request' in payload.get('issue', {}))
        store = ingest
        if is_pr:
            import ingest_pr
            number = ingest_pr.event_number(payload, os.environ)
            snapshot = ingest_pr.collect(ingest_pr.api_getter(os.environ['GITHUB_TOKEN']), number)
            event = ingest_pr.normalize(payload, os.environ, snapshot)
            store = ingest_pr.ingest
        else:
            event = normalize(payload, os.environ)
        if event is None:
            print("SKIPPED_PULL_REQUEST")
            return 0
        dsn = validate_connection(os.environ["HARNESS_NEON_INGEST_URL"])
        for attempt in range(3):
            try:
                with psycopg.connect(dsn, connect_timeout=10, application_name="github-harness-ingest") as conn:
                    result = store(conn, event)
                number = event['pr']['pr_number'] if is_pr else event['issue']['issue_number']
                print(json.dumps({"result":result, "number":number,
                    "type":event["event_type"], "action":event["event_action"]}))
                return 0
            except (psycopg.OperationalError, psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
    except Exception:
        # DB 오류에는 접속 정보나 SQL 값이 포함될 수 있어 원문을 로그에 쓰지 않는다.
        print("GITHUB_NEON_INGEST_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
