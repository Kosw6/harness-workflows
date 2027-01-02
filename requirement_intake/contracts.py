"""모델의 요구사항 제안과 개발자의 명세 승인 명령을 구분한다."""
import hashlib
import json
import re
from dataclasses import dataclass


class SpecificationError(ValueError):
    """인증값을 포함하지 않는 명세 단계 중단 코드."""

    def __init__(self,code,**context):
        super().__init__(code)
        # 모델의 원문 값은 넣지 않는다. 서버가 만든 필드 경로와 형식·크기만 전달한다.
        self.context=context


MAX_TEXT_CHARACTERS=2000
MAX_DOCUMENT_BYTES=55_000


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def label(number):
    if type(number) is not int or not 1<=number<=999999:raise SpecificationError('SPEC_NUMBER_INVALID')
    return f'S{number:02d}'


def schema(*,work_products=False):
    text={'type':'string'}
    def obj(fields):return {'type':'object','additionalProperties':False,'properties':fields,'required':list(fields)}
    def array(item):return {'type':'array','items':item}
    registration={'files':array(text),'tests':array(text)}
    if work_products:registration['kind']={'type':'string','enum':['IMPLEMENTATION','RESEARCH']}
    return obj({'summary':text,'stated_requirements':array(obj({'text':text,'quote':text})),
        'proposed_user_flow':array(text),'success_cases':array(obj({'id':text,'input':text,'expected':text})),
        'failure_cases':array(obj({'id':text,'condition':text,'expected':text})),
        'non_goals':array(text),'assumptions':array(text),
        'open_questions':array(obj({'id':text,'question':text,'blocking':{'type':'boolean'}})),
        'acceptance_criteria':array(obj({'id':text,'description':text,'verification_hint':text})),
        'registration_candidates':obj(registration)})


def validate(document,sources):
    """목록 개수 제한 없이 형식, 원문 인용, 고유 ID와 문서 전체 크기를 검증한다."""
    def type_name(value):
        return {dict:'object',list:'array',str:'string',bool:'boolean',int:'integer',float:'number',type(None):'null'}.get(type(value),'unknown')
    def check(value,shape,path='$'):
        kind=shape['type']
        if kind=='object':
            if not isinstance(value,dict) or set(value)!=set(shape['required']):
                raise SpecificationError('SPEC_DOCUMENT_SHAPE_INVALID',path=path,expected='object with exact required fields',actual=type_name(value))
            for key,item in value.items():check(item,shape['properties'][key],path+'.'+key)
        elif kind=='array':
            if not isinstance(value,list):raise SpecificationError('SPEC_LIST_INVALID',path=path,expected='array',actual=type_name(value))
            for index,item in enumerate(value):check(item,shape['items'],f'{path}[{index}]')
        elif kind=='boolean':
            if type(value) is not bool:raise SpecificationError('SPEC_BOOLEAN_INVALID',path=path,expected='boolean',actual=type_name(value))
        elif not isinstance(value,str) or not value.strip() or len(value)>MAX_TEXT_CHARACTERS:
            raise SpecificationError('SPEC_TEXT_INVALID',path=path,expected='nonblank string',actual=type_name(value),limit=MAX_TEXT_CHARACTERS)
    candidates=document.get('registration_candidates',{}) if isinstance(document,dict) else {}
    modern=isinstance(candidates,dict) and 'kind' in candidates
    if modern and candidates['kind'] not in {'IMPLEMENTATION','RESEARCH'}:
        raise SpecificationError('SPEC_WORK_PRODUCT_KIND_INVALID')
    check(document,schema(work_products=modern))
    for key in ['proposed_user_flow','success_cases','failure_cases','acceptance_criteria']:
        if not document[key]:raise SpecificationError('SPEC_REQUIRED_CASES_MISSING',path='$.'+key,expected='nonempty array',actual=0)
    for key,prefix in [('success_cases','SC'),('failure_cases','FC'),('open_questions','Q'),('acceptance_criteria','AC')]:
        seen=set()
        for index,item in enumerate(document[key]):
            match=re.fullmatch(prefix+r'([0-9]{2,6})',item['id'])
            if not match or item['id']!=f'{prefix}{int(match[1]):02d}' or int(match[1])<1 or item['id'] in seen:
                raise SpecificationError('SPEC_CASE_ID_INVALID',path=f'$.{key}[{index}].id',expected='unique canonical '+prefix+' ID')
            seen.add(item['id'])
    source='\n'.join(sources).replace('\r\n','\n')
    for index,item in enumerate(document['stated_requirements']):
        if item['quote'].replace('\r\n','\n') not in source:
            raise SpecificationError('SPEC_USER_QUOTE_NOT_FOUND',path=f'$.stated_requirements[{index}].quote',expected='quote present in source')
    size=len(json.dumps(document,ensure_ascii=False).encode())
    if size>MAX_DOCUMENT_BYTES:raise SpecificationError('SPEC_DOCUMENT_TOO_LARGE',path='$',limit=MAX_DOCUMENT_BYTES,actual=size)
    return document


