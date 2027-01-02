"""명세 전용 작업폴더를 준비한다. 기존 경로를 덮어쓰거나 자동 정리하지 않는다."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from .contracts import SpecificationError

DEFAULT_TIMEOUT=600

def preparation_timeout(root):
    """준비 작업의 시간 제한을 읽는다. 일반 Git 조회의 90초 제한과 구분한다."""
    path=Path(root)/'workspace-policy.json'
    if not path.exists():return DEFAULT_TIMEOUT
    try:
        if path.is_symlink() or path.stat().st_size>8192:raise ValueError()
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        if (set(data)!={'version','prepare_timeout_seconds'} or type(data['version']) is not int or data['version']!=1
            or type(data['prepare_timeout_seconds']) is not int or not 30<=data['prepare_timeout_seconds']<=1800):raise ValueError()
        return data['prepare_timeout_seconds']
    except (OSError,ValueError,TypeError):raise SpecificationError('SPEC_WORKSPACE_POLICY_INVALID') from None

def _stop(process):
    """이 함수가 시작한 Git 프로세스 트리를 종료한다. 시간 초과 뒤 자식 checkout을 남기지 않는다."""
    if os.name=='nt':
        subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
    else:
        try:os.killpg(process.pid,signal.SIGKILL)
        except ProcessLookupError:pass
    process.communicate(timeout=15)

def _git(checkout,arguments,timeout,hooks):
    """고정 Git 인자만 실행하고 원문 stderr 대신 구분 가능한 실패 코드로 반환한다."""
    command=['git','--no-optional-locks','-c','safe.directory='+checkout.as_posix(),'-c','core.hooksPath='+str(hooks),'-C',str(checkout),*arguments]
    options={'creationflags':subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
    environment={key:value for key,value in os.environ.items() if not key.upper().startswith('GIT_')}
    try:
        process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=environment,**options)
    except OSError:raise SpecificationError('SPEC_WORKSPACE_GIT_UNAVAILABLE') from None
    try:stdout,_=process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:_stop(process)
        except Exception:raise SpecificationError('SPEC_WORKSPACE_TERMINATION_UNCONFIRMED') from None
        raise SpecificationError('SPEC_WORKSPACE_PREPARATION_TIMEOUT') from None
    if process.returncode:raise SpecificationError('SPEC_WORKSPACE_GIT_FAILED')
    try:return stdout.decode('utf-8').strip()
    except UnicodeError:raise SpecificationError('SPEC_WORKSPACE_GIT_OUTPUT_INVALID') from None

def prepare_workspace(root,checkout,workspace,base):
    """새 명세 worktree를 만들고 HEAD와 깨끗한 상태를 확인한다. 결과가 불명확하면 재사용하지 않는다."""
    root=Path(root).resolve();checkout=Path(checkout).resolve();workspace=Path(workspace)
    parent=root/'requirement-worktrees'
    if (parent.is_symlink() or workspace.is_symlink() or workspace.resolve().parent!=parent.resolve()
        or not re.fullmatch(r'intake-[a-z0-9-]{1,70}',workspace.name) or not re.fullmatch(r'[a-f0-9]{40}',base)):
        raise SpecificationError('SPEC_WORKSPACE_PATH_INVALID')
    if workspace.exists():raise SpecificationError('SPEC_WORKSPACE_ALREADY_EXISTS')
    timeout=preparation_timeout(root);parent.mkdir(exist_ok=True)
    hooks=root/'registration-empty-hooks';started=time.monotonic()
    _git(checkout,['worktree','add','--detach',str(workspace),base],timeout,hooks)
    if _git(workspace,['rev-parse','HEAD'],30,hooks)!=base:raise SpecificationError('SPEC_WORKSPACE_CHANGED')
    if _git(workspace,['status','--porcelain','--untracked-files=all'],30,hooks):raise SpecificationError('SPEC_WORKSPACE_NOT_CLEAN')
    return {'status':'READY','timeout_seconds':timeout,'duration_seconds':round(time.monotonic()-started,3),'base_commit':base}
