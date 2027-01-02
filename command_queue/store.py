"""실행 계정의 저장소 범위 안에서 고정 Neon 함수만 호출한다."""
from contextlib import contextmanager
import re
from .contracts import CommandError

class Store:
    FUNCTIONS={'events':3,'ack':2,'enqueue':9,'get':2,'list':1,'claim':4,'assert':3,'heartbeat':4,'finish':6,
        'defer':5,'issue':2,'bind':3,'managed':1}
    def __init__(self,root,connection_factory=None):self.root=root;self.factory=connection_factory or self.connection
    @contextmanager
    def connection(self):
        import psycopg
        from task_queue.store import load_dsn
        with psycopg.connect(load_dsn(self.root),connect_timeout=8,options='-c statement_timeout=8000') as c:yield c
    def call(self,name,*args):
        if name not in self.FUNCTIONS or len(args)!=self.FUNCTIONS[name]:raise CommandError('COMMAND_FUNCTION_NOT_ALLOWED')
        from psycopg.types.json import Jsonb
        values=[Jsonb(v) if isinstance(v,(dict,list)) else v for v in args]
        try:
            with self.factory() as c:return c.execute('SELECT harness.command_'+name+'('+','.join(['%s']*len(args))+')',values).fetchone()[0]
        except CommandError:raise
        except Exception as error:
            message=getattr(getattr(error,'diag',None),'message_primary','') or ''
            if re.fullmatch('COMMAND_[A-Z0-9_]{1,100}',message):raise CommandError(message) from None
            raise CommandError('COMMAND_DATABASE_UNAVAILABLE') from None
