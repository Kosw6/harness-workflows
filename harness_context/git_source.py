"""허용된 Git 객체를 읽기만 한다. checkout, fetch, 실행, DB 접속은 제공하지 않는다."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit
from .contracts import ContextError,permitted,relative_path

def git(checkout,*args):
    checkout=Path(checkout)
    env={key:value for key,value in os.environ.items() if not key.upper().startswith('GIT_')}
    try:
        result=subprocess.run(['git','--no-optional-locks','-c','safe.directory='+checkout.as_posix(),'-C',str(checkout),*args],
            capture_output=True,timeout=30,env=env)
        if result.returncode:raise ContextError('CONTEXT_GIT_READ_FAILED')
        if len(result.stdout)>16000000:raise ContextError('CONTEXT_GIT_RESULT_TOO_LARGE')
        return result.stdout
    except (OSError,subprocess.TimeoutExpired):raise ContextError('CONTEXT_GIT_UNAVAILABLE') from None

def remote_repository(url):
    if url.startswith('git@github.com:'):path=url[len('git@github.com:'):]
    else:
        parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.hostname!='github.com' or parsed.password or parsed.query or parsed.fragment:raise ContextError('CONTEXT_REMOTE_REJECTED')
        path=parsed.path.lstrip('/')
    return path.removesuffix('.git').rstrip('/')

class LocalGitSource:
    def freeze(self,entry,*,revision=None):
        checkout=Path(entry['checkout']).resolve()
        if Path(entry['checkout']).is_symlink() or git(checkout,'rev-parse','--show-toplevel').decode().strip().replace('\\','/').casefold()!=checkout.as_posix().casefold():
            raise ContextError('CONTEXT_CHECKOUT_CHANGED')
        if remote_repository(git(checkout,'remote','get-url','origin').decode().strip()).casefold()!=entry['repository'].casefold():raise ContextError('CONTEXT_REMOTE_CHANGED')
        if revision is not None and not re.fullmatch(r'[a-f0-9]{40}',revision):raise ContextError('CONTEXT_REVISION_INVALID')
        sha=git(checkout,'rev-parse','--verify',(revision or entry['ref'])+'^{commit}').decode().strip()
        if not re.fullmatch(r'[a-f0-9]{40}',sha):raise ContextError('CONTEXT_REVISION_INVALID')
        return dict(entry)|{'checkout':str(checkout),'revision':sha,'basis':'COMMITTED_SOURCE','operational_state_verified':False}
    def files(self,entry):
        rows=[]
        for raw in git(entry['checkout'],'ls-tree','-rz','--full-tree',entry['revision']).split(b'\0'):
            if not raw:continue
            meta,path=raw.split(b'\t',1);mode,kind,oid=meta.decode().split();path=path.decode('utf-8')
            if mode in {'100644','100755'} and kind=='blob' and permitted(path,entry['reference_paths']):rows.append({'path':path,'object_id':oid})
        return rows
    def _bytes(self,entry,path,limits):
        relative_path(path)
        if not permitted(path,entry['reference_paths']):raise ContextError('CONTEXT_PATH_NOT_ALLOWED')
        mode=git(entry['checkout'],'ls-tree',entry['revision'],'--',path).split(b' ',1)[0]
        if mode not in {b'100644',b'100755'}:raise ContextError('CONTEXT_FILE_UNAVAILABLE')
        locator=entry['revision']+':'+path
        if int(git(entry['checkout'],'cat-file','-s',locator))>limits['max_file_bytes']:raise ContextError('CONTEXT_FILE_TOO_LARGE')
        raw=git(entry['checkout'],'show',locator)
        if len(raw)>limits['max_file_bytes']:raise ContextError('CONTEXT_FILE_TOO_LARGE')
        if b'\0' in raw:raise ContextError('CONTEXT_REFERENCE_NOT_TEXT')
        try:text=raw.decode('utf-8-sig')
        except UnicodeError:raise ContextError('CONTEXT_REFERENCE_NOT_TEXT') from None
        return raw,text
    def read(self,entry,path,limits,*,start=1,end=None):
        if type(start) is not int or start<1 or (end is not None and (type(end) is not int or end<start)):raise ContextError('CONTEXT_LINE_RANGE_INVALID')
        raw,text=self._bytes(entry,path,limits);lines=text.splitlines();requested=len(lines) if end is None else min(end,len(lines))
        stop=min(requested,start+limits['max_read_lines']-1);excerpt='\n'.join(lines[start-1:stop])
        if len(excerpt.encode('utf-8'))>limits['max_read_bytes']:raise ContextError('CONTEXT_READ_RESULT_TOO_LARGE')
        return {'repository':entry['repository'],'repository_id':entry['id'],'revision':entry['revision'],'path':path,
            'sha256':hashlib.sha256(raw).hexdigest(),'start_line':start,'end_line':stop,'total_lines':len(lines),
            'text':excerpt,'truncated':stop<requested,'basis':'COMMITTED_SOURCE','operational_state_verified':False}
    def search(self,entry,query,limits):
        if not isinstance(query,str) or not query.strip() or len(query)>300:raise ContextError('CONTEXT_SEARCH_INVALID')
        files=self.files(entry);hits=[];scanned=0;size=0;omitted=0;truncated=False
        for item in files:
            if scanned>=limits['max_search_files'] or size>=limits['max_search_bytes']:truncated=True;break
            scanned+=1
            try:raw,text=self._bytes(entry,item['path'],limits)
            except ContextError as error:
                if str(error) in {'CONTEXT_FILE_TOO_LARGE','CONTEXT_REFERENCE_NOT_TEXT'}:omitted+=1;continue
                raise
            if size+len(raw)>limits['max_search_bytes']:truncated=True;break
            size+=len(raw)
            for number,line in enumerate(text.splitlines(),1):
                if query.casefold() in line.casefold():
                    hits.append({'path':item['path'],'line':number,'excerpt':line[:500]})
                    if len(hits)>=limits['max_results']:truncated=True;break
            if truncated:break
        return {'repository':entry['repository'],'repository_id':entry['id'],'revision':entry['revision'],'query':query,
            'hits':hits,'files_scanned':scanned,'bytes_scanned':size,'omitted_files':omitted,'truncated':truncated,
            'basis':'COMMITTED_SOURCE','operational_state_verified':False}
