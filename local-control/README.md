# 기존 Go 로컬 관리자 연결부

이 폴더는 기존 go-control 프로젝트에 넣는 파일 묶음이다. 독립 실행 모듈이 아니다.

1. `comment_commands.go`, `comment_commands_test.go`를 기존 `internal/control/`에 배치한다.
2. 기존 라우터에 GET `/api/comment-commands` → `a.commentCommandsRead`, POST `/api/comment-commands/{action}` → `a.commentCommandsWrite`를 추가한다.
3. 기존 main에서 `go app.Loop(ctx)` 옆에 `go app.CommandLoop(ctx)`를 추가한다.
4. 기존 관리자 HTML에 명령 설정·이력 패널을 추가하고 `comment-commands-ui.js`를 기존 app.js에 연결한다.
5. 기존 `approval_bridge/commands.py`의 수정 요청 스캐너가 명세·분해·구현 시작·동작 확인·회고·통합 확인·상위 표식을 A 수정 요청으로 오인하지 않도록 분리한다.
6. `go test ./...`를 실행한다. 새 Go 테스트는 기존 fakeTasks, fakeArchive, testApp 등의 테스트 대역을 재사용한다.

Go는 읽기 전용 Neon 뷰로 대기 작업만 조회하고, 처리할 일이 있을 때 고정된 `python -m command_queue ... tick`을 실행한다. 주기 조회 시마다 Python을 띄우지 않는다.
로컬 command-policy.json은 version 1, enabled, interval_seconds 10~3600, 허용 profiles, activated_at UTC를 가진다. 실제 설정값은 이 공통 저장소에 넣지 않는다.