def render(document,source):
    lines=['# 요구사항 제안','',document['summary'],'',
        '사용자 원문에서 확인한 내용과 AI의 제안을 구분합니다. 명세 확정은 코드 수정 승인이 아닙니다.','',
        '## 사용자 원문과 연결한 내용','']
    for item in document['stated_requirements']:lines+=['- '+item['text'],'  - 인용: '+item['quote']]
    for key,title in [('proposed_user_flow','제안하는 사용자 흐름'),('non_goals','제안하는 제외 범위'),('assumptions','아직 제안인 가정')]:
        lines+=['',f'## {title}','',*['- '+item for item in document[key]]]
    for key,title,field in [('success_cases','제안하는 성공 동작','input'),('failure_cases','제안하는 실패 동작','condition')]:
        lines+=['',f'## {title}','']
        for item in document[key]:lines+=['- '+item['id']+': '+item[field]+' → '+item['expected']]
    lines+=['','## 미확정 질문','']
    for item in document['open_questions']:lines+=['- '+item['id']+(' [확정 필요] ' if item['blocking'] else ' [참고] ')+item['question']]
    lines+=['','## 제안하는 완료 조건','']
    for item in document['acceptance_criteria']:lines+=['- '+item['id']+': '+item['description'],'  - 확인 방법: '+item['verification_hint']]
    lines+=['','## 등록 후보, 아직 수정 권한 없음','',*['- 파일: '+p for p in document['registration_candidates']['files']],
        *['- 테스트: '+p for p in document['registration_candidates']['tests']],'',
        'Issue: '+source['issue_url'],'기준 커밋: `'+source['base_commit']+'`',
        '입력 자료 해시: `'+digest(source)+'`','',
        '인용 일치는 의미가 정확하다는 보장이 아닙니다. 원문 요약과 제안의 타당성은 개발자가 검토합니다.']
    if 'kind' in document['registration_candidates']:
        lines += ['', '산출물 종류: '+document['registration_candidates']['kind'],
            'RESEARCH의 파일 목록은 읽기 전용 참고 후보이며 수정 허용 목록이 아닙니다. 조사 결과 문서만 별도 A 승인 후 작성합니다.']
    context=source.get('context_bundle')
    if context:
        lines+=['','## 연결한 상위 결정과 참고 저장소','']
        parent=context.get('approved_parent')
        if parent:lines += [f"- 상위 #{parent['parent_issue']}, {parent['specification_label']}, F{parent['feature_version']:02d}, {parent['assigned_task']['key']}"]
        for repository in context['repositories']:
            lines += ['- '+repository['repository']+': '+(repository['revision'] if repository['availability']=='AVAILABLE' else '참고 자료 접근 불가, '+repository['reason'])]
        lines += ['- 문맥 스냅샷: `'+context['snapshot_sha256']+'`','참고 자료는 고정된 저장소 정의이며 운영 적용이나 코드 수정 승인을 뜻하지 않습니다.']
    return '\n'.join(lines)


@dataclass(frozen=True)
class Command:
    action:str
    target:str=''
    instructions:str=''


def parse_command(body):
    if not isinstance(body,str):return Command('ignore')
    text=body.strip();first,_,rest=text.partition('\n');first=first.rstrip('\r').strip()
    match=re.fullmatch(r'#하네스명세(승인|수정) (S[0-9]{2,6})',first)
    if not match:return Command('invalid' if first.startswith('#하네스명세') else 'ignore')
    action,target=match.groups()
    number=int(target[1:])
    if number<1 or number>999999 or target!=label(number) or len(text.encode())>20_000:return Command('invalid')
    if action=='승인':return Command('invalid') if rest.strip() else Command('accept',target)
    return Command('revise',target,rest.strip()) if rest.strip() else Command('invalid')
