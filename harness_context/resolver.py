"""승인된 부모와 프로젝트 저장소 지도를 실행별 불변 입력으로 묶는다."""
import json
from pathlib import Path
import sys
import uuid
from .contracts import ContextError,digest
from .registry import load_registry,project_for
from .git_source import LocalGitSource

def approved_parent(root,state,profile,scope):
    if scope['level']!='CHILD':return None
    from feature_manager.store import Store
    from feature_manager.runtime import api_for,verify_project
    store=Store(root);snapshot=store.call('child',profile['repository_id'],state['issue_number'])
    if not snapshot or snapshot['parent_issue']!=scope['parent_issue'] or snapshot['version']!=scope['feature_version']:
        raise ContextError('CONTEXT_PARENT_BINDING_CHANGED')
    record=verify_project(root,profile,snapshot,store,api_for(root,profile))
    task=next((row for row in snapshot['tasks'] if row['key']==scope['task_key'] and row['issue_number']==state['issue_number']),None)
    if not task:raise ContextError('CONTEXT_TASK_BINDING_CHANGED')
    document=record['source']['specification'];criteria={item['id']:item for item in document['acceptance_criteria']}
    if not set(task['definition']['criteria'])<=set(criteria):raise ContextError('CONTEXT_PARENT_CRITERIA_CHANGED')
    return {'repository':profile['repository'],'parent_issue':scope['parent_issue'],'feature_version':scope['feature_version'],
        'feature_sha256':record['plan_sha256'],'specification_label':record['source']['specification_label'],
        'specification_binding':record['source']['parent_specification'],'specification':document,
        'assigned_task':task['definition'],'assigned_criteria':[criteria[key] for key in task['definition']['criteria']],
        'specification_approval_url':record['source']['specification_approval_url'],'feature_approval_url':record['approval']['html_url']}

def public_entry(entry):return {key:value for key,value in entry.items() if key!='checkout'}

def load_snapshot(root,path):
    root=Path(root).resolve();path=Path(path);base=root/'.harness-runs/context'
    if not path.resolve().is_relative_to(base.resolve()) or path.is_symlink():raise ContextError('CONTEXT_SNAPSHOT_PATH_INVALID')
    try:
        if path.stat().st_size>524288:raise ContextError('CONTEXT_SNAPSHOT_TOO_LARGE')
        value=json.loads(path.read_text(encoding='utf-8'))
        if set(value)!={'payload','sha256'} or digest(value['payload'])!=value['sha256']:raise ContextError('CONTEXT_SNAPSHOT_CHANGED')
        _,current=load_registry(root)
        if current!=value['payload']['registry_sha256']:raise ContextError('CONTEXT_REGISTRY_CHANGED')
        return value
    except ContextError:raise
    except (OSError,ValueError,TypeError):raise ContextError('CONTEXT_SNAPSHOT_INVALID') from None

