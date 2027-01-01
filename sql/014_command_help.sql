-- 고정 도움말 동작만 추가한다. 기존 함수 서명과 실행 권한은 유지한다.
CREATE OR REPLACE FUNCTION harness.command_enqueue(p_repo bigint,p_issue integer,p_id uuid,p_kind text,p_source_id text,p_action text,p_target text,p_source jsonb,p_created timestamptz) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE r harness.command_request;BEGIN
 PERFORM harness.command_authorize(p_repo);
 IF p_issue<1 OR p_kind NOT IN('ISSUE','COMMENT','INTERNAL') OR length(p_source_id) NOT BETWEEN 1 AND 180
 OR jsonb_typeof(p_source)<>'object' OR octet_length(p_source::text)>100000 OR p_action NOT IN(
 'HELP','PARENT_START','SPEC_PROPOSE','SPEC_ACCEPT','SPEC_REVISE','FEATURE_ACCEPT','FEATURE_REVISE','ANALYSIS_ACCEPT','ANALYSIS_REVISE','IMPLEMENT_START',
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
