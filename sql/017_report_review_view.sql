-- 고정 도움말 동작만 추가한다. 기존 함수 서명과 실행 권한은 유지한다.
CREATE OR REPLACE FUNCTION harness.command_enqueue(p_repo bigint,p_issue integer,p_id uuid,p_kind text,p_source_id text,p_action text,p_target text,p_source jsonb,p_created timestamptz) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE r harness.command_request;BEGIN
 PERFORM harness.command_authorize(p_repo);
 IF p_issue<1 OR p_kind NOT IN('ISSUE','COMMENT','INTERNAL') OR length(p_source_id) NOT BETWEEN 1 AND 180
 OR jsonb_typeof(p_source)<>'object' OR octet_length(p_source::text)>100000 OR p_action NOT IN(
 'REPORT_REGENERATE','HELP','PARENT_START','SPEC_PROPOSE','SPEC_ACCEPT','SPEC_REVISE','FEATURE_ACCEPT','FEATURE_REVISE','ANALYSIS_ACCEPT','ANALYSIS_REVISE','IMPLEMENT_START',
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

-- 완료된 RESEARCH 산출물의 표현 변경을 별도 개발자 요청과 추가 전용 이력으로 연결한다.
CREATE TABLE IF NOT EXISTS harness.execution_delivery_revision (
 repository_id bigint NOT NULL, revision_id uuid NOT NULL, task_id text NOT NULL,
 request_comment_id bigint NOT NULL, request_body text NOT NULL,
 previous_delivery jsonb NOT NULL, new_head_sha text NOT NULL CHECK(new_head_sha~'^[a-f0-9]{40}$'),
 new_proof_sha256 text NOT NULL CHECK(new_proof_sha256~'^[a-f0-9]{64}$'), actor_id bigint NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(repository_id,revision_id),
 FOREIGN KEY(repository_id,task_id) REFERENCES harness.execution_delivery(repository_id,task_id)
);
ALTER TABLE harness.execution_delivery_revision ENABLE ROW LEVEL SECURITY;
CREATE OR REPLACE VIEW harness.execution_delivery_revision_status AS SELECT * FROM harness.execution_delivery_revision;
GRANT SELECT ON harness.execution_delivery_revision_status TO harness_admin_readonly;
CREATE OR REPLACE FUNCTION harness.queue_revise_pr(p_repo bigint,p_task text,p_run text,p_plan text,p_pr integer,
 p_old_sha text,p_old_proof text,p_new_sha text,p_new_proof text,p_comment bigint,p_body text,p_revision uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE prior harness.execution_delivery; audit harness.execution_delivery_revision;
 source harness.github_comment; proposal harness.analysis_proposal; expected text;
BEGIN
 PERFORM harness.queue_authorize(p_repo);
 IF p_new_sha!~'^[a-f0-9]{40}$' OR p_new_proof!~'^[a-f0-9]{64}$' OR p_new_sha=p_old_sha
 OR p_body IS NULL OR p_revision IS NULL THEN RAISE EXCEPTION 'PR_REVISION_INPUT_INVALID';END IF;
 SELECT * INTO source FROM harness.github_comment WHERE repository_id=p_repo AND github_comment_id=p_comment;
 IF NOT FOUND OR source.deleted_at IS NOT NULL OR source.body<>p_body OR source.source_created_at<>source.source_updated_at
 OR NOT EXISTS(SELECT 1 FROM harness.execution_scope WHERE role_name=session_user AND repository_id=p_repo AND owner_user_id=source.author_id)
 OR NOT EXISTS(SELECT 1 FROM harness.execution_task WHERE repository_id=p_repo AND task_id=p_task AND run_id=p_run
   AND issue_number=source.issue_number AND local_state='REVIEW_READY') THEN RAISE EXCEPTION 'PR_REVISION_REQUEST_INVALID';END IF;
 SELECT * INTO proposal FROM harness.analysis_proposal WHERE repository_id=p_repo AND issue_number=source.issue_number
 ORDER BY analysis_number DESC LIMIT 1;
 expected='#하네스보고서재생성 A'||CASE WHEN proposal.analysis_number<10 THEN '0' ELSE '' END||proposal.analysis_number::text;
 IF proposal.run_id IS DISTINCT FROM p_run OR proposal.plan_sha256 IS DISTINCT FROM p_plan
 OR btrim(split_part(p_body,E'\n',1),E' \t\r') IS DISTINCT FROM expected
 OR length(btrim(substr(p_body,length(split_part(p_body,E'\n',1))+2)))<1 THEN RAISE EXCEPTION 'PR_REVISION_ANALYSIS_CHANGED';END IF;
 SELECT * INTO audit FROM harness.execution_delivery_revision WHERE repository_id=p_repo AND revision_id=p_revision;
 IF FOUND THEN
  IF audit.task_id<>p_task OR audit.request_comment_id<>p_comment OR audit.request_body<>p_body
  OR audit.new_head_sha<>p_new_sha OR audit.new_proof_sha256<>p_new_proof
  OR audit.previous_delivery->>'head_sha'<>p_old_sha OR audit.previous_delivery->>'proof_sha256'<>p_old_proof
  THEN RAISE EXCEPTION 'PR_REVISION_ID_REUSED';END IF;
  RETURN;
 END IF;
 SELECT * INTO prior FROM harness.execution_delivery WHERE repository_id=p_repo AND task_id=p_task FOR UPDATE;
 IF NOT FOUND OR (prior.run_id,prior.plan_sha256,prior.pr_number,prior.head_sha,prior.proof_sha256)
 IS DISTINCT FROM (p_run,p_plan,p_pr,p_old_sha,p_old_proof) THEN RAISE EXCEPTION 'PR_REVISION_BINDING_CHANGED';END IF;
 INSERT INTO harness.execution_delivery_revision(repository_id,revision_id,task_id,request_comment_id,request_body,
  previous_delivery,new_head_sha,new_proof_sha256,actor_id)
 VALUES(p_repo,p_revision,p_task,p_comment,p_body,to_jsonb(prior),p_new_sha,p_new_proof,source.author_id);
 UPDATE harness.execution_delivery SET head_sha=p_new_sha,proof_sha256=p_new_proof
 WHERE repository_id=p_repo AND task_id=p_task;
END $f$;
REVOKE ALL ON FUNCTION harness.queue_revise_pr(bigint,text,text,text,integer,text,text,text,text,bigint,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION harness.queue_revise_pr(bigint,text,text,text,integer,text,text,text,text,bigint,text,uuid) TO harness_task_runner;
