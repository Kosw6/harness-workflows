"""읽기 전용 모델의 조사 결과를 출처와 대조한 뒤 서버가 문서 한 개로 저장한다."""
import json
import xml.etree.ElementTree as ET
from pathlib import Path


def schema(criteria, *, format_version=1):
    text = {'type': 'string'}
    def obj(fields):
        return {'type': 'object', 'additionalProperties': False, 'properties': fields, 'required': list(fields)}
    def array(item):
        return {'type': 'array', 'items': item}
    ids = array({'type': 'string', 'enum': criteria})
    ref = obj({'repository_id': text, 'path': text, 'start': {'type': 'integer'}, 'end': {'type': 'integer'}})
    value = obj({'summary': text,
        'findings': array(obj({'criteria': ids, 'statement': text, 'references': array(ref)})),
        'unknowns': array(obj({'criteria': ids, 'question': text, 'impact': text, 'next_action': text}))})
    if format_version == 2:
        from .review_view import schema as review_schema
        value['properties'].update(format_version={'type':'integer','const':2}, review=review_schema(100,100))
        value['required'] += ['format_version','review']
    elif format_version != 1:
        raise ValueError('REPORT_FORMAT_UNSUPPORTED')
    return value


def check_document(document, criteria):
    from harness.state import HarnessError
    def error():
        raise HarnessError('REGISTRATION_RESEARCH_REPORT_INVALID')
    fields={'summary','findings','unknowns'}
    if isinstance(document,dict) and document.get('format_version') == 2:
        fields |= {'format_version','review'}
        if 'text_render_version' in document:
            if type(document['text_render_version']) is not int or document['text_render_version']!=2:error()
            fields.add('text_render_version')
    if not isinstance(document, dict) or set(document) != fields:
        error()
    if len(json.dumps(document, ensure_ascii=False).encode()) > 120_000:
        error()
    def text(value):
        if not isinstance(value, str) or not value.strip() or len(value) > 8000:
            error()
    text(document['summary'])
    covered = set()
    for key, fields in [('findings', {'criteria', 'statement', 'references'}),
                        ('unknowns', {'criteria', 'question', 'impact', 'next_action'})]:
        values = document[key]
        if not isinstance(values, list) or len(values) > 100:
            error()
        for item in values:
            if not isinstance(item, dict) or set(item) != fields:
                error()
            ids = item['criteria']
            if (not isinstance(ids, list) or not ids or any(not isinstance(v, str) for v in ids)
                    or len(ids) != len(set(ids)) or not set(ids) <= set(criteria)):
                error()
            covered.update(ids)
            if key == 'unknowns':
                for field in ['question', 'impact', 'next_action']:
                    text(item[field])
                continue
            text(item['statement'])
            refs = item['references']
            if not isinstance(refs, list) or not 1 <= len(refs) <= 20:
                error()
            for ref in refs:
                if (not isinstance(ref, dict) or set(ref) != {'repository_id', 'path', 'start', 'end'}
                        or type(ref['start']) is not int or type(ref['end']) is not int
                        or ref['start'] < 1 or ref['end'] < ref['start']):
                    error()
                text(ref['repository_id']); text(ref['path'])
    if not document['findings'] or covered != set(criteria):
        raise HarnessError('REGISTRATION_RESEARCH_CRITERIA_NOT_COVERED')
    if document.get('format_version') == 2:
        from .review_view import check
        check(document['review'],document)
    return document


def sources_for(harness, context, document):
    """모델의 경로와 행 범위만 입력받고 실제 커밋·파일 해시는 서버가 다시 읽는다."""
    from harness.state import HarnessError
    from harness_context.resolver import ContextResolver
    from harness_context.contracts import ContextError
    bundle = context.get('reference_context')
    if not bundle:
        raise HarnessError('REGISTRATION_RESEARCH_CONTEXT_REQUIRED')
    reader = ContextResolver(harness.root.parent)
    sources = []
    for finding in document['findings']:
        for ref in finding['references']:
            request = {'operation': 'read', **ref}
            try:
                proof = reader.query(bundle, request)['harness_reference']['result']
            except ContextError as error:
                raise HarnessError('REGISTRATION_RESEARCH_SOURCE_UNAVAILABLE') from error
            if (proof['start_line'] != ref['start'] or proof['end_line'] != ref['end']
                    or proof['truncated'] or not proof['text'].strip()):
                raise HarnessError('REGISTRATION_RESEARCH_SOURCE_RANGE_INVALID')
            sources.append({k: v for k, v in proof.items() if k not in {'text', 'total_lines', 'truncated'}})
    return sources


def render(document, context, sources):
    if document.get('format_version') == 2:
        from .review_view import render as render_review
        return render_review(document,context,sources)
    lines = ['# 조사 결과', '', document['summary'], '',
        '확정 명세: '+context['label'], '명세 SHA-256: `'+context['spec_sha256']+'`', '',
        '## 확인한 저장소 근거', '']
    index = 0
    for finding in document['findings']:
        lines += ['### '+', '.join(finding['criteria']), '', finding['statement'], '']
        for ref in finding['references']:
            proof = sources[index]; index += 1
            lines += [f"- {proof['repository']} @ `{proof['revision']}`, `{ref['path']}` {ref['start']}~{ref['end']}행",
                      '  - 파일 SHA-256: `'+proof['sha256']+'`']
        lines += ['']
    lines += ['## 미확정 사항과 후속 확인', '']
    for item in document['unknowns']:
        lines += ['- '+', '.join(item['criteria'])+': '+item['question'],
                  '  - 영향: '+item['impact'], '  - 다음 확인: '+item['next_action']]
    if not document['unknowns']:
        lines += ['별도로 보고된 미확정 사항 없음.']
    lines += ['', '## 검증 범위', '',
        '- 서버가 보고서 형식, 완료 조건 대응과 고정 커밋 원문의 경로·행·해시를 대조했습니다.',
        '- 출처가 있다는 사실만으로 설명과 결론의 타당성이 증명되지는 않습니다. 개발자가 최종 검토합니다.',
        '- 서비스 코드 실행, 운영 DB 조회와 실제 배포 상태 확인은 수행하지 않았습니다.', '']
    return '\n'.join(lines)


