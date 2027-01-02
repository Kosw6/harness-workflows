"""조사 원문을 보존하면서 개발자가 검토할 제목·표·결정 사항을 구성한다."""
import html
import json
import re


def schema(findings, unknowns):
    def obj(fields):return {'type':'object','additionalProperties':False,'required':list(fields),'properties':fields}
    def arr(value):return {'type':'array','items':value}
    text={'type':'string'}
    refs=arr({'type':'integer','minimum':0,'maximum':max(0,findings-1)})
    unknown_refs=arr({'type':'integer','minimum':0,'maximum':max(0,unknowns-1)})
    return obj({'title':text,'purpose':text,'key_points':arr(text),
        'facts':arr(obj({'title':text,'points':arr(text),'finding_ids':refs})),
        'scenarios':arr(obj({'title':text,'kind':{'type':'string','enum':['SUCCESS','FAILURE','REGRESSION']},
            'as_of':text,'question':text,'previous_context':text,
            'inputs':obj({'columns':arr(text),'rows':arr(arr(text))}),
            'interpreted_conditions':arr(text),'expected_results':arr(text),'next_context':text,
            'reviewer_checks':arr(text),'finding_ids':refs})),
        'decisions':arr(obj({'question':text,'choices':arr(obj({'choice':text,'impact':text})),'unknown_ids':unknown_refs})),
        'limitations':arr(obj({'title':text,'description':text,
            'category':{'type':'string','enum':['EVIDENCE_GAP','MODEL_OBSERVATION']},'unknown_ids':unknown_refs}))})


def check(view, document):
    from harness.state import HarnessError
    def fail():raise HarnessError('REPORT_VIEW_INVALID')
    def shape(value, fields):
        if not isinstance(value,dict) or set(value)!=set(fields):fail()
    def text(value, limit=240):
        if not isinstance(value,str) or not value.strip() or len(value)>limit:fail()
    def title(value):
        text(value,100)
        if re.fullmatch(r'[\s,AC0-9]+',value):fail()
    def values(value, minimum=1, maximum=100):
        if not isinstance(value,list) or not minimum<=len(value)<=maximum:fail()
    def strings(value):
        values(value)
        for item in value:text(item)
    def ids(value, total, used):
        values(value)
        if any(type(i) is not int or not 0<=i<total for i in value) or len(set(value))!=len(value):fail()
        used.update(value)
    shape(view,('title','purpose','key_points','facts','scenarios','decisions','limitations'))
    title(view['title']);text(view['purpose'],600);strings(view['key_points'])
    if len(view['key_points'])>8 or len(json.dumps(view,ensure_ascii=False).encode())>120_000:fail()
    seen_f=set();seen_u=set()
    values(view['facts'])
    for item in view['facts']:
        shape(item,('title','points','finding_ids'));title(item['title']);strings(item['points'])
        ids(item['finding_ids'],len(document['findings']),seen_f)
    values(view['scenarios'],0)
    for item in view['scenarios']:
        shape(item,('title','kind','as_of','question','previous_context','inputs','interpreted_conditions','expected_results','next_context','reviewer_checks','finding_ids'))
        title(item['title'])
        if item['kind'] not in {'SUCCESS','FAILURE','REGRESSION'}:fail()
        for name in ('as_of','question','previous_context','next_context'):text(item[name],400)
        for name in ('interpreted_conditions','expected_results','reviewer_checks'):strings(item[name])
        table=item['inputs'];shape(table,('columns','rows'));values(table['columns'],1,12);values(table['rows'],1,100)
        for column in table['columns']:text(column,80)
        for row in table['rows']:
            if not isinstance(row,list) or len(row)!=len(table['columns']):fail()
            for cell in row:text(cell,240)
        ids(item['finding_ids'],len(document['findings']),seen_f)
    values(view['decisions'],0);values(view['limitations'],0)
    for item in view['decisions']:
        shape(item,('question','choices','unknown_ids'));text(item['question'],400);values(item['choices'],1,8)
        for choice in item['choices']:
            shape(choice,('choice','impact'));text(choice['choice']);text(choice['impact'],400)
        ids(item['unknown_ids'],len(document['unknowns']),seen_u)
    for item in view['limitations']:
        shape(item,('title','description','category','unknown_ids'));title(item['title']);text(item['description'],600)
        if item['category'] not in {'EVIDENCE_GAP','MODEL_OBSERVATION'}:fail()
        ids(item['unknown_ids'],len(document['unknowns']),seen_u)
    if seen_f!=set(range(len(document['findings']))) or seen_u!=set(range(len(document['unknowns']))):
        raise HarnessError('REPORT_VIEW_SOURCE_COVERAGE_REQUIRED')
    return view


