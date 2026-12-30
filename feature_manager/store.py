"""고정된 함수만 호출한다. 수집 역할에는 단계 확정 함수가 허용되지 않는다."""
from contextlib import contextmanager
from .model import FeatureError

class Store:
    FUNCTIONS={'get':3,'propose':5,'publish':4,'approve':4,'link':6,'snapshot':2,'parents':1,'child':2,
        'phase':6,'integration':4,'reserve_report':5,'finish_report':6}
    def __init__(self,root=None,connection_factory=None):self.root=root;self.factory=connection_factory or self.connection
    @contextmanager
    def connection(self):
        import psycopg
        if self.root is None:
            import os
            from shared.ingest_github import validate_connection
            dsn=validate_connection(os.environ['HARNESS_NEON_INGEST_URL'])
        else:
            from task_queue.store import load_dsn
            dsn=load_dsn(self.root)
        with psycopg.connect(dsn,connect_timeout=10) as connection:yield connection
    def call(self,name,*args):
        if name not in self.FUNCTIONS or len(args)!=self.FUNCTIONS[name]:raise FeatureError('FEATURE_FUNCTION_NOT_ALLOWED')
        from psycopg.types.json import Jsonb
        values=[Jsonb(value) if isinstance(value,(dict,list)) else value for value in args]
        try:
            with self.factory() as connection:return connection.execute('SELECT harness.feature_'+name+'('+','.join(['%s']*len(args))+')',values).fetchone()[0]
        except FeatureError:raise
        except Exception as error:
            message=getattr(getattr(error,'diag',None),'message_primary','') or ''
            import re
            if re.fullmatch('FEATURE_[A-Z0-9_]{1,100}',message):raise FeatureError(message) from None
            raise FeatureError('FEATURE_DATABASE_UNAVAILABLE') from None
