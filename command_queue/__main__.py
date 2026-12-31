"""고정 로컬 명령만 제공한다. GitHub 본문에서 CLI 인자를 직접 실행하지 않는다."""
import argparse
import json
import sys
from pathlib import Path
from .service import Service,safe_error
from .contracts import CommandError,load_policy

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True,type=Path);parser.add_argument('command',choices=['tick','status','settings'])
    args=parser.parse_args()
    try:
        if args.command=='settings':
            raw=sys.stdin.buffer.read(4097)
            if len(raw)>4096:raise CommandError('COMMAND_SETTINGS_INVALID')
            data=json.loads(raw)
            if set(data)!={'enabled','interval_seconds'} or type(data['enabled']) is not bool or type(data['interval_seconds']) is not int or not 10<=data['interval_seconds']<=3600:raise CommandError('COMMAND_SETTINGS_INVALID')
            policy=load_policy(args.root);policy.update(data)
            from task_registration.service import write
            write(args.root/'command-policy.json',policy);result={'status':'SETTINGS_SAVED','policy':policy}
        else:result=getattr(Service(args.root),args.command)()
        from task_registration.service import write
        if args.command=='tick':write(args.root/'.harness-runs/commands/latest.json',result)
        print(json.dumps(result,ensure_ascii=False,default=str));return 0
    except Exception as error:
        print(json.dumps({'error':safe_error(error)}));return 2
if __name__=='__main__':raise SystemExit(main())
