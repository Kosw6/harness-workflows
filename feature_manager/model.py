"""상위 기능의 분해안, 의존성과 진행 집계를 모델 호출 없이 검증한다."""
import hashlib
import json
import re

LEVELS={'SPECIFICATION_REVIEW':0,'SPEC_CONFIRMED':1,'ANALYSIS_REVIEW':1,'IMPLEMENTATION_READY':2,
    'IMPLEMENTING':2,'IMPLEMENTATION_FAILED':2,'ROLLED_BACK':2,'VERIFIED':4,'PR_REVIEW':5,
    'MERGED':6,'POST_MERGE_REVIEW':6,'BEHAVIOR_VERIFIED':7,'RETROSPECTIVE_COMPLETED':8}
LABELS={'SPECIFICATION_REVIEW':'요구사항 검토','SPEC_CONFIRMED':'요구사항 확정, 분석 준비',
    'ANALYSIS_REVIEW':'구현 분석안 검토','IMPLEMENTATION_READY':'A 승인 완료, 구현 준비',
    'IMPLEMENTING':'구현 중','IMPLEMENTATION_FAILED':'구현 중단, 검토 필요','ROLLED_BACK':'코드 복원됨',
    'VERIFIED':'구현 및 자동 검증 완료, PR 게시 대기','PR_REVIEW':'PR 검토 및 머지 대기',
    'MERGED':'PR 머지 완료, 실제 동작 확인 대기','POST_MERGE_REVIEW':'실제 동작 확인 대기',
    'BEHAVIOR_VERIFIED':'실제 동작 확인 완료, 회고 대기','RETROSPECTIVE_COMPLETED':'8단계 확인 완료'}

class FeatureError(RuntimeError):pass

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
def label(number):return f'F{number:02d}'
def text(value,limit=3000):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:raise FeatureError('FEATURE_TEXT_INVALID')
    return value.strip()

def schema(criteria):
    strings={'type':'array','minItems':1,'maxItems':12,'items':{'type':'string','minLength':1,'maxLength':1500}}
    fields={'key':{'type':'string','pattern':'^T[0-9]{2}$'},'title':{'type':'string','minLength':1,'maxLength':160},
        'goal':{'type':'string','minLength':1,'maxLength':3000},'scope':strings,'success_checks':strings,'failure_checks':strings,
        'criteria':{'type':'array','minItems':1,'maxItems':20,'items':{'type':'string','enum':criteria}},
        'depends_on':{'type':'array','maxItems':12,'items':{'type':'object','additionalProperties':False,
            'required':['task','requires'],'properties':{'task':{'type':'string','pattern':'^T[0-9]{2}$'},
                'requires':{'type':'string','enum':['MERGED','BEHAVIOR_VERIFIED']}}}}}
    return {'type':'object','additionalProperties':False,'required':['summary','tasks'],
        'properties':{'summary':{'type':'string','minLength':1,'maxLength':3000},'tasks':{'type':'array','minItems':1,'maxItems':12,
            'items':{'type':'object','additionalProperties':False,'required':list(fields),'properties':fields}}}}

def validate(plan,criteria):
    if not isinstance(plan,dict) or set(plan)!={'summary','tasks'}:raise FeatureError('FEATURE_PLAN_SHAPE_INVALID')
    text(plan['summary']);tasks=plan['tasks']
    if not isinstance(tasks,list) or not 1<=len(tasks)<=12:raise FeatureError('FEATURE_TASK_COUNT_INVALID')
    keys=[];covered=set()
    for task in tasks:
        if not isinstance(task,dict) or set(task)!={'key','title','goal','scope','success_checks','failure_checks','criteria','depends_on'}:
            raise FeatureError('FEATURE_TASK_SHAPE_INVALID')
        if not re.fullmatch(r'T[0-9]{2}',str(task['key'])) or task['key']=='T00':raise FeatureError('FEATURE_TASK_KEY_INVALID')
        keys.append(task['key']);text(task['title'],160);text(task['goal'])
        for field in ['scope','success_checks','failure_checks','criteria']:
            values=task[field]
            if not isinstance(values,list) or not 1<=len(values)<=20 or any(not isinstance(v,str) for v in values) or len(set(values))!=len(values):raise FeatureError('FEATURE_TASK_FIELDS_INVALID')
            for value in values:text(value,1500)
        if not set(task['criteria'])<=set(criteria):raise FeatureError('FEATURE_CRITERION_UNKNOWN')
        covered.update(task['criteria'])
        deps=task['depends_on']
        if not isinstance(deps,list) or len(deps)>12:raise FeatureError('FEATURE_DEPENDENCY_INVALID')
        seen=set()
        for dep in deps:
            if (not isinstance(dep,dict) or set(dep)!={'task','requires'} or dep['requires'] not in {'MERGED','BEHAVIOR_VERIFIED'}
                or dep['task'] in seen or dep['task']==task['key']):raise FeatureError('FEATURE_DEPENDENCY_INVALID')
            seen.add(dep['task'])
    if len(set(keys))!=len(keys):raise FeatureError('FEATURE_TASK_KEY_DUPLICATE')
    if covered!=set(criteria):raise FeatureError('FEATURE_CRITERIA_NOT_COVERED')
    graph={task['key']:[dep['task'] for dep in task['depends_on']] for task in tasks};visiting=set();done=set()
    def visit(key):
        if key not in graph:raise FeatureError('FEATURE_DEPENDENCY_UNKNOWN')
        if key in visiting:raise FeatureError('FEATURE_DEPENDENCY_CYCLE')
        if key in done:return
        visiting.add(key)
        for dependency in graph[key]:visit(dependency)
        visiting.remove(key);done.add(key)
    for key in graph:visit(key)
    return plan

