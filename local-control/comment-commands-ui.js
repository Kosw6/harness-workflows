async function loadCommentCommands(){
 try{const data=await api('/api/comment-commands');byId('commentCommandEnabled').checked=data.policy.enabled;byId('commentCommandInterval').value=data.policy.interval_seconds;
  const box=byId('commentCommandHistory');box.replaceChildren();
  for(const profile of data.profiles||[]){const title=document.createElement('h3');title.textContent=profile.repository;box.appendChild(title);
   for(const command of profile.commands||[]){const p=document.createElement('p');p.textContent=`#${command.issue_number}, ${command.action} ${command.target||''}, ${command.status}${command.error_code?' / '+command.error_code:''}`;box.appendChild(p);}
  }
  byId('commentCommandNotice').textContent='PC가 꺼져 있으면 GitHub Actions가 원문을 Neon에 보존합니다. 로컬 실행기가 켜진 뒤 새 명령을 검증해 처리합니다.';
 }catch(error){byId('commentCommandNotice').textContent=error.message;}
}
byId('refreshCommentCommands').addEventListener('click',loadCommentCommands);
byId('saveCommentCommands').addEventListener('click',async()=>{
 if(!confirm('허용 저장소의 새 GitHub 명령 자동 처리를 설정할까요? 구현 승인과 구현 시작은 별도입니다.'))return;
 try{await api('/api/comment-commands/settings',{confirm:true,enabled:byId('commentCommandEnabled').checked,interval_seconds:Number(byId('commentCommandInterval').value)});await loadCommentCommands();}
 catch(error){byId('commentCommandNotice').textContent=error.message;}
});
byId('tickCommentCommands').addEventListener('click',async()=>{
 if(!confirm('새 GitHub 명령을 한 번 확인하고 허용된 다음 단계 하나를 실행할까요? 제안 생성은 로컬 Codex를 사용할 수 있습니다.'))return;
 try{const result=await api('/api/comment-commands/tick',{confirm:true});byId('commentCommandNotice').textContent=JSON.stringify(result,null,2);await loadCommentCommands();}
 catch(error){byId('commentCommandNotice').textContent='자동 재시도하지 않았습니다. '+error.message;}
});
loadCommentCommands();
