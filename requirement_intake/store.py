"""명세 원본과 결정은 Neon에 추가 전용으로, 진행 상태는 로컬에 보존한다."""
import os
from contextlib import contextmanager
from pathlib import Path
from task_queue.store import QueueStore,QueueError
from task_registration.catalog import read_json
from task_registration.service import write
from .contracts import SpecificationError


class RequirementStore(QueueStore):
    FUNCTIONS={'requirement_register':8,'requirement_get':3,'requirement_latest':2,'requirement_publish':5,'requirement_decide':6}
    def execute(self,name,*args):
        try:return self.call('requirement_'+name,*args)
        except QueueError as error:
            raise SpecificationError(str(error)) from None


@contextmanager
def locked(directory):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True);path=directory/'run.lock'
    try:fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError:raise SpecificationError('SPEC_BUSY_OR_INTERRUPTED') from None
    try:os.write(fd,str(os.getpid()).encode());os.close(fd);yield
    finally:path.unlink(missing_ok=True)


def policy(root):
    path=Path(root)/'requirements-policy.json'
    if not path.exists():return {'version':1,'required_for_new_tasks':False,'max_proposal_attempts':4}
    value=read_json(path)
    if (set(value)!={'version','required_for_new_tasks','max_proposal_attempts'} or value['version']!=1
        or type(value['required_for_new_tasks']) is not bool or type(value['max_proposal_attempts']) is not int
        or not 1<=value['max_proposal_attempts']<=8):raise SpecificationError('SPEC_POLICY_INVALID')
    return value
