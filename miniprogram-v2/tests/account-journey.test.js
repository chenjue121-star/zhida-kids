const {test}=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const {storage}=require('./helpers');

function page(name,{loggedIn=true}={}) {
  const root=path.resolve(__dirname,'..');
  for(const key of Object.keys(require.cache)) {
    if(key.startsWith(root+'/services/') || key.startsWith(root+'/pages/'))delete require.cache[key];
  }
  const routes=[],platform=storage(),navigate=o=>routes.push(o.url);
  Object.assign(platform,{navigateTo:navigate,redirectTo:navigate,reLaunch:navigate,
    showToast(){},showModal:o=>o.success({confirm:true}),login:o=>o.success({code:'mock'})});
  global.wx=platform;
  let definition;
  global.Page=d=>definition=d;
  require('../pages/'+name+'/'+name);
  delete global.Page;
  const newPage=()=>({...definition,data:structuredClone(definition.data),setData(patch){
    for(const [key,value] of Object.entries(patch)) {
      const parts=key.split('.');
      let obj=this.data;
      for(const part of parts.slice(0,-1))obj=obj[part];
      obj[parts.at(-1)]=value;
    }
  }});
  const rt=require('../services/runtime').getRuntime();
  if(loggedIn)rt.session.set({token:'synthetic',user:{id:'u'}});
  rt.privacy.status=async()=>({accepted:true,guardian_accepted:true});
  return {rt,p:newPage(),newPage,platform,routes};
}
const event=data=>({currentTarget:{dataset:data}});
const tick=()=>new Promise(resolve=>setImmediate(resolve));

test('renewed consent opens an existing family even when entry updates the context epoch',async()=>{
  const {p,rt,routes}=page('privacy');
  p.onLoad({mode:'consent'});
  p.setData({ready:true,policy:{ready:true,version:'v2'},accepted:true,guardian:true});
  rt.privacy.accept=async()=>{};
  rt.api.request=async url=>url==='/me'?{families:[{id:'f'}]}:[{id:'c'}];
  await p.accept();
  assert.deepEqual(routes,['/pages/home/home']);
  assert.deepEqual(rt.context.capture().current,{familyId:'f',childId:'c'});
});

test('late entry does not restore a family or redirect over a page opened during loading',async()=>{
  const {p,rt,routes}=page('onboarding');
  let finish;
  rt.api.request=async url=>url==='/me'?{families:[{id:'old'}]}:new Promise(r=>finish=r);
  p.onLoad();
  const opening=p.onShow();
  await tick();
  p.onHide();
  finish([{id:'old-child'}]);
  await opening;
  assert.deepEqual(routes,[]);
  assert.equal(rt.session.read('_','family'),undefined);
  assert.equal(rt.context.capture().current,null);
});

test('returning parents can open login without creating a new child and cannot submit during resume',async()=>{
  const {p,rt,routes}=page('onboarding',{loggedIn:false});
  p.onLoad();p.onShow();
  p.openLogin();
  assert.deepEqual(routes,['/pages/login/login']);
  assert.equal(rt.session.firstChildDraft(),undefined);
  p.setData({loading:true,yearIndex:2,monthIndex:0});
  await p.start();
  assert.equal(p.data.loginSheet,false);
});

test('login can retry a failed account lookup without another WeChat login',async()=>{
  const {p,rt,routes,platform}=page('login',{loggedIn:false});
  let logins=0,reads=0;
  platform.login=o=>{logins++;o.success({code:'mock'});};
  rt.api.request=async url=>{
    if(url==='/auth/wechat-login')return {token:'t',user:{id:'u'}};
    if(url==='/me' && !reads++)throw new Error('重试');
    return {families:[]};
  };
  p.onShow();await p.login();
  assert.equal(p.data.busy,false);
  assert.match(p.data.error,/重试/);
  await p.login();
  assert.equal(logins,1);
  assert.equal(routes.at(-1),'/pages/onboarding/onboarding');
});

