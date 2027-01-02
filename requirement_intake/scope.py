"""서버가 확인한 이슈 역할을 명세 작성 범위로 바꾼다. 본문이나 모델로 역할을 추측하지 않는다."""
from .contracts import SpecificationError


def task_scope():
    """상위·하위 등록이 없는 기존 작업의 작성 범위를 반환한다."""
    return {'level':'TASK'}


def resolve_scope(root,state,profile,*,store=None):
    """서버 등록부에서 현재 intake에 연결된 상위·하위 역할을 읽는다. 데이터를 수정하지 않는다."""
    if store is None:
        from command_queue.store import Store
        store=Store(root)
    binding=store.call('issue',profile['repository_id'],state['issue_number'])
    if binding is None:return task_scope()
    if binding.get('intake_id')!=state['intake_id'] or binding.get('profile_id')!=profile['id']:
        raise SpecificationError('SPEC_SCOPE_BINDING_CHANGED')
    level=binding.get('role')
    if level=='PARENT':return {'level':'PARENT'}
    if level=='CHILD':
        parent=binding.get('parent_issue');version=binding.get('feature_version');key=binding.get('task_key')
        if type(parent) is not int or parent<1 or type(version) is not int or version<1 or not isinstance(key,str):
            raise SpecificationError('SPEC_CHILD_SCOPE_INVALID')
        return {'level':'CHILD','parent_issue':parent,'feature_version':version,'task_key':key}
    raise SpecificationError('SPEC_SCOPE_ROLE_INVALID')
