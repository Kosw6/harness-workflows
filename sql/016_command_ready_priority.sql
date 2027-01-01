-- 선행 조건 대기 작업이 새 요청과 결과 안내를 계속 가로막지 않도록 접수 요청을 먼저 선택한다.
BEGIN;
CREATE OR REPLACE FUNCTION harness.command_claim(p_repo bigint,p_token uuid,p_owner uuid,p_ttl integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $f$
DECLARE r harness.command_request;BEGIN
 PERFORM harness.command_authorize(p_repo);IF p_ttl NOT BETWEEN 30 AND 300 THEN RAISE EXCEPTION 'COMMAND_LEASE_INVALID';END IF;
 PERFORM pg_advisory_xact_lock(p_repo);
 UPDATE harness.command_request SET status='NEEDS_REVIEW',error_code='COMMAND_LEASE_EXPIRED_NO_AUTO_RETRY',lease_token=NULL,lease_until=NULL
 WHERE repository_id=p_repo AND status='RUNNING' AND lease_until<=clock_timestamp();
 IF EXISTS(SELECT 1 FROM harness.command_request WHERE repository_id=p_repo AND status='RUNNING') THEN RETURN NULL;END IF;
 SELECT * INTO r FROM harness.command_request WHERE repository_id=p_repo AND status IN('RECEIVED','WAITING') AND available_at<=clock_timestamp()
 ORDER BY CASE WHEN status='RECEIVED' THEN 0 ELSE 1 END,available_at,created_at,command_id FOR UPDATE SKIP LOCKED LIMIT 1;
 IF NOT FOUND THEN RETURN NULL;END IF;
 UPDATE harness.command_request SET status='RUNNING',lease_token=p_token,lease_owner=p_owner,lease_until=clock_timestamp()+make_interval(secs=>p_ttl),attempts=attempts+1
 WHERE command_id=r.command_id RETURNING * INTO r;
 INSERT INTO harness.command_event(command_id,event_type,payload) VALUES(r.command_id,'CLAIMED',jsonb_build_object('attempt',r.attempts));RETURN to_jsonb(r);
END $f$;
COMMIT;