test('privacy applications keep feedback text separate and a failed history read does not block consent',async()=>{
  const {p,rt}=page('privacy');
  p.onLoad({kind:'feedback'});
  rt.privacy.policy=async()=>({version:'v1',ready:true});
  rt.privacy.status=async()=>({accepted:false,guardian_accepted:false});
  rt.privacy.requests=async()=>{throw new Error('历史记录暂时不可用');};
  await p.onShow();
  assert.equal(p.data.ready,true);
  assert.equal(p.data.consentRequired,true);
  assert.match(p.data.historyError,/历史记录/);
  p.reasonInput({detail:{value:'相册上传缓慢'}});
  p.requestKind(event({kind:'account_deletion'}));assert.equal(p.data.reason,'');
  p.requestKind(event({kind:'feedback'}));assert.equal(p.data.reason,'相册上传缓慢');
});

test('after generating an invitation, changing permission requires revoking it first',async()=>{
  const {p,rt}=page('family-detail');
  p.familyId='f';p.setData({role:'admin',ready:true,family:{name:'测试家庭'}});
  rt.api.request=async()=>({token:'demo',invitation_id:'i',expires_at:'2030-01-01T16:00:00Z'});
  await p.createInvitation();
  p.inviteRole({detail:{value:'1'}});
  assert.equal(p.data.inviteRole,0);
  assert.match(p.onShareAppMessage().path,/token=demo/);
  p.setData({role:'viewer'});
  assert.doesNotMatch(p.onShareAppMessage().path,/token=/);
});

test('leaving a family clears only its files, permissions and scoped drafts',async()=>{
  const {p,rt,platform}=page('family-detail');
  const removed=[];
  platform.removeSavedFile=({filePath})=>removed.push(filePath);
  rt.session.write('_','family','f');rt.context.select({familyId:'f'});
  rt.session.capability('f','editor');
  rt.session.write('f','intake-local:1',[{id:'local'}]);
  rt.session.write('f','media-files',['test-path']);
  rt.session.write('other','children',[{id:'other-child'}]);
  p.familyId='f';p.setData({ready:true,role:'editor'});
  rt.api.request=async()=>({});
  p.leave();await p.confirmAction();
  assert.equal(rt.session.canEdit('f'),false);
  assert.equal(rt.session.read('f','intake-local:1'),undefined);
  assert.deepEqual(removed,['test-path']);
  assert.deepEqual(rt.session.read('other','children'),[{id:'other-child'}]);
});

test('a replaced invitation cannot be silently accepted via an earlier preview',async()=>{
  const {p,rt}=page('invitation');
  p.onLoad({token:'first'});let accepts=0;
  rt.api.request=async url=>{
    if(url.endsWith('/accept'))accepts++;
    return {family_name:'家庭一',role:'viewer'};
  };
  await p.reload();
  rt.session.pending('second');
  await p.accept();
  assert.equal(accepts,0);
  assert.equal(rt.session.pending(),'second');
});

test('switching preference tabs without edits shows the latest version and requests member preview just once',async()=>{
  const {p,rt}=page('preferences');
  p.familyId='f';p.childId='c';
  const settings={...p.data.form,mode:'designated_member',designated_member_id:'m'};
  let previews=0;
  rt.api.request=async url=>{
    if(url.endsWith('/members'))return [{id:'m',role:'editor',user_id:'u',status:'active'}];
    if(url.endsWith('/settings') || url.endsWith('/preference-settings'))return settings;
    if(url.endsWith('/members/m'))previews++;
    return {styles:['sporty'],version:2};
  };
  p._styleDrafts={};p.setData({profiles:{family:{styles:[],version:1},me:{styles:[],version:1}}});
  p.tab(event({tab:'me'}));
  await p.refreshVersions();
  p.tab(event({tab:'family'}));
  assert.deepEqual(p.data.selectedStyles,['sporty']);
  assert.equal(previews,1);
});