GUIDANCE='''
개발자 검토용 보고서 양식 v2를 작성한다. 제목은 AC 번호 대신 내용의 의미를 설명한다.
key_points에는 핵심 결론을 짧게 쓰고, facts는 현재 코드·저장 계약에서 확인한 사실만 정리한다.
scenarios에는 설계한 사례를 질문, 기준 시각, 이전 문맥, 가짜 입력 표, 해석 조건,
기대 결과, 다음 문맥과 검토 질문으로 분리한다. 실제 실행한 것처럼 쓰지 않는다.
숫자와 날짜, 시리즈, 단위, 경계 및 실패 조건을 원문과 다르게 바꾸지 않는다.
설명과 표의 범위는 '①부터 ③까지', '2027-01-05부터 2027-01-06까지'처럼 쓴다.
범위 연결에 물결표(~)나 취소선 문법(~~)을 사용하지 않는다.
JSON 문자열은 순수 텍스트로 반환한다. Markdown 이스케이프와 HTML 엔티티는 서버가 처리한다.
원본 식별자·URL·코드에 물결표가 실제로 포함되면 그 값은 바꾸지 않는다.
decisions에는 아직 결정하지 않은 정책과 선택에 따른 영향을 쓴다. 모델이 정책을 채택하지 않는다.
limitations에는 접근하지 못한 근거 또는 모델 관측 시점의 한계를 구분한다.
모델이 직접 파일을 생성하거나 검증했다고 말하지 않는다. 현재 하네스 상태는 서버가 별도 표시한다.
파일 생성·승인·PR·선행 머지를 직접 관측하지 못했다는 과거 진술은 MODEL_OBSERVATION으로 구분한다.
finding_ids와 unknown_ids는 제공된 원문 배열의 0부터 시작하는 인덱스다. 모든 원문 항목을 연결한다.
본문에는 SHA-256이나 긴 커밋 문자열을 반복하지 않는다. 출처와 AC 대응은 서버가 부록에 보존한다.
한 문장은 짧게 나누고 points·expected_results·reviewer_checks의 각 항목은 240자 이하로 쓴다.
이름·경로·함수나 참고 문서를 새로 지어내지 않는다. 새 조사나 명령·DB·외부 API 실행은 하지 않는다.
'''


def inline(value, *, literal_ranges=False):
    text=html.escape(str(value),quote=False).replace('|','&#124;').replace('\r','').replace('\n','<br>')
    if literal_ranges:
        # 원 데이터는 보존하고 출력 문자만 보호한다. 문자 참조는 취소선 문법으로 재해석되지 않는다.
        text=text.replace('\\','&#92;').replace('`','&#96;').replace('~','&#126;')
    return text


def table(columns, rows, *, literal_ranges=False):
    return ['| '+' | '.join(inline(v,literal_ranges=literal_ranges) for v in columns)+' |',
            '| '+' | '.join('---' for _ in columns)+' |',
            *['| '+' | '.join(inline(v,literal_ranges=literal_ranges) for v in row)+' |' for row in rows]]


def bullets(values, *, literal_ranges=False):
    return ['- '+inline(value,literal_ranges=literal_ranges) for value in values]
def finding_links(ids):return ', '.join(f'[F{i+1:02d}](#finding-f{i+1:02d})' for i in ids)
def unknown_links(ids):return ', '.join(f'[U{i+1:02d}](#unknown-u{i+1:02d})' for i in ids)


