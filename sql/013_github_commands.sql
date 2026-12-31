-- GitHub 원문 수집과 명령 실행 권한을 구분한다. 수집 계정에는 실행 함수 권한을 추가하지 않는다.
CREATE TABLE IF NOT EXISTS harness.command_cursor(repository_id bigint PRIMARY KEY REFERENCES harness.repository(github_repository_id),event_id bigint NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS harness.command_issue(
 repository_id bigint NOT NULL REFERENCES harness.repository(github_repository_id),issue_number integer NOT NULL,
 binding jsonb NOT NULL CHECK(jsonb_typeof(binding)='object'),updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(repository_id,issue_number));
CREATE TABLE IF NOT EXISTS harness.command_request(
 command_id uuid PRIMARY KEY,repository_id bigint NOT NULL REFERENCES harness.repository(github_repository_id),issue_number integer NOT NULL,
 source_kind text NOT NULL CHECK(source_kind IN('ISSUE','COMMENT','INTERNAL')),source_id text NOT NULL,
 action text NOT NULL,target text NOT NULL,source jsonb NOT NULL,
 status text NOT NULL DEFAULT 'RECEIVED' CHECK(status IN('RECEIVED','WAITING','RUNNING','DONE','REJECTED','NEEDS_REVIEW')),
 lease_token uuid,lease_owner uuid,lease_until timestamptz,attempts integer NOT NULL DEFAULT 0,
 available_at timestamptz NOT NULL DEFAULT clock_timestamp(),result jsonb,error_code text,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),finished_at timestamptz,
 UNIQUE(repository_id,source_kind,source_id));
CREATE INDEX IF NOT EXISTS command_ready ON harness.command_request(repository_id,status,available_at,created_at);
CREATE TABLE IF NOT EXISTS harness.command_event(
 event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,command_id uuid NOT NULL REFERENCES harness.command_request(command_id),
 event_type text NOT NULL,payload jsonb NOT NULL DEFAULT '{}',recorded_at timestamptz NOT NULL DEFAULT clock_timestamp());

CREATE OR REPLACE VIEW harness.command_work_status AS
 SELECT r.github_repository_id AS repository_id,
 COALESCE((SELECT max(event_id) FROM harness.github_event WHERE repository_id=r.github_repository_id),0) AS last_event_id,
 (SELECT max(received_at) FROM harness.github_event WHERE repository_id=r.github_repository_id) AS last_event_at,
 COALESCE((SELECT event_id FROM harness.command_cursor WHERE repository_id=r.github_repository_id),0) AS cursor_event_id,
 EXISTS(SELECT 1 FROM harness.command_request q WHERE q.repository_id=r.github_repository_id AND
  ((q.status IN('RECEIVED','WAITING') AND q.available_at<=clock_timestamp()) OR (q.status='RUNNING' AND q.lease_until<=clock_timestamp()))) AS ready_commands,
 EXISTS(SELECT 1 FROM harness.command_issue m JOIN harness.github_pull_request p ON p.repository_id=m.repository_id AND p.pr_number=(m.binding->>'pr_number')::integer
  WHERE m.repository_id=r.github_repository_id AND p.merged AND m.binding->>'merge_observed'='false') AS merged_work
 FROM harness.repository r;
GRANT SELECT ON harness.command_work_status TO harness_admin_readonly;

