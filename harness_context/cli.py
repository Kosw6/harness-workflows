"""등록된 커밋의 목록·검색·본문만 JSON으로 반환하는 읽기 전용 CLI."""
import argparse
import json
import sys
from .contracts import ContextError
from .resolver import load_snapshot,query_snapshot

def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description='등록된 참고 저장소를 읽기 전용으로 조회합니다.')
    parser.add_argument('--root',required=True);parser.add_argument('--snapshot',required=True)
    parser.add_argument('operation',choices=['list','files','search','read'])
    parser.add_argument('--repository');parser.add_argument('--query');parser.add_argument('--path')
    parser.add_argument('--start',type=int,default=1);parser.add_argument('--end',type=int)
    args=parser.parse_args();request={'operation':args.operation}
    if args.operation!='list':request['repository_id']=args.repository
    if args.operation=='search':request['query']=args.query
    if args.operation=='read':request.update(path=args.path,start=args.start,end=args.end)
    try:
        result=query_snapshot(load_snapshot(args.root,args.snapshot),request)
        print(json.dumps(result,ensure_ascii=False));return 0
    except ContextError as error:
        print(json.dumps({'error':str(error)},ensure_ascii=False));return 1

if __name__=='__main__':raise SystemExit(main())
