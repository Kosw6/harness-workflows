-- 요구사항과 분해안, 단계 증거 및 표시용 집계를 분리한다. 이슈 종료 API는 제공하지 않는다.
CREATE TABLE IF NOT EXISTS harness.feature_reader_scope(role_name name NOT NULL,repository_id bigint NOT NULL REFERENCES harness.repository(github_repository_id),PRIMARY KEY(role_name,repository_id));
CREATE TABLE IF NOT EXISTS harness.feature_plan(
 repository_id bigint NOT NULL REFERENCES harness.repository(github_repository_id),parent_issue integer NOT NULL CHECK(parent_issue>0),
 version integer NOT NULL CHECK(version>0),plan_sha256 text NOT NULL CHECK(plan_sha256~'^[a-f0-9]{64}$'),
 source jsonb NOT NULL,plan jsonb NOT NULL,publication jsonb,approval jsonb,integration jsonb,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(repository_id,parent_issue,version),UNIQUE(repository_id,parent_issue,plan_sha256));
CREATE TABLE IF NOT EXISTS harness.feature_member(
 repository_id bigint NOT NULL,parent_issue integer NOT NULL,version integer NOT NULL,task_key text NOT NULL CHECK(task_key~'^T[0-9]{2}$'),
 definition jsonb NOT NULL,issue_number integer,github_issue_id bigint,execution_task_id text,run_id text,
 phase text NOT NULL DEFAULT 'SPECIFICATION_REVIEW',proof jsonb NOT NULL DEFAULT '{}',phase_sequence bigint NOT NULL DEFAULT 0,
 PRIMARY KEY(repository_id,parent_issue,version,task_key),FOREIGN KEY(repository_id,parent_issue,version) REFERENCES harness.feature_plan(repository_id,parent_issue,version));
CREATE TABLE IF NOT EXISTS harness.feature_event(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,repository_id bigint NOT NULL,parent_issue integer NOT NULL,version integer NOT NULL,
 event_type text NOT NULL,payload jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(repository_id,parent_issue,version) REFERENCES harness.feature_plan(repository_id,parent_issue,version));
CREATE TABLE IF NOT EXISTS harness.feature_report(
 repository_id bigint NOT NULL,parent_issue integer NOT NULL,version integer NOT NULL,report_number integer NOT NULL,
 body text NOT NULL,body_sha256 text NOT NULL,snapshot jsonb NOT NULL,status text NOT NULL CHECK(status IN('RESERVED','PUBLISHED','UNKNOWN')),
 comment jsonb,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(repository_id,parent_issue,version,report_number),FOREIGN KEY(repository_id,parent_issue,version) REFERENCES harness.feature_plan(repository_id,parent_issue,version));

