"""명세 제안 단계의 고정 CLI. 구현 승인이나 코드 수정 명령을 제공하지 않는다."""
import argparse
import json
import sys
from pathlib import Path
from .service import IntakeService
from .contracts import SpecificationError

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('command',choices=['overview','create','show','propose','publish','sync','registration']);parser.add_argument('--intake')
    args=parser.parse_args()
    try:
        service=IntakeService(args.root)
        if args.command=='overview':result=service.overview()
        elif args.command=='create':
            raw=sys.stdin.buffer.read(8193)
            if len(raw)>8192:raise SpecificationError('SPEC_INPUT_TOO_LARGE')
            result=service.create(json.loads(raw))
        else:result=getattr(service,args.command)(args.intake)
        print(json.dumps(result,ensure_ascii=False,default=str));return 0
    except Exception as error:
        code=str(error) if isinstance(error,SpecificationError) else 'SPEC_LOCAL_DATA_UNAVAILABLE'
        result={'error':code}
        if isinstance(error,SpecificationError) and error.context:result['validation']=error.context
        print(json.dumps(result,ensure_ascii=False));return 2

if __name__=='__main__':raise SystemExit(main())