def render(document,context,sources):
    # 표시 규칙도 검증 자료의 일부다. 필드가 없는 과거 v2는 기존 출력 그대로 유지한다.
    literal=document.get('text_render_version',1)==2
    def clean(value):return inline(value,literal_ranges=literal)
    def make_table(columns,rows):return table(columns,rows,literal_ranges=literal)
    def make_bullets(values):return bullets(values,literal_ranges=literal)

    view=check(document['review'],document)
    lines=['# '+clean(view['title']),'','## 목적과 현재 상태','',clean(view['purpose']),'',
        '문서 종류: **조사·검증 설계 보고서**. A 수행안을 실행해 만든 산출물이며 기능 실행 결과가 아닙니다.',
        '모델은 읽기 전용 조사 결과를 반환했고, 하네스가 문서 생성과 출처·계약 검증을 담당합니다.',
        '정책 결정, 설명의 타당성, PR 머지와 실제 동작 확인은 개발자 검토 대상입니다.','',
        '### 핵심 판단','',*make_bullets(view['key_points']),'','## 현재 확인한 사실','']
    for item in view['facts']:
        lines+=['### '+clean(item['title']),'',*make_bullets(item['points']),'','근거: '+finding_links(item['finding_ids']),'']
    lines+=['## 검증 사례 설계','', '아래 값과 응답은 합성 자료로 만든 기대 결과입니다. 실제 서비스 응답이나 테스트 통과 기록이 아닙니다.','']
    if not view['scenarios']:lines+=['이 조사에서 별도로 설계한 실행 사례는 없습니다.','']
    kinds={'SUCCESS':'정상','FAILURE':'실패','REGRESSION':'회귀'}
    for index,item in enumerate(view['scenarios'],1):
        lines+=[f'### 사례 {index:02d}. '+clean(item['title']),'',
            f"유형: {kinds[item['kind']]} / 상태: 설계 완료, 기능 실행 전",'',
            '**질문:** '+clean(item['question']),'','**기준 시각:** '+clean(item['as_of']),
            '','**이전 문맥:** '+clean(item['previous_context']),'','**가짜 입력**','',
            *make_table(item['inputs']['columns'],item['inputs']['rows']),'','**고정 해석·조회 조건**','',
            *make_bullets(item['interpreted_conditions']),'','**기대 결과**','',*make_bullets(item['expected_results']),
            '','**다음 문맥:** '+clean(item['next_context']),'','**개발자가 확인할 점**','',
            *make_bullets(item['reviewer_checks']),'','근거: '+finding_links(item['finding_ids']),'']
    lines+=['## 개발자가 결정할 정책','']
    if not view['decisions']:lines+=['모델이 제시한 별도 정책 선택 항목은 없습니다.','']
    for index,item in enumerate(view['decisions'],1):
        lines+=[f'### 결정 {index:02d}. '+clean(item['question']),'','상태: 미결정. 이 문서가 선택지를 승인하지 않습니다.','',
            *make_table(['선택지','결과에 미치는 영향'],[[v['choice'],v['impact']] for v in item['choices']]),
            '','원문: '+unknown_links(item['unknown_ids']),'']
    lines+=['## 검증 범위와 한계','',
        '- 서버 검증: 문서 형식·원문 연결·완료 조건 대응·고정 커밋 출처 대조.',
        '- 미실행: 서비스 코드 테스트, 업무 DB 조회, 운영 배포 상태와 기능 동작 확인.',
        '- 자동 출처 대조만으로 설명의 의미적 타당성이 보장되지는 않습니다.','']
    for item in view['limitations']:
        kind='모델 반환 시점의 관측 범위' if item['category']=='MODEL_OBSERVATION' else '추가 근거 필요'
        lines+=['### '+clean(item['title']),'',f'구분: {kind}','',clean(item['description']),
            '','원문: '+unknown_links(item['unknown_ids']),'']
    lines+=['## 부록: 완료 조건과 출처','', '확정 명세: '+clean(context['label']),
            '명세 SHA-256: `'+context['spec_sha256']+'`','',
            '이하 원문은 모델이 반환한 관측 기록입니다. 과거의 파일 생성·검증 미관측 진술을 현재 하네스 상태로 해석하지 않습니다.','']
    unique={};offset=0;finding_refs=[]
    for finding in document['findings']:
        refs=[]
        for ref in finding['references']:
            proof=sources[offset];offset+=1
            key=(proof['repository'],proof['revision'],ref['path'],proof['sha256'])
            if key not in unique:unique[key]=f'E{len(unique)+1:02d}'
            refs.append(f"[{unique[key]}](#evidence-{unique[key].lower()}) {ref['start']}~{ref['end']}행")
        finding_refs.append(refs)
    rows=[]
    for index,item in enumerate(document['findings']):rows.append([f'F{index+1:02d}',', '.join(item['criteria']),'; '.join(finding_refs[index])])
    for index,item in enumerate(document['unknowns']):rows.append([f'U{index+1:02d}',', '.join(item['criteria']),'미확정/관측 범위 원문'])
    lines+=make_table(['원문 ID','대응 완료 조건','출처 구간'],rows)
    lines+=['','<details>','<summary>조사 원문과 미확정 항목 펼치기</summary>','',
            '**모델 원문 요약:** '+clean(document['summary']),'']
    for index,item in enumerate(document['findings']):
        lines+=[f'<a id="finding-f{index+1:02d}"></a>',f'### F{index+1:02d}','',clean(item['statement']),'']
    for index,item in enumerate(document['unknowns']):
        lines+=[f'<a id="unknown-u{index+1:02d}"></a>',f'### U{index+1:02d}','',clean(item['question']),
            '','영향: '+clean(item['impact']),'','후속 확인: '+clean(item['next_action']),'']
    lines+=['</details>','','<details>','<summary>파일별 고정 커밋과 해시 펼치기</summary>','']
    for (repository,revision,path,signature),ident in unique.items():
        lines+=[f'<a id="evidence-{ident.lower()}"></a>',f'### {ident}','',
            '- 저장소: '+clean(repository),'- 파일: `'+inline(path)+'`',
            '- 고정 커밋: `'+revision+'`','- 파일 SHA-256: `'+signature+'`','']
    lines+=['</details>','','문서 양식 버전: 2. 원문·승인·이전 판본은 하네스 이력에 보존됩니다.','']
    # 부록 표에는 서버가 만든 링크를 살린다. 임의 모델 문자열의 HTML은 위에서 이스케이프한다.
    return '\n'.join(lines)
