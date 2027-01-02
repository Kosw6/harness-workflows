"""F 수정 요청은 새 버전 검토를 요구한다. 같은 버전의 승인으로 덮지 않는다."""
def revision_pending(profile,parent,record,api):
    from requirement_intake.service import check_comment
    header=f'#하네스분해수정 F{record["version"]:02d}'
    for comment in api.comments(parent):
        body=comment.get('body') or '';first,_,rest=body.partition('\n')
        if first.rstrip('\r').strip()!=header or not rest.strip():continue
        try:check_comment(comment,profile,parent,record['publication']['created_at'])
        except Exception:continue
        return True
    return False