def aggregate(snapshot):
    tasks=snapshot['tasks'];lookup={task['key']:task for task in tasks};rows=[]
    for task in tasks:
        level=LEVELS.get(task.get('phase'),0);state=task.get('issue_state');stale=bool(task.get('stale'))
        blocked=[]
        for dep in task['definition']['depends_on']:
            predecessor=lookup[dep['task']];needed=6 if dep['requires']=='MERGED' else 7
            if LEVELS.get(predecessor.get('phase'),0)<needed or predecessor.get('stale') or predecessor.get('issue_state')=='deleted':
                blocked.append(dep['task']+' ('+dep['requires']+')')
        verified=level==8 and not stale and state!='deleted'
        complete=verified and state=='closed'
        status=LABELS.get(task.get('phase'),'요구사항 및 실행 준비')
        if state=='deleted':status='삭제됨, 개발자 검토 필요';complete=False
        elif stale:status='기준 또는 PR 변경, 재검토 필요';complete=False
        elif state=='closed' and not verified:status='종료됨, 검증 미완료'
        elif verified and state=='open':status='8단계 확인 완료, 개발자 종료 대기'
        elif not task.get('issue_number'):status='하위 이슈 생성 대기'
        if blocked:status+='; 선행 대기: '+', '.join(blocked)
        rows.append(task|{'level':level,'verified':verified,'complete':complete,'status':status,'blocked_by':blocked,
            'can_register':not blocked and bool(task.get('issue_number')) and state=='open' and not stale and level<2})
    integration=bool(snapshot.get('integration') and snapshot['integration'].get('children_sha256')==children_signature(snapshot))
    return {'rows':rows,'total':len(rows),'verified':sum(row['verified'] for row in rows),
        'complete':sum(row['complete'] for row in rows),'merged':sum(row['level']>=6 and not row.get('stale') and row.get('issue_state')!='deleted' for row in rows),
        'integration_verified':integration,
        'ready_to_close':bool(rows) and all(row['complete'] for row in rows) and integration}

def children_signature(snapshot):
    return digest([{'key':row['key'],'phase':row.get('phase'),'proof':row.get('proof'),'issue_state':row.get('issue_state'),
        'phase_sequence':row.get('phase_sequence'),'run_id':row.get('run_id'),'stale':row.get('stale',False)} for row in snapshot['tasks']])

def escape(value):return str(value).replace('|','\\|').replace('\n',' ').replace('\r',' ').replace('<','&lt;').replace('>','&gt;')

def render_summary(snapshot):
    result=aggregate(snapshot);lines=['# 상위 기능 진행 요약','',snapshot['summary'],'',
        f"분해안: **{label(snapshot['version'])}**",'',
        f"- 하위 8단계 확인: {result['verified']}/{result['total']}",
        f"- 개발자 종료 및 검증 완료: {result['complete']}/{result['total']}",
        f"- PR 머지 확인: {result['merged']}/{result['total']}",
        '- 전체 통합 확인: '+('개발자 확인 완료' if result['integration_verified'] else '대기'),'',
        '| 작업 | 현재 상태 | 진행 | 이슈 |','| --- | --- | --- | --- |']
    for row in result['rows']:
        issue=f"#{row['issue_number']}" if row.get('issue_number') else '생성 대기'
        lines.append(f"| {row['key']}, {escape(row['definition']['title'])} | {escape(row['status'])} | {row['level']}/8 | {issue} |")
    lines += ['', '- ['+('x' if result['complete']==result['total'] and result['total'] else ' ')+'] 필수 하위 작업 종료 및 검증 완료',
        '- ['+('x' if result['integration_verified'] else ' ')+'] 전체 사용자 흐름 통합 확인 및 회고',
        '- ['+('x' if snapshot.get('parent_state')=='closed' and result['ready_to_close'] else ' ')+'] 개발자 상위 이슈 종료']
    if snapshot.get('parent_state')=='closed' and not result['ready_to_close']:lines += ['', '**상위 이슈 종료됨, 검증 미완료: 종료 상태만으로 완료 처리하지 않았습니다.**']
    lines += ['', '서버가 검증해 기록한 단계와 GitHub의 종료 상태를 구분한 요약입니다. 이슈 종료와 구현 시작은 개발자가 결정합니다.']
    return '\n'.join(lines)