CREATE OR REPLACE FUNCTION harness.command_authorize(p_repo bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN IF NOT EXISTS(SELECT 1 FROM harness.execution_scope WHERE role_name=session_user AND repository_id=p_repo)
 THEN RAISE EXCEPTION 'COMMAND_REPOSITORY_SCOPE_REJECTED';END IF;END $f$;

CREATE OR REPLACE FUNCTION harness.command_events(p_repo bigint,p_since timestamptz,p_limit integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN
 PERFORM harness.command_authorize(p_repo);
 IF p_limit NOT BETWEEN 1 AND 200 THEN RAISE EXCEPTION 'COMMAND_LIMIT_INVALID';END IF;
 RETURN COALESCE((SELECT jsonb_agg(to_jsonb(e) ORDER BY event_id) FROM
  (SELECT event_id,event_type,event_action,issue_number,payload FROM harness.github_event
   WHERE repository_id=p_repo AND received_at>=p_since AND event_id>COALESCE((SELECT event_id FROM harness.command_cursor WHERE repository_id=p_repo),0)
   ORDER BY event_id LIMIT p_limit) e),'[]');
END $f$;
CREATE OR REPLACE FUNCTION harness.command_ack(p_repo bigint,p_event bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_authorize(p_repo);
 IF NOT EXISTS(SELECT 1 FROM harness.github_event WHERE repository_id=p_repo AND event_id=p_event) THEN RAISE EXCEPTION 'COMMAND_EVENT_SCOPE_INVALID';END IF;
 INSERT INTO harness.command_cursor VALUES(p_repo,p_event) ON CONFLICT(repository_id) DO UPDATE SET event_id=GREATEST(command_cursor.event_id,excluded.event_id);
END $f$;

CREATE OR REPLACE FUNCTION harness.command_enqueue(p_repo bigint,p_issue integer,p_id uuid,p_kind text,p_source_id text,p_action text,p_target text,p_source jsonb,p_created timestamptz) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE r harness.command_request;BEGIN
 PERFORM harness.command_authorize(p_repo);
 IF p_issue<1 OR p_kind NOT IN('ISSUE','COMMENT','INTERNAL') OR length(p_source_id) NOT BETWEEN 1 AND 180
 OR jsonb_typeof(p_source)<>'object' OR octet_length(p_source::text)>100000 OR p_action NOT IN(
 'PARENT_START','SPEC_PROPOSE','SPEC_ACCEPT','SPEC_REVISE','FEATURE_ACCEPT','FEATURE_REVISE','ANALYSIS_ACCEPT','ANALYSIS_REVISE','IMPLEMENT_START',
 'BEHAVIOR_GUIDE','BEHAVIOR_RECORD','RETROSPECTIVE_RECORD','INTEGRATION_RECORD','SPEC_PUBLISH','FEATURE_PROPOSE','FEATURE_MATERIALIZE','CHILD_START',
 'TASK_REGISTER','ANALYSIS_GENERATE','ANALYSIS_PUBLISH','PR_PREPARE','PR_PUBLISH','MERGE_SYNC','NOTICE')
 THEN RAISE EXCEPTION 'COMMAND_INPUT_INVALID';END IF;
 SELECT * INTO r FROM harness.command_request WHERE repository_id=p_repo AND source_kind=p_kind AND source_id=p_source_id;
 IF FOUND THEN
  IF r.issue_number<>p_issue OR r.action<>p_action OR r.target<>p_target OR r.source<>p_source THEN RAISE EXCEPTION 'COMMAND_SOURCE_CHANGED';END IF;
  RETURN to_jsonb(r);
 END IF;
 INSERT INTO harness.command_request(command_id,repository_id,issue_number,source_kind,source_id,action,target,source,created_at)
 VALUES(p_id,p_repo,p_issue,p_kind,p_source_id,p_action,p_target,p_source,COALESCE(p_created,clock_timestamp())) RETURNING * INTO r;
 INSERT INTO harness.command_event(command_id,event_type) VALUES(p_id,'RECEIVED');RETURN to_jsonb(r);
END $f$;
CREATE OR REPLACE FUNCTION harness.command_get(p_repo bigint,p_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_authorize(p_repo);RETURN (SELECT to_jsonb(r) FROM harness.command_request r WHERE repository_id=p_repo AND command_id=p_id);END $f$;
CREATE OR REPLACE FUNCTION harness.command_list(p_repo bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_authorize(p_repo);
 RETURN COALESCE((SELECT jsonb_agg(to_jsonb(r)) FROM (SELECT command_id,issue_number,source_kind,source_id,action,target,status,error_code,result,created_at,finished_at,lease_until FROM harness.command_request WHERE repository_id=p_repo ORDER BY created_at DESC LIMIT 100) r),'[]');END $f$;

CREATE OR REPLACE FUNCTION harness.command_claim(p_repo bigint,p_token uuid,p_owner uuid,p_ttl integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE r harness.command_request;BEGIN
 PERFORM harness.command_authorize(p_repo);IF p_ttl NOT BETWEEN 30 AND 300 THEN RAISE EXCEPTION 'COMMAND_LEASE_INVALID';END IF;
 PERFORM pg_advisory_xact_lock(p_repo);
 UPDATE harness.command_request SET status='NEEDS_REVIEW',error_code='COMMAND_LEASE_EXPIRED_NO_AUTO_RETRY',lease_token=NULL,lease_until=NULL
 WHERE repository_id=p_repo AND status='RUNNING' AND lease_until<=clock_timestamp();
 IF EXISTS(SELECT 1 FROM harness.command_request WHERE repository_id=p_repo AND status='RUNNING') THEN RETURN NULL;END IF;
 SELECT * INTO r FROM harness.command_request WHERE repository_id=p_repo AND status IN('RECEIVED','WAITING') AND available_at<=clock_timestamp()
 ORDER BY created_at,command_id FOR UPDATE SKIP LOCKED LIMIT 1;
 IF NOT FOUND THEN RETURN NULL;END IF;
 UPDATE harness.command_request SET status='RUNNING',lease_token=p_token,lease_owner=p_owner,lease_until=clock_timestamp()+make_interval(secs=>p_ttl),attempts=attempts+1
 WHERE command_id=r.command_id RETURNING * INTO r;
 INSERT INTO harness.command_event(command_id,event_type,payload) VALUES(r.command_id,'CLAIMED',jsonb_build_object('attempt',r.attempts));RETURN to_jsonb(r);
END $f$;
CREATE OR REPLACE FUNCTION harness.command_assert(p_repo bigint,p_id uuid,p_token uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_authorize(p_repo);
 IF NOT EXISTS(SELECT 1 FROM harness.command_request WHERE repository_id=p_repo AND command_id=p_id AND lease_token=p_token AND status='RUNNING' AND lease_until>clock_timestamp()) THEN RAISE EXCEPTION 'COMMAND_LEASE_LOST';END IF;END $f$;
CREATE OR REPLACE FUNCTION harness.command_heartbeat(p_repo bigint,p_id uuid,p_token uuid,p_ttl integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_assert(p_repo,p_id,p_token);IF p_ttl NOT BETWEEN 30 AND 300 THEN RAISE EXCEPTION 'COMMAND_LEASE_INVALID';END IF;
 UPDATE harness.command_request SET lease_until=clock_timestamp()+make_interval(secs=>p_ttl) WHERE command_id=p_id;END $f$;
CREATE OR REPLACE FUNCTION harness.command_finish(p_repo bigint,p_id uuid,p_token uuid,p_status text,p_result jsonb,p_error text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE item jsonb;BEGIN PERFORM harness.command_assert(p_repo,p_id,p_token);
 IF p_status NOT IN('DONE','REJECTED','NEEDS_REVIEW') OR octet_length(p_result::text)>120000 OR (p_error IS NOT NULL AND p_error!~'^[A-Z0-9_]{1,120}$') THEN RAISE EXCEPTION 'COMMAND_RESULT_INVALID';END IF;
 UPDATE harness.command_request SET status=p_status,result=p_result,error_code=p_error,finished_at=clock_timestamp(),lease_token=NULL,lease_until=NULL WHERE command_id=p_id;
 INSERT INTO harness.command_event(command_id,event_type,payload) VALUES(p_id,p_status,jsonb_build_object('error',p_error));
 IF p_result ? 'followups' THEN
  IF jsonb_typeof(p_result->'followups')<>'array' OR jsonb_array_length(p_result->'followups')>24 THEN RAISE EXCEPTION 'COMMAND_FOLLOWUP_INVALID';END IF;
  FOR item IN SELECT * FROM jsonb_array_elements(p_result->'followups') LOOP
   PERFORM harness.command_enqueue(p_repo,(item->>'issue_number')::integer,(item->>'command_id')::uuid,'INTERNAL',item->>'source_id',item->>'action',COALESCE(item->>'target',''),
    jsonb_build_object('parent_command',p_id,'parameters',item->'parameters'),clock_timestamp());
  END LOOP;
 END IF;
END $f$;
CREATE OR REPLACE FUNCTION harness.command_defer(p_repo bigint,p_id uuid,p_token uuid,p_reason text,p_seconds integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_assert(p_repo,p_id,p_token);
 IF p_seconds NOT BETWEEN 10 AND 3600 OR p_reason!~'^COMMAND_[A-Z0-9_]{1,100}$' THEN RAISE EXCEPTION 'COMMAND_WAIT_INVALID';END IF;
 UPDATE harness.command_request SET status='WAITING',error_code=p_reason,available_at=clock_timestamp()+make_interval(secs=>p_seconds),lease_token=NULL,lease_until=NULL WHERE command_id=p_id;END $f$;
CREATE OR REPLACE FUNCTION harness.command_issue(p_repo bigint,p_issue integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_authorize(p_repo);RETURN (SELECT binding FROM harness.command_issue WHERE repository_id=p_repo AND issue_number=p_issue);END $f$;
CREATE OR REPLACE FUNCTION harness.command_bind(p_repo bigint,p_issue integer,p_binding jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE old jsonb;BEGIN PERFORM harness.command_authorize(p_repo);
 IF jsonb_typeof(p_binding)<>'object' OR p_binding->>'role' NOT IN('PARENT','CHILD') OR octet_length(p_binding::text)>12000 THEN RAISE EXCEPTION 'COMMAND_BINDING_INVALID';END IF;
 SELECT binding INTO old FROM harness.command_issue WHERE repository_id=p_repo AND issue_number=p_issue FOR UPDATE;
 IF old IS NOT NULL AND (old->>'role'<>p_binding->>'role' OR old->>'parent_issue' IS DISTINCT FROM p_binding->>'parent_issue'
  OR old->>'feature_version' IS DISTINCT FROM p_binding->>'feature_version') THEN RAISE EXCEPTION 'COMMAND_ISSUE_BINDING_CHANGED';END IF;
 INSERT INTO harness.command_issue VALUES(p_repo,p_issue,p_binding,clock_timestamp()) ON CONFLICT(repository_id,issue_number) DO UPDATE SET binding=excluded.binding,updated_at=clock_timestamp();END $f$;
CREATE OR REPLACE FUNCTION harness.command_managed(p_repo bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN PERFORM harness.command_authorize(p_repo);RETURN COALESCE((SELECT jsonb_agg(jsonb_build_object('issue_number',issue_number,'binding',binding)) FROM harness.command_issue WHERE repository_id=p_repo),'[]');END $f$;

REVOKE ALL ON harness.command_cursor,harness.command_issue,harness.command_request,harness.command_event FROM PUBLIC;
DO $f$ DECLARE r record;BEGIN FOR r IN SELECT p.oid::regprocedure AS name FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='harness' AND p.proname LIKE 'command_%' LOOP EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',r.name);END LOOP;END $f$;
GRANT EXECUTE ON FUNCTION harness.command_events(bigint,timestamptz,integer),harness.command_ack(bigint,bigint),harness.command_enqueue(bigint,integer,uuid,text,text,text,text,jsonb,timestamptz),harness.command_get(bigint,uuid),harness.command_list(bigint),harness.command_claim(bigint,uuid,uuid,integer),harness.command_assert(bigint,uuid,uuid),harness.command_heartbeat(bigint,uuid,uuid,integer),harness.command_finish(bigint,uuid,uuid,text,jsonb,text),harness.command_defer(bigint,uuid,uuid,text,integer),harness.command_issue(bigint,integer),harness.command_bind(bigint,integer,jsonb),harness.command_managed(bigint) TO harness_task_runner;
