# Harness Workflows

로컬 Codex 하네스의 GitHub 메타데이터 수집, 승인된 상위 기능의 하위 작업 집계와 재사용 워크플로입니다. 원격 AI 실행, PR 머지와 이슈 종료는 제공하지 않습니다.

## 표시와 실행을 분리합니다

- 하위 이슈가 열려 있는 동안에도 요구사항 확정, 분석, 구현, PR과 실제 확인의 현재 단계를 집계합니다.
- 이슈가 닫혔어도 검증과 회고 증거가 없으면 `종료됨, 검증 미완료`로 표시합니다.
- 8단계 확인이 끝나도 개발자가 이슈를 닫지 않았으면 `개발자 종료 대기`입니다.
- 상위 기능 완료에는 필수 하위 작업과 별도의 전체 통합 확인 및 회고가 필요합니다.
- 단계 증거는 로컬 하네스 전용 역할만 기록합니다. GitHub 수집 역할은 원문 상태를 수집하고 요약만 게시합니다.
- 댓글 체크박스와 AI 문장을 읽어서 실행 승인이나 검증 완료로 해석하지 않습니다.

## 다른 저장소에서 사용

각 저장소에 작은 호출 워크플로를 두고 `.github/workflows/harness-metadata.yml`을 `workflow_call`로 호출합니다. 호출 파일의 `uses`와 `implementation_ref`에 같은 검토한 전체 커밋 SHA를 지정합니다. 저장소 이름, 숫자 ID, 소유자 ID는 호출부에 고정합니다.

```yaml
jobs:
  harness:
    permissions:
      contents: read
      issues: write
      pull-requests: read
    uses: Kosw6/harness-workflows/.github/workflows/harness-metadata.yml@FULL_REVIEWED_COMMIT_SHA
    with:
      repository: OWNER/REPOSITORY
      repository_id: 'NUMERIC_REPOSITORY_ID'
      owner_id: 'NUMERIC_OWNER_ID'
      implementation_ref: FULL_REVIEWED_COMMIT_SHA
    secrets:
      neon_ingest_url: ${{ secrets.HARNESS_NEON_INGEST_URL }}
```

호출부의 트리거는 `issues`, `issue_comment`, `pull_request_target`, PR 리뷰와 수동 스냅샷입니다. PR 이벤트에서도 호출 저장소나 PR의 소스를 체크아웃하지 않고 이 공통 저장소의 고정 SHA 코드만 실행합니다. 이벤트 본문은 JSON 데이터로만 읽습니다.

각 저장소는 자기 행에만 접근하는 별도 `harness_ingest_*` DB 계정을 사용해야 합니다. DB 소유자와 로컬 작업 실행 계정의 접속값을 Secret에 넣지 않습니다. 공개 공통 저장소에 Secret, 연결 문자열, 실제 실행 이력과 개인 환경파일은 포함하지 않습니다.

## 상위 기능 계획

상위 S 명세를 확정한 뒤 로컬 `feature_manager`가 하위 작업과 의존성을 제안합니다. 개발자가 `#하네스분해승인 F01`로 확정한 뒤 별도 명령으로 하위 이슈와 관계를 생성합니다. 분해안 승인으로 코드 구현이 시작되지는 않습니다. 각 하위 작업은 S 및 A를 별도로 승인합니다.

첫 버전은 한 저장소 안의 상위 및 하위 이슈를 관리합니다. 다른 저장소에서도 같은 워크플로를 재사용할 수 있지만, 여러 저장소를 가로지르는 하나의 상위 기능은 GitHub App 권한과 저장소 간 정책을 별도로 설계해야 합니다.

`MERGED` 의존성은 선행 PR 머지와 검증된 버전을, `BEHAVIOR_VERIFIED`는 실제 환경 확인까지 요구합니다. 순환 의존성, 자신에 대한 의존성과 상위 완료 조건 누락을 거절합니다. 실행 직전에 GitHub 원본과 승인한 그래프를 다시 대조합니다.

## 검증

```sh
python -m pip install -r requirements.txt
PYTHONPATH=.:shared python -m unittest discover -s tests -q
```

테스트는 합성 자료와 대역으로 실행하며 모델, 실제 GitHub와 DB가 필요하지 않습니다. SQL 마이그레이션은 기존 하네스 메타데이터 및 실행 큐 스키마를 전제로 하며 DB 소유자가 별도 적용합니다.


## GitHub 댓글로 로컬 실행 제어

`command_queue`는 기존 로컬 하네스의 `requirement_intake`, `task_registration`,
`approval_bridge`, `task_queue`와 함께 설치하는 어댑터입니다. 이 저장소만으로 Codex를 실행하지 않습니다.
원문 수집 Actions는 그대로 두고, 실행 함수 권한은 로컬 실행 역할에만 부여합니다.

[댓글 명령과 전체 순서](docs/github-comment-commands.md), [Go 연결부](local-control/README.md)를 참고하세요.
기존 이슈에는 새 `#하네스상위` 댓글로 접수합니다. S/F/A 승인과 구현 시작은 각각 검증합니다.
이 버전을 배포해도 기존 실행이나 Q93을 자동 편입하지 않습니다. PR 머지와 이슈 종료는 개발자가 합니다.

공통 CI는 순수 계약 검증을 실행합니다. 기존 로컬 하네스가 설치된 환경에서는 다음 대역 테스트도 실행합니다.

```sh
PYTHONPATH=.:$LOCAL_HARNESS_ROOT:$LOCAL_HARNESS_ROOT/trader-ai-q93 python -m unittest discover -s local_tests/commands -q
```

