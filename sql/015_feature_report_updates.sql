-- 같은 F 버전의 요약은 직전 댓글을 갱신하고, 이전 본문과 댓글 스냅샷은 그대로 보존한다.
BEGIN;
CREATE OR REPLACE FUNCTION harness.feature_reserve_report(p_repo bigint,p_parent integer,p_snapshot jsonb,p_body text,p_hash text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE v integer;n integer;prior harness.feature_report;target harness.feature_report;current_report harness.feature_report;is_new boolean:=false;
BEGIN
 PERFORM harness.feature_authorize(p_repo);
 IF p_hash IS NULL OR p_body IS NULL OR p_hash<>encode(sha256(convert_to(p_body,'UTF8')),'hex') OR octet_length(p_body)>80000 THEN RAISE EXCEPTION 'FEATURE_REPORT_INVALID';END IF;
 v:=(p_snapshot->>'version')::integer;
 PERFORM 1 FROM harness.feature_plan WHERE repository_id=p_repo AND parent_issue=p_parent AND version=v FOR UPDATE;
 IF NOT FOUND OR harness.feature_snapshot(p_repo,p_parent) IS DISTINCT FROM p_snapshot THEN RAISE EXCEPTION 'FEATURE_REPORT_SOURCE_CHANGED';END IF;
 SELECT * INTO prior FROM harness.feature_report WHERE repository_id=p_repo AND parent_issue=p_parent AND version=v ORDER BY report_number DESC LIMIT 1;
 IF prior.body_sha256=p_hash AND prior.body=p_body THEN
  current_report:=prior;
 ELSE
  -- 결과를 확인하지 못한 이전 게시와 새 게시가 겹치지 않게 한다.
  IF prior.status IN('RESERVED','UNKNOWN') THEN RAISE EXCEPTION 'FEATURE_REPORT_PENDING_RECONCILIATION';END IF;
  n:=COALESCE(prior.report_number,0)+1;
  INSERT INTO harness.feature_report(repository_id,parent_issue,version,report_number,body,body_sha256,snapshot,status)
   VALUES(p_repo,p_parent,v,n,p_body,p_hash,p_snapshot,'RESERVED') RETURNING * INTO current_report;
  is_new:=true;
 END IF;
 SELECT * INTO target FROM harness.feature_report WHERE repository_id=p_repo AND parent_issue=p_parent AND version=v
  AND report_number<current_report.report_number AND status='PUBLISHED' ORDER BY report_number DESC LIMIT 1;
 RETURN to_jsonb(current_report)||jsonb_build_object('new_reservation',is_new,'previous_report',CASE WHEN target.report_number IS NULL THEN NULL ELSE to_jsonb(target) END);
END $f$;
COMMIT;