test('switching from age to birthday takes effect before submit and can be undone',()=>{
  const {p}=page('child-edit');
  p.ageYear({detail:{value:'3'}});
  p.birthday({detail:{value:'2023-05-01'}});
  assert.equal(p.data.hasBirthday,true);
  assert.equal(p.data.form.birthday,'2023-05-01');
  p.clearBirthday();
  assert.equal(p.data.hasBirthday,false);
  assert.equal(p.data.form.birthday,'');
  assert.equal(p.data.ageLabel,'3岁0个月');
});

test('an invitation already accepted elsewhere is retired without a false role conflict',async()=>{
  const {p,rt}=page('family-detail');
  p.familyId='f';p.setData({role:'admin',ready:true,invitation:{invitation_id:'i'}});
  rt.api.request=async()=>{throw Object.assign(new Error('已接受'),{code:'INVITATION_USED',status:409});};
  await p.revoke();
  assert.equal(p.data.invitation,null);
  assert.equal(p.data.conflict,false);
  assert.match(p.data.invitationNote,/加入/);
});

test('a stale preferred family cannot hide a child in another accessible family',async()=>{
  const {rt}=page('login');
  rt.session.write('_','family','removed');
  rt.api.request=async url=>url==='/me'?{families:[{id:'empty'},{id:'active'}]}:url.includes('/active/')?[{id:'c'}]:[];
  const {resolveEntry}=require('../services/entry');
  assert.equal(await resolveEntry(rt),'home');
  assert.deepEqual(rt.context.capture().current,{familyId:'active',childId:'c'});
});