CREATE OR REPLACE FUNCTION harness.feature_authorize(p_repo bigint,p_write boolean DEFAULT false) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM harness.execution_scope WHERE role_name=session_user AND repository_id=p_repo)
 AND (p_write OR NOT EXISTS(SELECT 1 FROM harness.feature_reader_scope WHERE role_name=session_user AND repository_id=p_repo))
 THEN RAISE EXCEPTION 'FEATURE_REPOSITORY_SCOPE_REJECTED';END IF;
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_get(p_repo bigint,p_parent integer,p_version integer DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE n integer;BEGIN
 PERFORM harness.feature_authorize(p_repo);
 n:=COALESCE(p_version,(SELECT max(version) FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent));
 RETURN (SELECT to_jsonb(p) FROM harness.feature_plan p WHERE repository_id=p_repo AND parent_issue=p_parent AND version=n);
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_propose(p_repo bigint,p_parent integer,p_hash text,p_source jsonb,p_plan jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE n integer;item jsonb;BEGIN
 PERFORM harness.feature_authorize(p_repo,true);
 IF p_hash!~'^[a-f0-9]{64}$' OR jsonb_typeof(p_plan->'tasks')<>'array' OR jsonb_array_length(p_plan->'tasks') NOT BETWEEN 1 AND 12 OR octet_length(p_plan::text)>120000 THEN RAISE EXCEPTION 'FEATURE_PLAN_INVALID';END IF;
 PERFORM 1 FROM harness.repository WHERE github_repository_id=p_repo FOR UPDATE;
 SELECT version INTO n FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND plan_sha256=p_hash;
 IF FOUND THEN
  IF NOT EXISTS(SELECT 1 FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=n AND source=p_source AND plan=p_plan) THEN RAISE EXCEPTION 'FEATURE_PLAN_IMMUTABLE';END IF;
 ELSE
  SELECT COALESCE(max(version),0)+1 INTO n FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent;
  INSERT INTO harness.feature_plan(repository_id,parent_issue,version,plan_sha256,source,plan) VALUES(p_repo,p_parent,n,p_hash,p_source,p_plan);
  FOR item IN SELECT * FROM jsonb_array_elements(p_plan->'tasks') LOOP
   INSERT INTO harness.feature_member(repository_id,parent_issue,version,task_key,definition) VALUES(p_repo,p_parent,n,item->>'key',item);
  END LOOP;
  INSERT INTO harness.feature_event(repository_id,parent_issue,version,event_type,payload) VALUES(p_repo,p_parent,n,'PROPOSED',jsonb_build_object('plan_sha256',p_hash));
 END IF;
 RETURN harness.feature_get(p_repo,p_parent,n);
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_publish(p_repo bigint,p_parent integer,p_version integer,p_comment jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE prior jsonb;BEGIN
 PERFORM harness.feature_authorize(p_repo,true);
 SELECT publication INTO prior FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version FOR UPDATE;
 IF prior IS NOT NULL AND prior<>p_comment THEN RAISE EXCEPTION 'FEATURE_PUBLICATION_CHANGED';END IF;
 UPDATE harness.feature_plan SET publication=p_comment WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version;
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_approve(p_repo bigint,p_parent integer,p_version integer,p_comment jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE item harness.feature_plan;BEGIN
 PERFORM harness.feature_authorize(p_repo,true);
 SELECT * INTO item FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version FOR UPDATE;
 IF item.publication IS NULL OR p_version<>(SELECT max(version) FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent)
 OR btrim(p_comment->>'body',E' \r\n\t') IS DISTINCT FROM '#하네스분해승인 F'||lpad(p_version::text,GREATEST(2,length(p_version::text)),'0')
 OR p_comment->>'created_at' IS NULL OR p_comment->>'updated_at' IS NULL
 OR p_comment->>'created_at' IS DISTINCT FROM p_comment->>'updated_at'
 OR (p_comment->>'created_at')::timestamptz<(item.publication->>'created_at')::timestamptz
 OR NOT EXISTS(SELECT 1 FROM harness.execution_scope WHERE role_name=session_user AND repository_id=p_repo AND owner_user_id=(p_comment#>>'{user,id}')::bigint)
 THEN RAISE EXCEPTION 'FEATURE_EXACT_OWNER_APPROVAL_REQUIRED';END IF;
 IF item.approval IS NOT NULL AND item.approval<>p_comment THEN RAISE EXCEPTION 'FEATURE_APPROVAL_CHANGED';END IF;
 IF item.approval=p_comment THEN RETURN;END IF;
 UPDATE harness.feature_plan SET approval=p_comment WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version;
 INSERT INTO harness.feature_event(repository_id,parent_issue,version,event_type,payload) VALUES(p_repo,p_parent,p_version,'APPROVED',jsonb_build_object('comment_id',p_comment->'id'));
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_link(p_repo bigint,p_parent integer,p_version integer,p_key text,p_issue integer,p_github_id bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE member harness.feature_member;BEGIN
 PERFORM harness.feature_authorize(p_repo,true);
 IF NOT EXISTS(SELECT 1 FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version AND approval IS NOT NULL) THEN RAISE EXCEPTION 'FEATURE_APPROVAL_REQUIRED';END IF;
 IF p_issue=p_parent OR p_issue<1 OR p_github_id<1 THEN RAISE EXCEPTION 'FEATURE_CHILD_INVALID';END IF;
 SELECT * INTO member FROM harness.feature_member WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version AND task_key=p_key FOR UPDATE;
 IF NOT FOUND OR (member.issue_number IS NOT NULL AND (member.issue_number<>p_issue OR member.github_issue_id<>p_github_id)) THEN RAISE EXCEPTION 'FEATURE_CHILD_BINDING_CHANGED';END IF;
 IF EXISTS(SELECT 1 FROM harness.feature_member m JOIN harness.feature_plan p USING(repository_id,parent_issue,version)
 WHERE m.repository_id=p_repo AND m.issue_number=p_issue AND (m.parent_issue<>p_parent OR m.task_key<>p_key) AND p.approval IS NOT NULL
 AND p.version=(SELECT max(version) FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p.parent_issue AND approval IS NOT NULL)) THEN RAISE EXCEPTION 'FEATURE_CHILD_ALREADY_ASSIGNED';END IF;
 UPDATE harness.feature_member SET issue_number=p_issue,github_issue_id=p_github_id WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version AND task_key=p_key;
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_snapshot(p_repo bigint,p_parent integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE p harness.feature_plan;BEGIN
 PERFORM harness.feature_authorize(p_repo);
 SELECT * INTO p FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND approval IS NOT NULL ORDER BY version DESC LIMIT 1;
 IF NOT FOUND THEN RETURN NULL;END IF;
 RETURN jsonb_build_object('repository_id',p_repo,'repository',(SELECT full_name FROM harness.repository WHERE github_repository_id=p_repo),
 'parent_issue',p_parent,'version',p.version,'plan_sha256',p.plan_sha256,'summary',p.plan->>'summary','source',p.source,'approval',p.approval,
 'parent_state',COALESCE((SELECT issue_state FROM harness.github_issue WHERE repository_id=p_repo AND issue_number=p_parent),'open'),
 'integration',p.integration,
 'tasks',COALESCE((SELECT jsonb_agg(jsonb_build_object('key',m.task_key,'definition',m.definition,'issue_number',m.issue_number,
 'issue_state',i.issue_state,'phase',m.phase,'proof',m.proof,'phase_sequence',m.phase_sequence,'execution_task_id',m.execution_task_id,'run_id',m.run_id,
 'local_state',t.local_state,'stale',CASE WHEN pr.head_sha IS NOT NULL AND m.proof->>'head_sha' IS NOT NULL THEN pr.head_sha<>m.proof->>'head_sha' ELSE false END) ORDER BY m.task_key)
 FROM harness.feature_member m LEFT JOIN harness.github_issue i ON i.repository_id=m.repository_id AND i.issue_number=m.issue_number
 LEFT JOIN harness.execution_task t ON t.repository_id=m.repository_id AND t.task_id=m.execution_task_id
 LEFT JOIN harness.github_pull_request pr ON pr.repository_id=m.repository_id AND pr.pr_number=NULLIF(m.proof->>'pr_number','')::integer
 WHERE m.repository_id=p_repo AND m.parent_issue=p_parent AND m.version=p.version),'[]'::jsonb));
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_parents(p_repo bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN
 PERFORM harness.feature_authorize(p_repo);
 RETURN COALESCE((SELECT jsonb_agg(DISTINCT parent_issue ORDER BY parent_issue) FROM harness.feature_plan WHERE repository_id=p_repo AND approval IS NOT NULL),'[]'::jsonb);
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_child(p_repo bigint,p_child integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE parent integer;BEGIN
 PERFORM harness.feature_authorize(p_repo);
 SELECT m.parent_issue INTO parent FROM harness.feature_member m JOIN harness.feature_plan p USING(repository_id,parent_issue,version)
 WHERE m.repository_id=p_repo AND m.issue_number=p_child AND p.approval IS NOT NULL
 AND p.version=(SELECT max(version) FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=m.parent_issue AND approval IS NOT NULL);
 RETURN CASE WHEN parent IS NULL THEN NULL ELSE harness.feature_snapshot(p_repo,parent) END;
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_phase(p_repo bigint,p_child integer,p_task text,p_run text,p_phase text,p_proof jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE project jsonb;member harness.feature_member;BEGIN
 PERFORM harness.feature_authorize(p_repo,true);project:=harness.feature_child(p_repo,p_child);
 IF project IS NULL THEN RETURN;END IF;
 IF p_proof->>'context_plan_sha256' IS DISTINCT FROM project->>'plan_sha256' THEN RAISE EXCEPTION 'FEATURE_CONTEXT_CHANGED';END IF;
 IF p_phase NOT IN('SPECIFICATION_REVIEW','SPEC_CONFIRMED','ANALYSIS_REVIEW','IMPLEMENTATION_READY','IMPLEMENTING','IMPLEMENTATION_FAILED','ROLLED_BACK','VERIFIED','PR_REVIEW','MERGED','POST_MERGE_REVIEW','BEHAVIOR_VERIFIED','RETROSPECTIVE_COMPLETED')
 OR jsonb_typeof(p_proof)<>'object' OR octet_length(p_proof::text)>8192 THEN RAISE EXCEPTION 'FEATURE_PHASE_INVALID';END IF;
 SELECT * INTO member FROM harness.feature_member WHERE repository_id=p_repo AND parent_issue=(project->>'parent_issue')::integer AND version=(project->>'version')::integer AND issue_number=p_child FOR UPDATE;
 IF p_phase NOT IN('SPECIFICATION_REVIEW','SPEC_CONFIRMED') THEN
  IF NOT EXISTS(SELECT 1 FROM harness.execution_task WHERE repository_id=p_repo AND task_id=p_task AND run_id=p_run AND issue_number=p_child) THEN RAISE EXCEPTION 'FEATURE_EXECUTION_BINDING_REQUIRED';END IF;
  IF member.execution_task_id IS NOT NULL AND member.execution_task_id<>p_task THEN RAISE EXCEPTION 'FEATURE_EXECUTION_SELECTION_REQUIRED';END IF;
 END IF;
 IF member.phase=p_phase AND member.proof=p_proof THEN RETURN;END IF;
 UPDATE harness.feature_member SET phase=p_phase,proof=p_proof,phase_sequence=phase_sequence+1,
 execution_task_id=COALESCE(p_task,execution_task_id),run_id=COALESCE(p_run,run_id)
 WHERE repository_id=p_repo AND parent_issue=member.parent_issue AND version=member.version AND task_key=member.task_key;
 INSERT INTO harness.feature_event(repository_id,parent_issue,version,event_type,payload) VALUES(p_repo,member.parent_issue,member.version,'PHASE_RECORDED',jsonb_build_object('task',member.task_key,'phase',p_phase,'proof',p_proof));
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_integration(p_repo bigint,p_parent integer,p_version integer,p_record jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN
 PERFORM harness.feature_authorize(p_repo,true);
 IF NOT EXISTS(SELECT 1 FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version AND approval IS NOT NULL)
 OR EXISTS(SELECT 1 FROM harness.feature_member m LEFT JOIN harness.github_issue i ON i.repository_id=m.repository_id AND i.issue_number=m.issue_number
 WHERE m.repository_id=p_repo AND m.parent_issue=p_parent AND m.version=p_version AND (m.phase<>'RETROSPECTIVE_COMPLETED' OR i.issue_state IS DISTINCT FROM 'closed'))
 THEN RAISE EXCEPTION 'FEATURE_CHILDREN_NOT_COMPLETE';END IF;
 UPDATE harness.feature_plan SET integration=p_record WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version;
 INSERT INTO harness.feature_event(repository_id,parent_issue,version,event_type,payload) VALUES(p_repo,p_parent,p_version,'INTEGRATION_CONFIRMED',p_record);
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_reserve_report(p_repo bigint,p_parent integer,p_snapshot jsonb,p_body text,p_hash text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE v integer;n integer;prior harness.feature_report;BEGIN
 PERFORM harness.feature_authorize(p_repo);
 IF p_hash<>encode(sha256(convert_to(p_body,'UTF8')),'hex') OR octet_length(p_body)>80000 THEN RAISE EXCEPTION 'FEATURE_REPORT_INVALID';END IF;
 v:=(p_snapshot->>'version')::integer;
 PERFORM 1 FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=v FOR UPDATE;
 IF harness.feature_snapshot(p_repo,p_parent) IS DISTINCT FROM p_snapshot THEN RAISE EXCEPTION 'FEATURE_REPORT_SOURCE_CHANGED';END IF;
 SELECT * INTO prior FROM harness.feature_report WHERE repository_id=p_repo AND parent_issue=p_parent AND version=v ORDER BY report_number DESC LIMIT 1;
 IF prior.body_sha256=p_hash THEN RETURN to_jsonb(prior)||jsonb_build_object('new_reservation',false);END IF;
 n:=COALESCE(prior.report_number,0)+1;
 INSERT INTO harness.feature_report(repository_id,parent_issue,version,report_number,body,body_sha256,snapshot,status) VALUES(p_repo,p_parent,v,n,p_body,p_hash,p_snapshot,'RESERVED');
 RETURN (SELECT to_jsonb(r)||jsonb_build_object('new_reservation',true) FROM harness.feature_report r WHERE repository_id=p_repo AND parent_issue=p_parent AND version=v AND report_number=n);
END $f$;

CREATE OR REPLACE FUNCTION harness.feature_finish_report(p_repo bigint,p_parent integer,p_version integer,p_number integer,p_status text,p_comment jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
BEGIN
 PERFORM harness.feature_authorize(p_repo);
 IF p_status NOT IN('PUBLISHED','UNKNOWN') OR (p_status='PUBLISHED' AND COALESCE((p_comment->>'id')::bigint,0)<1) THEN RAISE EXCEPTION 'FEATURE_REPORT_CONFIRMATION_INVALID';END IF;
 UPDATE harness.feature_report SET status=p_status,comment=p_comment WHERE repository_id=p_repo AND parent_issue=p_parent AND version=p_version AND report_number=p_number AND status<>'PUBLISHED';
END $f$;

REVOKE ALL ON harness.feature_reader_scope,harness.feature_plan,harness.feature_member,harness.feature_event,harness.feature_report FROM PUBLIC;
DO $f$ DECLARE f record;BEGIN FOR f IN SELECT p.oid::regprocedure AS name FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='harness' AND p.proname LIKE 'feature_%' LOOP EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',f.name);END LOOP;END $f$;
GRANT EXECUTE ON FUNCTION harness.feature_get(bigint,integer,integer),harness.feature_propose(bigint,integer,text,jsonb,jsonb),harness.feature_publish(bigint,integer,integer,jsonb),harness.feature_approve(bigint,integer,integer,jsonb),harness.feature_link(bigint,integer,integer,text,integer,bigint),harness.feature_snapshot(bigint,integer),harness.feature_parents(bigint),harness.feature_child(bigint,integer),harness.feature_phase(bigint,integer,text,text,text,jsonb),harness.feature_integration(bigint,integer,integer,jsonb),harness.feature_reserve_report(bigint,integer,jsonb,text,text),harness.feature_finish_report(bigint,integer,integer,integer,text,jsonb) TO harness_task_runner;
