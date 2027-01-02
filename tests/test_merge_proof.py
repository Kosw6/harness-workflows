"""병합 증거의 혼입·누락·조회 실패가 완료로 처리되지 않는지 무과금 검증한다."""
import copy
import io
import json
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError
from harness_context import merge_proof as module
from harness_context.merge_proof import complete_merge_proof, read_graphql, MergeProofError


def fixture():
    pr={'number':15,'state':'closed','merged':True,'merged_at':'2027-01-02T01:41:47Z',
        'html_url':'https://github.com/example/service/pull/15',
        'head':{'sha':'a'*40,'repo':{'full_name':'example/service'}},
        'base':{'ref':'main','repo':{'full_name':'example/service'}}}
    other={'number':15,'url':pr['html_url'],'merged':True,'mergedAt':pr['merged_at'],
        'headRefOid':'a'*40,'baseRefName':'main','mergeCommit':{'oid':'b'*40}}
    return pr,{'data':{'repository':{'nameWithOwner':'example/service','pullRequest':other}}}


class MergeProofTests(unittest.TestCase):
    def test_exact_binding_completes_copy_without_changing_raw(self):
        pr,data=fixture();before=copy.deepcopy(pr);fetch=Mock(return_value=data)
        result=complete_merge_proof('example/service',15,pr,'synthetic',fetch=fetch)
        self.assertEqual('b'*40,result['merge_commit_sha']);self.assertEqual(before,pr)
        fetch.assert_called_once_with('synthetic',{'owner':'example','name':'service','number':15})
    def test_existing_rest_proof_uses_no_extra_request(self):
        pr,_=fixture();pr['merge_commit_sha']='c'*40;fetch=Mock()
        self.assertIs(pr,complete_merge_proof('example/service',15,pr,'synthetic',fetch=fetch));fetch.assert_not_called()
    def test_unmerged_pr_never_fetches_or_invents_proof(self):
        pr,_=fixture();pr['merged']=False;fetch=Mock()
        self.assertNotIn('merge_commit_sha',complete_merge_proof('example/service',15,pr,'synthetic',fetch=fetch));fetch.assert_not_called()
    def test_wrong_repository_number_head_base_or_time_is_rejected(self):
        mutations=[('number',16),('url','https://github.com/example/other/pull/15'),('merged',False),
            ('headRefOid','c'*40),('baseRefName','other'),('mergedAt','2027-01-03T00:00:00Z'),('mergeCommit',{'oid':'bad'})]
        for key,value in mutations:
            with self.subTest(key=key):
                pr,data=fixture();data['data']['repository']['pullRequest'][key]=value
                with self.assertRaises(MergeProofError):complete_merge_proof('example/service',15,pr,'synthetic',fetch=lambda *_:data)
        pr,data=fixture();data['data']['repository']['nameWithOwner']='example/other'
        with self.assertRaises(MergeProofError):complete_merge_proof('example/service',15,pr,'synthetic',fetch=lambda *_:data)
    def test_null_missing_errors_and_malformed_graphql_do_not_pass(self):
        for data in (None,{}, {'errors':[{'message':'private'}]}, {'data':{'repository':None}}):
            pr,_=fixture()
            with self.assertRaises(MergeProofError):complete_merge_proof('example/service',15,pr,'synthetic',fetch=lambda *_,v=data:v)
    def test_bad_rest_scope_rejected_before_read(self):
        for key,value in [('number',16),('html_url','https://example.com'),('state','open'),('head',{}),('base',{}),('merged_at',None),('merge_commit_sha','wrong')]:
            with self.subTest(key=key):
                pr,_=fixture();pr[key]=value;fetch=Mock()
                with self.assertRaises(MergeProofError):complete_merge_proof('example/service',15,pr,'synthetic',fetch=fetch)
                fetch.assert_not_called()
    def test_invalid_arguments_fail_before_network(self):
        pr,_=fixture()
        for repo,n in [('bad',15),('example/service',True),('example/service',0)]:
            with self.assertRaises(MergeProofError):complete_merge_proof(repo,n,pr,'synthetic')
    def response(self,raw):
        result=MagicMock();result.__enter__.return_value.read.return_value=raw;return result
    def test_network_is_fixed_read_query_not_merge_mutation(self):
        _,data=fixture()
        with patch.object(module,'build_opener') as build:
            build.return_value.open.return_value=self.response(json.dumps(data).encode())
            read_graphql('synthetic',{'owner':'example','name':'service','number':15})
        request=build.return_value.open.call_args.args[0];body=json.loads(request.data)
        self.assertEqual('https://api.github.com/graphql',request.full_url)
        self.assertTrue(body['query'].startswith('query('));self.assertNotIn('mutation',body['query'])
    def test_http_and_network_errors_are_sanitized(self):
        for error in (HTTPError('https://api.github.com',403,'private',{},io.BytesIO(b'secret')),URLError('private-secret')):
            with patch.object(module,'build_opener') as build:
                build.return_value.open.side_effect=error
                with self.assertRaises(MergeProofError) as result:read_graphql('synthetic',{})
                self.assertNotIn('private',str(result.exception));self.assertNotIn('secret',str(result.exception))
    def test_oversized_invalid_and_error_payloads_are_rejected(self):
        for raw in (b'x'*100001,b'not-json',b'[]',b'{"errors":[{"message":"private"}]}'):
            with patch.object(module,'build_opener') as build:
                build.return_value.open.return_value=self.response(raw)
                with self.assertRaises(MergeProofError):read_graphql('synthetic',{})


if __name__=='__main__':unittest.main()