def complete(harness, state, plan, provider, prompt, *, phase='implementation-1'):
    """A 승인을 소비한 기존 실행 단계에서만 호출한다. 모델에는 쓰기 권한을 주지 않는다."""
    from harness.state import HarnessError, digest, write_json
    from .registration import ANALYSIS_GUIDANCE
    context = plan.get('specification_context') or {}
    criteria = [item['id'] for item in context.get('document', {}).get('acceptance_criteria', [])]
    if not criteria:
        raise HarnessError('REGISTRATION_RESEARCH_CRITERIA_REQUIRED')
    before = harness.snapshotter(harness.root, harness.manifest)
    from .review_view import GUIDANCE
    document = provider.execute(prompt+ANALYSIS_GUIDANCE+GUIDANCE+
        '\n조사 결과를 지정 JSON으로 반환한다. 파일을 수정하지 않는다. '
        '확인한 내용은 findings에 등록 저장소의 실제 경로와 행 범위를 붙인다. '
        'references의 start와 end는 참고 CLI가 실제 반환한 start_line과 end_line 범위 안에서 지정한다. '
        '긴 구간은 나누어 조회하고 여러 references로 기록한다. 잘린 요청 구간 전체를 확인했다고 쓰지 않는다. '
        '확인하지 못한 내용은 영향과 다음 확인을 unknowns에 남긴다. '
        '모든 완료 조건을 findings 또는 unknowns에 대응시키며 실제 코드 테스트 통과를 주장하지 않는다.',
        schema(criteria,format_version=2), phase=phase, writable=False,
        timeout=harness.manifest['implementation_timeout_seconds'])
    if harness.snapshotter(harness.root, harness.manifest) != before:
        raise HarnessError('READ_ONLY_ANALYSIS_CHANGED_SOURCE')
    if document.get('format_version') != 2:
        raise HarnessError('REPORT_FORMAT_V2_REQUIRED')
    # 새 산출물에만 서버가 표시 버전을 붙인다. 모델 응답 스키마는 그대로다.
    document={**document,'text_render_version':2}
    check_document(document, criteria)
    sources = sources_for(harness, context, document)
    raw = render(document, context, sources)
    from approval_bridge.delivery import secret_check
    secret_check(raw.encode('utf-8'))
    record = {'version': 2, 'run_id': state['run_id'], 'plan_sha256': state['plan_sha256'],
              'spec_sha256': context['spec_sha256'], 'document': document, 'sources': sources,
              'report_sha256': digest(raw)}
    write_json(harness.store.directory/'research-report.json', record)
    target = harness.root/harness.manifest['work_product']['output_file']
    if target.is_symlink() or not target.resolve().is_relative_to(harness.root):
        raise HarnessError('REGISTRATION_RESEARCH_OUTPUT_INVALID')
    target.write_text(raw, encoding='utf-8')


def verify(harness, target_root, xml_path, log_path):
    """같은 검증기를 실행 결과와 PR 조립본에 사용한다. pytest 자동 탐색은 하지 않는다."""
    from harness.state import HarnessError, digest
    from task_registration.catalog import read_json
    target_root = Path(target_root).resolve()
    state = harness.status()
    plan = read_json(harness.store.directory/'plan.json')
    record = read_json(harness.store.directory/'research-report.json')
    context = plan['specification_context']
    criteria = [item['id'] for item in context['document']['acceptance_criteria']]
    if (record['run_id'] != state['run_id'] or record['plan_sha256'] != state['plan_sha256']
            or record['spec_sha256'] != context['spec_sha256']):
        raise HarnessError('REGISTRATION_RESEARCH_REPORT_BINDING_CHANGED')
    document = check_document(record['document'], criteria)
    sources = sources_for(harness, context, document)
    if record['sources'] != sources:
        raise HarnessError('REGISTRATION_RESEARCH_SOURCES_CHANGED')
    raw = render(document, context, sources)
    target = target_root/harness.manifest['work_product']['output_file']
    if (target.is_symlink() or not target.resolve().is_relative_to(target_root)
            or target.read_text(encoding='utf-8') != raw or record['report_sha256'] != digest(raw)):
        raise HarnessError('REGISTRATION_RESEARCH_DOCUMENT_CHANGED')
    suite = ET.Element('testsuite', name='research-contracts', tests='3', failures='0', errors='0', skipped='0')
    for name in ['document_integrity', 'criteria_coverage', 'committed_source_provenance']:
        ET.SubElement(suite, 'testcase', classname='research_contract', name=name)
    Path(xml_path).write_bytes(ET.tostring(suite, encoding='utf-8', xml_declaration=True))
    Path(log_path).write_text('조사 계약 3개 확인. 서비스 코드 테스트와 의미적 타당성 평가는 미실행.\n', encoding='utf-8')
    return {'tests': 3, 'passed': 3, 'failures': 0, 'errors': 0, 'skipped': 0}
