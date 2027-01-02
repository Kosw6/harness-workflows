"""S의 참고 후보를 쓰기 권한으로 오인하지 않고 작업 산출물을 정한다."""
import json
from pathlib import Path


def research(manifest):
    return manifest.get('work_product', {}).get('kind') == 'RESEARCH'


def output_path(issue):
    if type(issue) is not int or issue < 1:
        raise ValueError('REGISTRATION_RESEARCH_ISSUE_INVALID')
    return f'docs/harness-research/issue-{issue}.md'


PLACEHOLDER = '# 조사 결과\n\n아직 승인된 조사 결과가 없습니다.\n'


def prepare(root, state, binding, draft):
    """승인 명세는 수정하지 않는다. 구 명세의 모드는 별도 개발자 결정에 정확히 묶는다."""
    from requirement_intake.contracts import digest, SpecificationError
    candidates = draft['document']['registration_candidates']
    kind = candidates.get('kind', 'IMPLEMENTATION')
    receipt = Path(root)/'.harness-runs/requirements'/state['intake_id']/'registration-kind.json'
    if receipt.exists():
        from task_registration.catalog import read_json
        choice = read_json(receipt)
        expected = {'version', 'authority', 'kind', 'binding', 'candidates_sha256', 'reason'}
        if (set(choice) != expected or choice['version'] != 1
                or choice['authority'] != 'LOCAL_DEVELOPER' or choice['binding'] != binding
                or choice['candidates_sha256'] != digest(candidates)
                or choice['kind'] != 'RESEARCH' or not isinstance(choice['reason'], str)
                or not choice['reason'].strip()):
            raise SpecificationError('SPEC_REGISTRATION_KIND_CHANGED')
        # 이미 종류를 확정한 새 명세에는 과거 보정 결정을 적용하지 않는다.
        if 'kind' in candidates:
            raise SpecificationError('SPEC_REGISTRATION_KIND_ALREADY_DEFINED')
        kind = choice['kind']
    if kind == 'IMPLEMENTATION':
        return {'allowed_files': candidates['files'], 'verification_tests': candidates['tests']}
    if kind != 'RESEARCH':
        raise SpecificationError('SPEC_WORK_PRODUCT_KIND_INVALID')
    if not draft['source'].get('context_bundle'):
        raise SpecificationError('SPEC_RESEARCH_REFERENCE_CONTEXT_REQUIRED')
    return {'allowed_files': [output_path(state['issue_number'])], 'verification_tests': [],
            'work_product': {'version': 1, 'kind': 'RESEARCH',
                'output_file': output_path(state['issue_number']),
                'reference_files': candidates['files']}}


def validate_request(data):
    """조사는 지정 문서 한 개만 쓴다. 임의 소스 수정과 빈 pytest 실행은 허용하지 않는다."""
    from task_registration.catalog import RegistrationError, relative_path
    from harness_context.contracts import relative_path as reference_path, permitted
    product = data.get('work_product')
    if (not isinstance(product, dict)
            or set(product) != {'version', 'kind', 'output_file', 'reference_files'}
            or product['version'] != 1 or product['kind'] != 'RESEARCH'
            or product['output_file'] != output_path(data['issue_number'])
            or data['allowed_files'] != [product['output_file']]
            or data['verification_tests'] != [] or not data.get('specification')):
        raise RegistrationError('REGISTRATION_RESEARCH_SCOPE_INVALID')
    files = product['reference_files']
    if (not isinstance(files, list) or not files or any(not isinstance(p, str) for p in files)
            or len(files) != len(set(files))
            or len(json.dumps(files).encode()) > 100_000):
        raise RegistrationError('REGISTRATION_REFERENCE_LIST_INVALID')
    for item in files:
        relative_path(item)
        try:
            reference_path(item)
            if not permitted(item, [item]):
                raise ValueError()
        except ValueError:
            raise RegistrationError('REGISTRATION_REFERENCE_PATH_INVALID') from None
    return product


def preview_references(root, data, profile, base, tree):
    """정확히 승인한 S에서 파생된 계약인지, 참고 파일이 커밋된 일반 파일인지 대조한다."""
    from task_registration.catalog import RegistrationError, read_json
    from requirement_intake.binding import validate_local
    from requirement_intake.contracts import SpecificationError
    binding = data['specification']
    state = validate_local(root, binding, profile, data['issue_number'], base)
    draft = read_json(Path(root)/'.harness-runs/requirements'/binding['intake_id']/f"proposal-{binding['spec_number']}.json")
    try:
        derived = prepare(root, state, binding, draft)
    except SpecificationError as error:
        raise RegistrationError(str(error)) from None
    if any(data.get(k) != value for k, value in derived.items()):
        raise RegistrationError('REGISTRATION_RESEARCH_CONTRACT_CHANGED')
    if any(tree.get(name) not in {'100644', '100755'} for name in data['work_product']['reference_files']):
        raise RegistrationError('REGISTRATION_REFERENCE_NOT_COMMITTED')
    if data['work_product']['output_file'] in tree:
        raise RegistrationError('REGISTRATION_RESEARCH_OUTPUT_ALREADY_EXISTS')


ANALYSIS_GUIDANCE = '''
이 작업의 산출물은 조사 보고서다. 서비스 코드와 DB, 테스트를 수정하지 않는다.
허용 파일은 보고서 한 개이며 reference_files는 읽기 전용 참고 대상이다.
affected_files에는 보고서 경로만 넣고 조사 방법과 출처 확인, 미확정 사항을 구분한다.
서버가 다음 작업에서 수행할 검증은 보고서 무결성, 완료 조건 대응, 고정 커밋 출처 대조다.
코드 테스트를 실행하거나 존재하지 않는 실패 재현을 만들지 않는다.
상관관계와 설명의 타당성은 자동 출처 대조만으로 보장되지 않으므로 개발자가 검토한다.
'''