class ContextResolver:
    def __init__(self,root,*,parent_loader=None,git_source=None):
        self.root=Path(root).resolve();self.parent_loader=parent_loader or approved_parent;self.git=git_source or LocalGitSource()
    def build(self,state,profile,scope):
        parent=self.parent_loader(self.root,state,profile,scope);registry,hashed=load_registry(self.root)
        project=project_for(registry,profile['repository'])
        if parent is None and project is None:return None
        entries=[]
        if project:
            for entry in project['repositories']:
                try:
                    fixed=self.git.freeze(entry,revision=state['base_commit'] if entry['repository']==profile['repository'] else None)
                    entries.append(fixed|{'availability':'AVAILABLE'})
                except ContextError as error:
                    entries.append(dict(entry)|{'availability':'UNAVAILABLE','reason':str(error),'revision':None})
        payload={'version':1,'project':{'id':project['id'],'description':project['description']} if project else None,
            'registry_sha256':hashed,'limits':registry['limits'],'repositories':entries,'approved_parent':parent,
            'authority':{'reference_access':'READ_ONLY','implementation_approval_granted':False}}
        if len(json.dumps(payload,ensure_ascii=False).encode())>registry['limits']['max_bundle_bytes']:raise ContextError('CONTEXT_BUNDLE_TOO_LARGE')
        directory=self.root/'.harness-runs/context'/uuid.uuid4().hex;directory.mkdir(parents=True)
        path=directory/'snapshot.json';proof=digest(payload)
        with path.open('x',encoding='utf-8') as output:json.dump({'payload':payload,'sha256':proof},output,ensure_ascii=False,indent=2)
        return {'version':1,'project':payload['project'],'approved_parent':parent,'repositories':[public_entry(e) for e in entries],
            'snapshot_path':str(path),'snapshot_sha256':proof,'registry_sha256':hashed,
            'reference_command':[sys.executable,'-B','-X','utf8',str(self.root/'context_reference.py'),'--root',str(self.root),'--snapshot',str(path)],
            'reference_operations':['list','files','search','read'],'reference_access':'READ_ONLY'}
    def verify(self,bundle,state,profile,scope):
        if bundle is None:return
        saved=load_snapshot(self.root,bundle['snapshot_path'])
        if saved['sha256']!=bundle['snapshot_sha256'] or saved['payload']['approved_parent']!=bundle['approved_parent']:
            raise ContextError('CONTEXT_BUNDLE_CHANGED')
        if (bundle['project']!=saved['payload']['project'] or bundle['registry_sha256']!=saved['payload']['registry_sha256']
            or bundle['repositories']!=[public_entry(e) for e in saved['payload']['repositories']] or bundle['reference_access']!='READ_ONLY'):
            raise ContextError('CONTEXT_BUNDLE_CHANGED')
        if self.parent_loader(self.root,state,profile,scope)!=bundle['approved_parent']:raise ContextError('CONTEXT_PARENT_CHANGED')
        for entry in saved['payload']['repositories']:
            if entry['availability']=='AVAILABLE' and self.git.freeze(entry,revision=entry['revision'])['revision']!=entry['revision']:
                raise ContextError('CONTEXT_REPOSITORY_CHANGED')
    def query(self,bundle,request):
        saved=load_snapshot(self.root,bundle['snapshot_path'])
        if saved['sha256']!=bundle['snapshot_sha256']:raise ContextError('CONTEXT_BUNDLE_CHANGED')
        return query_snapshot(saved,request,self.git)

def query_snapshot(saved,request,source=None):
    source=source or LocalGitSource();payload=saved['payload'];operation=request.get('operation')
    allowed={'list':{'operation'},'files':{'operation','repository_id'},'search':{'operation','repository_id','query'},
        'read':{'operation','repository_id','path','start','end'}}
    if operation not in allowed or set(request)!=allowed[operation]:raise ContextError('CONTEXT_OPERATION_INVALID')
    if operation=='list':result={'project':payload['project'],'repositories':[public_entry(e) for e in payload['repositories']]}
    else:
        entry=next((e for e in payload['repositories'] if e['id']==request['repository_id']),None)
        if entry is None:raise ContextError('CONTEXT_REPOSITORY_NOT_REGISTERED')
        if entry['availability']!='AVAILABLE':raise ContextError('CONTEXT_REFERENCE_UNAVAILABLE')
        source.freeze(entry,revision=entry['revision'])
        if operation=='files':
            files=source.files(entry);limit=payload['limits']['max_search_files']
            result={'repository':entry['repository'],'revision':entry['revision'],'files':files[:limit],'total':len(files),'truncated':len(files)>limit}
        elif operation=='search':result=source.search(entry,request['query'],payload['limits'])
        else:result=source.read(entry,request['path'],payload['limits'],start=request['start'],end=request['end'])
    return {'harness_reference':{'snapshot_sha256':saved['sha256'],'request':request,'result':result}}

def collect_reference_results(root,bundle,events_path):
    """공통 CLI 결과만 원본 Git과 대조한다. 모델이 의미상 근거를 사용했는지까지 증명하지 않는다."""
    if bundle is None or not Path(events_path).exists():return []
    saved=load_snapshot(root,bundle['snapshot_path']);results=[]
    for line in Path(events_path).read_text(encoding='utf-8').splitlines():
        try:event=json.loads(line)
        except ValueError:continue
        item=event.get('item') or {}
        if event.get('type')!='item.completed' or item.get('type')!='command_execution':continue
        for fragment in (item.get('aggregated_output') or '').splitlines():
            try:value=json.loads(fragment)
            except ValueError:continue
            if not isinstance(value,dict) or set(value)!={'harness_reference'}:continue
            reference=value['harness_reference']
            if not isinstance(reference,dict) or reference.get('snapshot_sha256')!=saved['sha256']:raise ContextError('CONTEXT_REFERENCE_RESULT_CHANGED')
            if query_snapshot(saved,reference.get('request',{}))!=value:raise ContextError('CONTEXT_REFERENCE_RESULT_CHANGED')
            results.append(value)
    return results