SQL 013은 기존 메타데이터·실행 권한 스키마가 있는 환경에 DB 소유자가 적용합니다.
수집 역할에는 실행권을 추가하지 않습니다. 환경파일, 실행 이력, 연결 문자열은 별도로 관리합니다.


## 명세 응답 개수 제한 보완

`requirement_intake`는 기존 로컬 `task_registration`, `task_queue`, `approval_bridge` 및 엔진과 함께 설치하는 명세 단계다.
응답 목록 개수는 제한하지 않으며 형식, 원문 인용, 고유 ID, 전체 문서 크기와 승인 경계는 검증한다.
[원인과 상태 기록 변경](docs/specification-contract-fix.md)을 참고한다. 기존 실패 작업은 자동 재실행하지 않는다.
순수 계약 테스트는 공통 CI에서 실행한다. `local_tests/requirements`의 상태 통합 테스트는 기존 로컬 하네스와 함께 실행한다.
관리 화면의 상태 표시 변경은 `local-control/specification-status.patch`로 제공한다.


## 상위·하위 명세 작성 범위

상위 S는 목표·범위·핵심 흐름·완료 기준에 집중하고, F에서 작업별 책임과 검증 종류를 나눈다.
하위 S와 A에서 구체적인 동작·구현·테스트를 정의한다. 역할은 서버 등록부에서 읽으며 기존 게시 이력은 변경하지 않는다.
[역할별 지침과 적용 시점](docs/specification-scope.md)을 참고한다.


## GitHub 태그 도움말

새 댓글에 `#하네스도움말`을 쓰면 서버가 태그 목록과 설명을 답합니다. `#하네스도움말 상위` 또는 `#하네스도움말 #하네스상위`로 특정 태그를 확인할 수 있습니다.
모델을 호출하거나 업무 단계를 변경하지 않으며 도움말은 이후 명세·분해안 피드백에서도 제외합니다.
[사용법](docs/github-command-help.md)을 참고하세요. SQL 014는 HELP 동작만 추가하고 기존 실행 권한을 유지합니다.
기존 로컬 A 승인 스캐너에는 `integration/approval-help-ignore.patch`를 적용합니다.


## F 입력 선택과 한도

F에는 확정 S 한 건과 승인 이후의 필요한 개발자 의견만 전달한다. 과거 AI 제안과 자동 상태 댓글은 제외한다.
`feature-input-policy.json`으로 개발자 의견과 초기 입력 한도를 조절하며 `null`이면 해당 검사를 해제한다.
[설정과 이력 보존](docs/feature-input-policy.md), [설정 예시](feature-input-policy.example.json)를 참고한다.
`local_tests/feature_input`은 기존 로컬 하네스와 `LOCAL_HARNESS_ROOT`를 설정한 환경에서 실행한다.


## 진행 요약 댓글 갱신

같은 F 버전의 진행 요약은 최신 댓글 한 개를 갱신하며 DB에 이전 본문과 댓글 스냅샷을 보존합니다.
본문이 같으면 쓰기를 생략하고, 사람이 수정했거나 전송 결과가 불명확한 댓글은 자동으로 덮어쓰거나 재전송하지 않습니다.
SQL 015를 먼저 적용한 뒤 [적용과 검증](docs/feature-summary-updates.md)에 따라 코드와 소비 워크플로의 고정 SHA를 갱신합니다.


## 명세 worktree 준비

명세 worktree 준비는 일반 Git 조회와 구분한 기본 600초 제한을 사용합니다. `workspace-policy.json`으로 다음 준비의 제한을 조절합니다.
실패 단계와 코드, 모델 미호출을 요청 기록에 남기며 기존 실패와 폴더를 자동으로 재사용하거나 삭제하지 않습니다.
[원인 범위, 설정과 복구](docs/requirement-workspace-recovery.md), [설정 예시](workspace-policy.example.json)를 참고하세요.

명세 모델의 대기 시간은 `requirements-execution-policy.json`에서 별도로 조절합니다. 설정이 없거나 null이면 기존 프로필을 따릅니다. 승인 프로필과 쓰기 권한은 바꾸지 않습니다.


## 승인 문맥과 관련 저장소

확정한 상위 S와 F의 담당 작업을 하위 명세에 전달하고, 서비스별 등록부로 필요한 저장소의 고정 커밋 자료를 읽습니다.
[설정과 읽기 전용 CLI, 출처 및 한계](docs/context-registry.md), [프로젝트 설정 예시](context-projects.example.json)를 참고하세요. 실제 로컬 체크아웃과 서비스 구성은 공통 저장소에 넣지 않습니다.


## 조사 산출물과 구현 산출물

S → A → 승인 → 실행 → 검증 → PR의 기존 단계는 유지하고 조사와 구현의 산출물 계약만 구분합니다.
조사는 모델을 읽기 전용으로 실행하고 서버가 보고서 한 개를 작성하며 출처와 완료 조건을 대조합니다.
[원인, 승인 경계와 테스트](docs/work-products.md)를 참고하세요. 기존 로컬 등록기와 엔진에는 `integration/work-products.patch`를 검토해 적용하고 `work_products`와 갱신한 `requirement_intake`를 함께 설치합니다.
기존 Q93 작업 폴더의 고정 엔진은 갱신하지 않습니다. 로컬 대역 검증은 `LOCAL_HARNESS_ROOT`를 지정한 뒤 `python -m unittest discover -s local_tests/work_products -q`로 실행합니다.