test('privacy history and invitations interpret server UTC consistently',()=>{
  const {localTime}=require('../services/account-time');
  const timestamp='2026-10-29T16:40:03.002112';
  assert.match(localTime(timestamp),/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.equal(localTime(timestamp),localTime(timestamp+'Z'));
  assert.equal(localTime(timestamp),localTime('2026-10-30T00:40:03.002+08:00'));
});

test('a successful withdrawal while hidden purges the login and scoped data before the page resumes',async()=>{
  const {p,rt,platform,routes}=page('privacy');
  const removed=[];
  platform.removeSavedFile=({filePath})=>removed.push(filePath);
  rt.session.write('f','children',[{id:'child'}]);
  rt.session.write('f','media-files',['/saved/photo']);
  rt.session.firstChildDraft({nickname:'draft'});
  rt.session.pending('invite');
  let request;
  platform.request=options=>request=options;
  const withdrawing=p.revoke();
  await tick();
  assert.match(request.url,/\/privacy\/consents\/revoke$/);
  p.onHide();
  assert.equal(rt.session.token(),'synthetic');
  request.success({statusCode:200,data:{accepted:false}});
  await withdrawing;
  assert.equal(rt.session.token(),undefined);
  assert.equal(rt.session.pending(),undefined);
  assert.deepEqual(removed,['/saved/photo']);
  assert.ok(!platform.getStorageInfoSync().keys.some(k=>k.startsWith('v2:u:')));
  assert.deepEqual(routes,[]);
  await p.onShow();
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

test('a returning page completes its withdrawal despite a family change or concurrent consent restriction',async()=>{
  const {p,rt,platform,routes}=page('privacy');
  let request;
  platform.request=options=>request=options;
  const withdrawing=p.revoke();
  await tick();
  const original=request;
  p.onHide();
  rt.context.select({familyId:'other'});
  rt.session.restrictPrivacy();
  p.onShow();
  original.success({statusCode:200,data:{accepted:false}});
  await withdrawing;
  assert.equal(rt.session.token(),undefined);
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

for(const id of ['u','new-user']){
  test('a late withdrawal cannot clear a replacement login for '+id,async()=>{
    const {p,rt,routes}=page('privacy');
    let finish;
    rt.privacy.revoke=()=>new Promise(resolve=>finish=resolve);
    const withdrawing=p.revoke();
    await tick();
    p.onHide();
    rt.session.set({token:'replacement',user:{id}});
    rt.session.write('f','children',[{id:'new-child'}]);
    finish({accepted:false});await withdrawing;
    assert.equal(rt.session.token(),'replacement');
    assert.deepEqual(rt.session.read('f','children'),[{id:'new-child'}]);
    assert.deepEqual(routes,[]);
  });
}

test('a failed withdrawal in the background keeps account data and permits a retry',async()=>{
  const {p,rt,routes}=page('privacy');
  rt.privacy.policy=async()=>({ready:true});
  rt.privacy.requests=async()=>[];
  rt.session.firstChildDraft({nickname:'draft'});
  let fail;
  rt.privacy.revoke=()=>new Promise((_,reject)=>fail=reject);
  const withdrawing=p.revoke();
  await tick();p.onHide();
  fail(new Error('network'));await withdrawing;
  await p.onShow();
  assert.equal(p.data.busy,false);
  assert.equal(rt.session.token(),'synthetic');
  assert.equal(rt.session.firstChildDraft().nickname,'draft');
  rt.privacy.revoke=async()=>({accepted:false});
  await p.revoke();
  assert.equal(rt.session.token(),undefined);
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

test('resuming pending withdrawal blocks duplicate submissions until the response arrives',async()=>{
  const {p,rt,routes}=page('privacy');
  let finish,calls=0;
  rt.privacy.revoke=()=>{calls++;return new Promise(resolve=>finish=resolve);};
  const withdrawing=p.revoke();
  await tick();
  p.onHide();
  p.onShow();
  assert.equal(p.data.busy,true);
  await p.revoke();
  assert.equal(calls,1);
  finish({accepted:false});
  await withdrawing;
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

test('one platform file cleanup error cannot prevent withdrawal from clearing the login and other data',async()=>{
  const {p,rt,platform,routes}=page('privacy');
  const attempts=[];
  platform.removeSavedFile=({filePath})=>{
    attempts.push(filePath);
    if(filePath==='/saved/first')throw new Error('not available');
  };
  rt.session.write('f','media-files',['/saved/first','/saved/second']);
  rt.session.write('f','children',[{id:'child'}]);
  rt.privacy.revoke=async()=>({accepted:false});
  await p.revoke();
  assert.equal(rt.session.token(),undefined);
  assert.ok(!platform.getStorageInfoSync().keys.some(k=>k.startsWith('v2:u:')));
  assert.deepEqual(attempts,['/saved/first','/saved/second']);
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

test('native back during withdrawal relaunches onboarding after the privacy page is unloaded',async()=>{
  const {p,rt,platform,routes}=page('privacy');
  rt.session.write('f','children',[{id:'child'}]);
  let request;
  platform.request=options=>request=options;
  const withdrawing=p.revoke();
  await tick();
  p.onUnload();
  assert.equal(rt.session.token(),'synthetic');
  assert.deepEqual(routes,[]);
  request.success({statusCode:200,data:{accepted:false}});
  await withdrawing;
  assert.equal(rt.session.token(),undefined);
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

test('unloading after a hidden withdrawal success cannot leave the prior page visible',async()=>{
  const {p,rt,routes}=page('privacy');
  rt.privacy.revoke=async()=>({accepted:false});
  const withdrawing=p.revoke();
  p.onHide();
  await withdrawing;
  assert.deepEqual(routes,[]);
  p.onUnload();
  assert.deepEqual(routes,['/pages/onboarding/onboarding']);
});

test('an unloaded page cannot redirect a replacement login after a late withdrawal',async()=>{
  const {p,rt,routes}=page('privacy');
  let finish;
  rt.privacy.revoke=()=>new Promise(resolve=>finish=resolve);
  const withdrawing=p.revoke();
  await tick();
  p.onUnload();
  rt.session.set({token:'new-login',user:{id:'u'}});
  finish({accepted:false});
  await withdrawing;
  assert.equal(rt.session.token(),'new-login');
  assert.deepEqual(routes,[]);
});

function deletionPages() {
  const {rt,newPage}=page('privacy');
  rt.privacy.policy=async()=>({version:'current',ready:true});
  rt.privacy.requests=async()=>[];
  rt.api.request=async path=>path.endsWith('/members')?
    [{user_id:'u',role:'admin',status:'active'}]:{id:path.split('/').at(-1)};
  const open=async(child,{family='f',kind='child_deletion'}={})=>{
    rt.session.write('_','family',family);
    const p=newPage();
    p.onLoad({child,family,kind});
    await p.onShow();
    assert.equal(p.data.ready,true);
    return p;
  };
  return {rt,open};
}

test('unconfirmed child deletion retains its original payload across requests for other children and families',async()=>{
  const {rt,open}=deletionPages();
  const bodies=[];
  rt.privacy.request=async data=>{
    bodies.push(structuredClone(data));
    if(bodies.length===1)throw Object.assign(new Error('超时'),{code:'NETWORK'});
    return {id:'receipt',kind:data.kind,status:'pending',created_at:'now'};
  };
  const a=await open('a');
  a.reasonInput({detail:{value:'孩子 A 资料'}});
  await a.submitRequest();
  assert.equal(a.data.requestFrozen,true);
  a.onUnload();
  for(const [child,family] of [['b','f'],['a','other']]){
    const other=await open(child,{family});
    assert.equal(other.data.requestFrozen,false);
    assert.equal(other.data.reason,'');
    await other.submitRequest();
    other.onUnload();
  }
  const retry=await open('a');
  assert.equal(retry.data.requestFrozen,true);
  assert.equal(retry.data.reason,'孩子 A 资料');
  retry.reasonInput({detail:{value:'变更内容'}});
  await retry.submitRequest();
  assert.deepEqual(bodies[3],bodies[0]);
  assert.equal(new Set(bodies.map(item=>item.client_id)).size,3);
  assert.equal(retry.data.requestFrozen,false);
  assert.equal((await open('a')).data.requestFrozen,false);
});

test('switching to child deletion restores pending content only for an authorized admin',async()=>{
  const {rt,open}=deletionPages();
  const a=await open('a');
  rt.privacy.request=async()=>{throw Object.assign(new Error('超时'),{status:503});};
  a.reasonInput({detail:{value:'原说明'}});
  await a.submitRequest();
  a.onUnload();
  const retry=await open('a',{kind:'feedback'});
  assert.equal(retry.data.reason,'');
  retry.requestKind(event({kind:'child_deletion'}));
  assert.equal(retry.data.requestFrozen,true);
  assert.equal(retry.data.reason,'原说明');
  retry.onHide();
  rt.api.request=async()=>[{user_id:'u',role:'viewer',status:'active'}];
  await retry.onShow();
  assert.equal(retry.data.reason,'');
  assert.equal(retry.data.requestFrozen,false);
});

test('a policy version conflict refetches the policy and requires both confirmations again',async()=>{
  const {p,rt,routes}=page('privacy');
  let version='v1',accepted=false;
  const submitted=[];
  rt.session.pending('invite');
  rt.privacy.policy=async()=>({version,ready:true});
  rt.privacy.status=async()=>({accepted,guardian_accepted:accepted});
  rt.privacy.requests=async()=>[];
  rt.privacy.accept=async value=>{
    submitted.push(value);
    if(value!==version)throw Object.assign(new Error('隐私政策已更新，请重新阅读并同意'),{code:'PRIVACY_VERSION_CHANGED',status:409});
    accepted=true;
  };
  p.onLoad({mode:'consent'});
  await p.onShow();
  p.setData({accepted:true,guardian:true});
  version='v2';
  await p.accept();
  assert.equal(p.data.policy.version,'v2');
  assert.equal(p.data.accepted,false);
  assert.equal(p.data.guardian,false);
  assert.match(p.data.error,/政策已更新/);
  assert.deepEqual(routes,[]);
  p.agreement({detail:{value:['accepted']}});
  await p.accept();
  assert.deepEqual(submitted,['v1']);
  p.guardianCheck({detail:{value:['guardian']}});
  await p.accept();
  assert.deepEqual(submitted,['v1','v2']);
  assert.deepEqual(routes,['/pages/invitation/invitation']);
});

test('failed reload after a policy change exposes the existing reload control',async()=>{
  const {p,rt}=page('privacy');
  p.onLoad({mode:'consent'});
  p.setData({ready:true,policy:{version:'old',ready:true},accepted:true,guardian:true});
  rt.privacy.accept=async()=>{throw Object.assign(new Error('政策已更新'),{code:'PRIVACY_VERSION_CHANGED',status:409});};
  rt.privacy.policy=async()=>{throw new Error('暂时离线');};
  await p.accept();
  assert.equal(p.data.ready,false);
  assert.equal(p.data.busy,false);
  assert.equal(p.data.errorArea,'');
  assert.match(p.data.error,/离线/);
  assert.equal(p.data.accepted,false);
  assert.equal(p.data.guardian,false);
});

test('a deletion started before per-child keys were introduced can only resume for its original target',async()=>{
  const {rt,open}=deletionPages();
  const payload={kind:'child_deletion',reason:'旧申请',family_id:'f',child_id:'a'};
  const original=rt.session.mutationKey('_','privacy-request:child_deletion',payload);
  assert.equal((await open('b')).data.requestFrozen,false);
  const a=await open('a');
  assert.equal(a.data.requestFrozen,true);
  let sent;
  rt.privacy.request=async data=>{sent=data;throw Object.assign(new Error('已拒绝'),{status:422});};
  await a.submitRequest();
  assert.deepEqual(sent,{...payload,client_id:original});
  assert.equal(a.data.requestFrozen,false);
  assert.equal((await open('a')).data.requestFrozen,false);
});

function leavingFamily(){
  const setup=page('family-detail');
  const {rt,p,platform}=setup;
  const {selectFamily}=require('../services/page');
  selectFamily('f');
  rt.session.capability('f','editor');
  rt.session.write('f','media-files',['/saved/photo']);
  rt.session.write('f','children',[{id:'c'}]);
  const removed=[];
  platform.removeSavedFile=({filePath})=>removed.push(filePath);
  let post;
  platform.request=options=>{post=options;};
  p.onLoad({id:'f'});
  p.setData({ready:true,role:'editor'});
  p.leave();
  const pending=p.confirmAction();
  assert.equal(post.method,'POST');
  assert.match(post.url,/\/families\/f\/leave$/);
  return {...setup,post,pending,removed};
}

test('native back followed by a child refresh cannot discard a successful leave',async()=>{
  const {p,rt,post,pending,removed,routes}=leavingFamily();
  p.onUnload();
  // The previous children page selected its child before the POST committed.
  require('../services/page').selectChild('c');
  post.success({statusCode:204});
  await pending;
  assert.equal(rt.session.read('f','children'),undefined);
  assert.equal(rt.session.read('_','family'),undefined);
  assert.equal(rt.session.canEdit('f'),false);
  assert.deepEqual(removed,['/saved/photo']);
  assert.equal(rt.context.capture().current,null);
  assert.deepEqual(routes,['/pages/families/families']);
});

test('a delayed leave cleans up only the departed family and preserves the new selection',async()=>{
  const {p,rt,post,pending,removed,routes}=leavingFamily();
  p.onUnload();
  require('../services/page').selectFamily('other');
  rt.session.write('other','children',[{id:'current'}]);
  post.success({statusCode:204});
  await pending;
  assert.deepEqual(removed,['/saved/photo']);
  assert.equal(rt.session.read('_','family'),'other');
  assert.deepEqual(rt.session.read('other','children'),[{id:'current'}]);
  assert.equal(rt.context.capture().current.familyId,'other');
  assert.deepEqual(routes,[]);
});

test('a delayed leave cannot purge a new login even for the same user and family',async()=>{
  const {p,rt,post,pending,removed,routes}=leavingFamily();
  p.onUnload();
  rt.session.set({token:'replacement',user:{id:'u'}});
  require('../services/page').selectFamily('f');
  rt.session.write('f','children',[{id:'new'}]);
  post.success({statusCode:204});
  await pending;
  assert.deepEqual(rt.session.read('f','children'),[{id:'new'}]);
  assert.deepEqual(removed,[]);
  assert.deepEqual(routes,[]);
});

test('a hidden family page cannot reselect a departed family on resume',async()=>{
  const {p,rt,post,pending,routes}=leavingFamily();
  p.onHide();
  post.success({statusCode:204});
  await pending;
  assert.equal(rt.session.read('_','family'),undefined);
  p.onShow();
  assert.equal(rt.session.read('_','family'),undefined);
  assert.deepEqual(routes,['/pages/families/families']);
});

test('saving a birthday replaces the age picker defaults for the next save',async()=>{
  const {p,rt}=page('child-edit');
  rt.session.write('_','family','f');
  const year=new Date().getFullYear(),birthday=(year-4)+'-01-01';
  const child={nickname:'小雨',birthday:(year-1)+'-01-01',version:1};
  const updates=[];
  rt.api.request=async(path,options={})=>{
    if(path.endsWith('/members'))return [{user_id:'u',role:'editor',status:'active'}];
    if(options.method==='PUT'){
      updates.push(options.data);
      return {...child,...options.data,version:2};
    }
    return child;
  };
  p.onLoad({id:'c'});
  await p.reload();
  p.birthday({detail:{value:birthday}});
  await p.save();
  p.clearBirthday();
  await p.save();
  assert.equal(updates[0].birthday,birthday);
  assert.equal(updates[1].age_months,4*12+new Date().getMonth());
  assert.equal(updates[1].expected_version,2);
  assert.equal(updates[1].birthday,undefined);
});

function revokingInvitation(){
  const {p,rt,platform}=page('family-detail');
  require('../services/page').selectFamily('f');
  p.onLoad({id:'f'});
  p.setData({ready:true,role:'admin',family:{name:'家'},invitation:{invitation_id:'one',token:'old'}});
  let deletion;
  platform.request=o=>{
    if(o.method==='DELETE')deletion=o;
    else o.success({statusCode:200,data:o.url.endsWith('/members')?
      [{user_id:'u',role:'admin',status:'active'}]:{id:'f',name:'家'}});
  };
  const pending=p.revoke();
  p.onHide();
  return {p,rt,deletion,pending};
}

for(const used of [false,true]){
  test('an invitation retired in the background stays unavailable after onShow, used='+used,async()=>{
    const {p,deletion,pending}=revokingInvitation();
    deletion.success(used?{statusCode:409,data:{error:{code:'INVITATION_USED'}}}:{statusCode:204});
    await pending;
    await p.onShow();
    assert.equal(p.data.ready,true);
    assert.equal(p.data.invitation,null);
    assert.match(p.data.invitationNote,used?/加入/:/撤销/);
    assert.doesNotMatch(p.onShareAppMessage().path,/token=/);
    p.inviteRole({detail:{value:'1'}});
    assert.equal(p.data.inviteRole,1);
  });
}

test('resuming before invitation revocation finishes does not enable sharing the retired token',async()=>{
  const {p,deletion,pending}=revokingInvitation();
  await p.onShow();
  assert.doesNotMatch(p.onShareAppMessage().path,/token=/);
  deletion.success({statusCode:204});
  await pending;
  assert.equal(p.data.busy,false);
  assert.equal(p.data.invitation,null);
});

test('a late invitation response never clears a replacement invitation',async()=>{
  const {p,deletion,pending}=revokingInvitation();
  await p.onShow();
  p.setData({invitation:{invitation_id:'two',token:'new'}});
  deletion.success({statusCode:204});
  await pending;
  assert.equal(p.data.invitation.invitation_id,'two');
  assert.equal(p.data.invitationNote,'');
});

for(const lostFamily of [false,true]){
  test('a missing child only blocks the privacy page if family access was lost, lostFamily='+lostFamily,async()=>{
    const {p,rt,platform}=page('privacy');
    require('../services/page').selectFamily('f');
    p.onLoad({family:'f',child:'c',kind:'child_deletion'});
    p.setData({reason:'仅限儿童申请的说明',requestFrozen:true});
    rt.privacy.policy=async()=>({version:'v2',ready:true});
    rt.privacy.requests=async()=>[{id:'1',kind:'child_deletion',status:'processing'}];
    platform.request=o=>{
      if(o.url.endsWith('/members'))return o.success({statusCode:200,data:[{user_id:'u',role:'admin',status:'active'}]});
      if(o.url.endsWith('/families/f') && !lostFamily)return o.success({statusCode:200,data:{id:'f'}});
      o.success({statusCode:404,data:{error:{code:'NOT_FOUND'}}});
    };
    await p.onShow();
    if(lostFamily){
      assert.equal(p.data.accessRevoked,true);
      assert.equal(p.data.ready,false);
      assert.equal(rt.session.read('_','family'),undefined);
      return;
    }
    assert.equal(p.data.ready,true);
    assert.equal(p.data.policy.version,'v2');
    assert.equal(p.data.requests[0].statusLabel,'处理中');
    assert.equal(p.data.child,null);
    assert.equal(p.data.requestKind,'feedback');
    assert.equal(p.data.reason,'');
    assert.equal(p.data.requestFrozen,false);
    p.togglePolicy();
    assert.equal(p.data.policyOpen,true);
    assert.equal(p.data.status.accepted,true);
  });
}

test('child deletion history distinguishes children, namesakes and redacted entries in the same minute',async()=>{
  const {p,rt}=page('privacy');
  p.onLoad({});
  rt.privacy.policy=async()=>({version:'v2',ready:true});
  rt.privacy.requests=async()=>['小一','小二','小一',undefined,undefined].map((child_nickname,i)=>({
    id:String(i+1),kind:'child_deletion',status:'pending',created_at:'2026-12-01T01:23:45',child_nickname
  }));
  await p.onShow();
  const titles=p.data.requests.map(item=>item.kindLabel);
  assert.equal(new Set(titles).size,5);
  assert.match(titles[0],/小一/);
  assert.match(titles[1],/小二/);
  assert.match(titles[3],/4/);
  assert.doesNotMatch(titles[3],/小一|小二|undefined/);
});

test('a pending leave stays locked after resume and a network failure permits retry',async()=>{
  const {p,rt,post,pending,removed,routes}=leavingFamily();
  p.onHide();
  rt.api.request=async path=>path.endsWith('/members')?
    [{user_id:'u',role:'editor',status:'active'}]:{id:'f',name:'家'};
  await p.onShow();
  p.leave();
  assert.equal(p.data.pendingAction,null);
  post.fail();
  await pending;
  assert.equal(p.data.busy,false);
  assert.equal(rt.session.read('_','family'),'f');
  assert.deepEqual(removed,[]);
  assert.deepEqual(routes,[]);
  p.leave();
  assert.equal(p.data.pendingAction.type,'leave');
});

test('an invitation from a previous login is not shared after signing in again',async()=>{
  const {p,rt,deletion,pending}=revokingInvitation();
  await p.onShow();
  p.onHide();
  rt.session.set({token:'new',user:{id:'u'}});
  deletion.success({statusCode:204});
  await pending;
  await p.onShow();
  assert.doesNotMatch(p.onShareAppMessage().path,/token=/);
});
