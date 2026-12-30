"""로컬 관리자용 고정 명령. 구현과 이슈 종료 명령은 없다."""
import argparse
import json
import sys
from pathlib import Path
from .service import Service
from .model import FeatureError

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('command',choices=['overview','propose','sync','materialize','show','report','integration'])
    parser.add_argument('--intake');parser.add_argument('--profile');parser.add_argument('--parent',type=int)
    args=parser.parse_args()
    try:
        service=Service(args.root)
        if args.command=='overview':
            from task_registration.catalog import profiles,load_profile
            options=profiles(args.root);projects=[]
            for option in options:
                profile=load_profile(args.root,option['id'])
                for folder in (args.root/'.harness-runs/features').glob(str(profile['repository_id'])+'-*'):
                    try:parent=int(folder.name.split('-',1)[1])
                    except ValueError:continue
                    projects.append({'profile_id':profile['id'],'repository':profile['repository'],'parent_issue':parent})
            result={'profiles':options,'projects':projects}
        elif args.command=='propose':result=service.propose(args.intake)
        else:
            if type(args.parent) is not int or args.parent<1:raise FeatureError('FEATURE_PARENT_INVALID')
            if args.command=='integration':
                raw=sys.stdin.buffer.read(16001)
                if len(raw)>16000:raise FeatureError('FEATURE_INPUT_TOO_LARGE')
                result=service.integration(args.profile,args.parent,json.loads(raw))
            else:result=getattr(service,args.command)(args.profile,args.parent)
        print(json.dumps(result,ensure_ascii=False,default=str));return 0
    except Exception as error:
        code=str(error) if isinstance(error,FeatureError) else 'FEATURE_LOCAL_DATA_UNAVAILABLE'
        print(json.dumps({'error':code}));return 2
if __name__=='__main__':raise SystemExit(main())
