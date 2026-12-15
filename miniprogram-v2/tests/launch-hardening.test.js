const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {storage}=require('./helpers');
const {createSession}=require('../services/session');
const {createContextStore}=require('../stores/context');
const {createApi}=require('../services/api');
const config=require('../config');
function sessionHarness(){const platform=storage(),context=createContextStore(),session=createSession(platform,context);session.set({token:'t',user:{id:'u',nickname:'原名'}});return {platform,context,session};}
function page(name,suppliedPlatform){const root=path.resolve(__dirname,'..');for(const key of Object.keys(require.cache))if(key.startsWith(root+'/services/')||key.startsWith(root+'/pages/')||key.startsWith(root+'/stores/'))delete require.cache[key];
 const platform=suppliedPlatform || storage(),requests=[],routes=[];Object.assign(platform,{request:o=>requests.push(o),navigateTo:o=>routes.push(o.url),redirectTo:o=>routes.push(o.url),reLaunch:o=>routes.push(o.url),navigateBack:()=>routes.push('back'),login:o=>o.success({code:'code'}),showModal:o=>o.success({confirm:true}),showToast(){}});global.wx=platform;let def;global.Page=d=>def=d;
 const filename=path.join(root,'pages',name,name+'.js');assert.ok(fs.existsSync(filename),'privacy page is registered and available');require(filename);delete global.Page;
 const p={...def,data:structuredClone(def.data),setData(patch){for(const [key,value]of Object.entries(patch)){const parts=key.split('.');let target=this.data;for(const part of parts.slice(0,-1))target=target[part];target[parts.at(-1)]=value;}}};p._visible=true;return {p,platform,requests,routes,rt:require('../services/runtime').getRuntime()};}
const policy={version:'v1',operator:'测试主体',contact_email:'test@example.invalid',ready:true,sections:[{title:'儿童资料',body:'经监护人同意用于家庭穿搭。'}]};
const tick=()=>new Promise(r=>setImmediate(r));
test('trial and release never fall back to a develop localhost endpoint',async()=>{
 assert.equal(typeof config.resolveApiBase,'function');
 assert.equal(config.resolveApiBase({getAccountInfoSync:()=>({miniProgram:{envVersion:'develop'}})}),'https://api.zhidakids.cn/v2');
 const original={trial:config.environments.trial.apiBase,release:config.environments.release.apiBase};try{
  for(const env of ['trial','release']){
   config.environments[env].apiBase='';
   assert.throws(()=>config.resolveApiBase({getAccountInfoSync:()=>({miniProgram:{envVersion:env}})}),/HTTPS|配置/);
  }
  for(const bad of ['http://api.example.com/v2','https://127.0.0.1/v2','https://user:secret@api.example.com/v2','https://api.example.com','https://api.example.com/v2?x=1','https://192.168.1.1/v2','https://8.8.8.8/v2','https://[2001:db8::1]/v2','https://api.example.com./v2','https://bad..example.com/v2','https://-bad.example.com/v2','https://bad-.example.com/v2','https://api.example.com:8001/v2','https://api.example.com/v2#policy']){config.environments.release.apiBase=bad;assert.throws(()=>config.resolveApiBase({getAccountInfoSync:()=>({miniProgram:{envVersion:'release'}})}));}
  config.environments.release.apiBase='https://api.example.com/v2';assert.equal(config.resolveApiBase({getAccountInfoSync:()=>({miniProgram:{envVersion:'release'}})}),'https://api.example.com/v2');
  const {platform,context,session}=sessionHarness();let calls=0;platform.getAccountInfoSync=()=>({miniProgram:{envVersion:'trial'}});platform.request=()=>calls++;
  await assert.rejects(createApi(platform,session,context).request('/me'),e=>e.code==='API_NOT_CONFIGURED');assert.equal(calls,0);
 }finally{for(const env of ['trial','release'])config.environments[env].apiBase=original[env];}
});
test('display name update preserves credentials, generation and active family',()=>{
 const {session,context}=sessionHarness();context.select({familyId:'f',childId:'c'});session.pending('invite');const generation=session.generation();
 assert.equal(typeof session.updateUser,'function');session.updateUser({id:'u',nickname:'家长'});
 assert.equal(session.user().nickname,'家长');assert.equal(session.token(),'t');assert.equal(session.generation(),generation);assert.equal(context.capture().current.familyId,'f');assert.equal(session.pending(),'invite');
 assert.throws(()=>session.updateUser({id:'another',nickname:'他人'}));assert.equal(session.user().nickname,'家长');
});
test('policy upgrade redirects before family reads and retains the pending invitation',async()=>{
 const {platform,context,session}=sessionHarness();session.pending('invite');session.write('f','children',[{id:'c'}]);context.select({familyId:'f',childId:'c'});const routes=[];platform.reLaunch=o=>routes.push(o.url);platform.request=o=>o.success({statusCode:403,data:{error:{code:'PRIVACY_CONSENT_REQUIRED',message:'需重新同意'}}});
 await assert.rejects(createApi(platform,session,context).request('/families/f/children'),e=>e.code==='PRIVACY_CONSENT_REQUIRED');assert.equal(session.token(),'t');assert.equal(session.pending(),'invite');assert.deepEqual(session.read('f','children'),[{id:'c'}]);assert.equal(routes.at(-1),'/pages/privacy/privacy?mode=consent');
});
test('first child cannot be saved before fresh privacy and guardian acceptance',async()=>{
 const {p,rt,requests,routes,platform}=page('onboarding');rt.session.set({token:'t',user:{id:'u'}});p.onLoad();p.yearChange({detail:{value:'2'}});p.nicknameInput({detail:{value:'小豆'}});
 rt.privacy={status:async()=>({version:'v2',accepted:false,guardian_accepted:false,consent_required:true})};let writes=0;rt.api.request=async()=>{writes++;return {family:{id:'f'},child:{id:'c'}};};await p.saveFirst();
 assert.equal(writes,0);assert.match(routes.at(-1),/pages\/privacy\/privacy/);assert.equal(rt.session.firstChildDraft().nickname,'小豆');assert.equal(p.data.nickname,'小豆');
});
test('existing user and invitation both pass fresh consent before their original entry',async()=>{
 const {resolveEntry}=require('../services/entry');const {session,context}=sessionHarness();session.pending('invite');let calls=0;
 const rt={session,context,api:{request:async()=>{calls++;return {families:[]};}},privacy:{status:async()=>({accepted:false,guardian_accepted:false,consent_required:true})}};
 assert.equal(await resolveEntry(rt),'privacy');assert.equal(calls,0);assert.equal(session.pending(),'invite');rt.privacy.status=async()=>({accepted:true,guardian_accepted:true,consent_required:false});assert.equal(await resolveEntry(rt),'invitation');
});
test('privacy consent requires two explicit checks; refusal retains first-child draft',async()=>{
 const {p,rt,routes}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});rt.session.firstChildDraft({nickname:'小豆',yearIndex:2,monthIndex:0});p.onLoad({mode:'consent'});p.setData({policy,ready:true,loggedIn:true});let saved=0;rt.privacy.accept=async()=>{saved++;};
 await p.accept();assert.equal(saved,0);assert.match(p.data.error,/同意/);p.agreement({detail:{value:['accepted']}});await p.accept();assert.equal(saved,0);assert.match(p.data.error,/监护人/);p.refuse();assert.equal(rt.session.firstChildDraft().nickname,'小豆');assert.equal(saved,0);assert.match(routes.at(-1),/onboarding/);
});
test('privacy acceptance resumes an invitation and rejects a late response from an old account',async()=>{
 const {p,rt,routes}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});rt.session.pending('invite');p.onLoad({mode:'consent'});p.setData({policy,ready:true,loggedIn:true,accepted:true,guardian:true});let finish;rt.privacy.accept=()=>new Promise(r=>finish=r);rt.privacy.status=async()=>({accepted:true,guardian_accepted:true});
 const pending=p.accept();await tick();rt.session.set({token:'new',user:{id:'v'}});finish({accepted:true});await pending;assert.equal(routes.length,0);assert.equal(rt.session.user().id,'v');
 rt.session.pending('invite');p.setData({busy:false});rt.privacy.accept=async()=>({accepted:true});await p.accept();assert.match(routes.at(-1),/invitation/);
});
test('privacy cannot accept an incomplete operator policy',async()=>{const {p,rt}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});p.onLoad({mode:'consent'});p.setData({policy:{...policy,ready:false},ready:true,loggedIn:true,accepted:true,guardian:true});let calls=0;rt.privacy.accept=async()=>calls++;await p.accept();assert.equal(calls,0);assert.match(p.data.error,/配置|准备/);});
test('privacy page submits an application with pending status, never claims deletion, and hides child requests from viewers',async()=>{
 const {p,rt}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});p.onLoad({family:'f',child:'c'});p.setData({ready:true,loggedIn:true,policy,role:'viewer',child:{id:'c',nickname:'小豆'},requestKind:'child_deletion'});let calls=0;
 rt.privacy.request=async data=>{calls++;return {id:'r',kind:data.kind,status:'pending',created_at:'now',message:'申请已登记，尚未删除'};};rt.privacy.requests=async()=>[];await p.submitRequest();assert.equal(calls,0);assert.match(p.data.error,/管理员/);
 p.setData({requestKind:'account_deletion'});await p.submitRequest();assert.equal(calls,1);assert.match(p.data.requestMessage,/申请|登记/);assert.doesNotMatch(p.data.requestMessage,/账号已删除|注销成功/);
});
test('nickname form trims, validates and ignores late account-switch results',async()=>{
 const {p,rt}=page('my');rt.session.set({token:'t',user:{id:'u',nickname:'原名'}});p.setData({ready:true,user:rt.session.user(),nickname:'  新名字  ',nameEditing:true});assert.equal(typeof p.saveName,'function');let payload;rt.api.request=async(url,options)=>{payload=options.data;return {id:'u',nickname:options.data.nickname};};await p.saveName();assert.deepEqual(payload,{nickname:'新名字'});assert.equal(rt.session.user().nickname,'新名字');assert.equal(rt.session.token(),'t');
 p.setData({nickname:' '.repeat(3)});await p.saveName();assert.match(p.data.error,/1|昵称|显示名/);p.setData({nickname:'x'.repeat(81)});await p.saveName();assert.match(p.data.error,/80/);
 p.setData({nickname:'旧账号修改'});let finish;rt.api.request=()=>new Promise(r=>finish=r);const work=p.saveName();await tick();rt.session.set({token:'new',user:{id:'v',nickname:'他人'}});finish({id:'u',nickname:'旧账号修改'});await work;assert.equal(rt.session.user().nickname,'他人');
});
test('privacy and support remain reachable with native guide capability detection',()=>{
 const app=JSON.parse(fs.readFileSync(path.resolve(__dirname,'../app.json')));assert.ok(app.pages.includes('pages/privacy/privacy'));
 const my=fs.readFileSync(path.resolve(__dirname,'../pages/my/my.wxml'),'utf8');assert.match(my,/隐私与资料管理/);assert.match(my,/帮助与反馈/);
 const privacy=fs.readFileSync(path.resolve(__dirname,'../pages/privacy/privacy.wxml'),'utf8');assert.match(privacy,/监护人/);assert.match(privacy,/申请/);assert.match(privacy,/contact_email/);assert.match(privacy,/openPlatformPrivacy/);
});
test('guardian-required response opens privacy without converting edit role to viewer',async()=>{
 const {platform,context,session}=sessionHarness();session.capability('f','admin');context.select({familyId:'f'});session.pending('invite');let route;
 platform.reLaunch=o=>route=o.url;platform.request=o=>o.success({statusCode:403,data:{error:{code:'GUARDIAN_CONSENT_REQUIRED',message:'请确认监护人'}}});
 await assert.rejects(createApi(platform,session,context).request('/families/f/children',{method:'POST',data:{},editScope:true}),e=>e.code==='GUARDIAN_CONSENT_REQUIRED');assert.match(route,/privacy/);assert.equal(session.pending(),'invite');assert.equal(session.token(),'t');
});
test('revoking consent clears local private data only after server success',async()=>{
 const {p,rt,routes}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});rt.session.write('f','children',[{id:'c'}]);rt.privacy.revoke=async()=>({accepted:false});await p.revoke();assert.equal(rt.session.token(),undefined);assert.equal(rt.session.read('f','children'),undefined);assert.match(routes.at(-1),/onboarding/);
});
test('unknown application retry freezes its identity and text instead of creating a second application',async()=>{
 const {p,rt}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});p.onLoad({kind:'feedback'});p.setData({ready:true,loggedIn:true,reason:'无法读取照片'});const bodies=[];rt.privacy.request=async data=>{bodies.push(structuredClone(data));if(bodies.length===1)throw Object.assign(new Error('网络连接失败'),{code:'NETWORK'});return {id:'r',kind:'feedback',status:'pending',created_at:'now',message:'反馈已登记'};};await p.submitRequest();assert.equal(p.data.requestFrozen,true);p.reasonInput({detail:{value:'其他内容'}});await p.submitRequest();assert.deepEqual(bodies[0],bodies[1]);assert.equal(p.data.requestFrozen,false);
});
test('account change drops an old privacy application draft and late result cannot replace new records',async()=>{
 const {p,rt}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});p.onLoad({});rt.privacy.policy=async()=>policy;rt.privacy.status=async()=>({accepted:true,guardian_accepted:true});rt.privacy.requests=async()=>[];
 p.onShow();await tick();p.setData({reason:'旧账号说明',ready:true});let finish;rt.privacy.request=()=>new Promise(r=>finish=r);const work=p.submitRequest();await tick();
 rt.session.set({token:'new',user:{id:'v'}});p.onShow();await tick();finish({id:'old',kind:'account_deletion',status:'pending',created_at:'now',message:'old'});await work;
 assert.equal(p.data.reason,'');assert.equal(p.data.requestFrozen,false);assert.equal(p._requestAttempt,null);assert.deepEqual(p.data.requests,[]);
});
test('approved and completed application records include the operator resolution',()=>{
 const {p}=page('privacy');assert.equal(p.requestViews([{id:'r',kind:'child_deletion',status:'approved',resolution:'管理员身份待核实'}])[0].statusLabel,'已审核，待执行');
 const markup=fs.readFileSync(path.resolve(__dirname,'../pages/privacy/privacy.wxml'),'utf8');assert.match(markup,/item\.resolution/);
});
test('returning to my after account switch clears the previous nickname editor',async()=>{
 const {p,rt}=page('my');rt.session.set({token:'t',user:{id:'u'}});rt.privacy.status=async()=>({accepted:true,guardian_accepted:true});rt.api.request=async()=>({user:rt.session.user(),families:[]});p.onShow();await tick();p.setData({nameEditing:true,nickname:'旧账号草稿'});
 rt.session.set({token:'new',user:{id:'v',nickname:'新账号'}});p.onShow();await tick();assert.equal(p.data.nameEditing,false);assert.equal(p.data.nickname,'');assert.equal(p.data.user.nickname,'新账号');
});
test('native platform policy guide is capability checked and never toggles custom guardian consent',()=>{
 const {p,platform}=page('privacy');p.openPlatformPrivacy();assert.match(p.data.error,/微信版本/);let opens=0;platform.openPrivacyContract=()=>opens++;p.openPlatformPrivacy();assert.equal(opens,1);assert.equal(p.data.guardian,false);assert.equal(p.data.accepted,false);
});
test('policy upgrade retains the same account draft and unknown-operation identity for recovery',async()=>{
 const {platform,session,context}=sessionHarness();session.write('_','family','f');session.write('f','intake-local:b',[{local_path:'/saved/photo'}]);const key=session.mutationKey('f','select',{draft_id:'d'});session.capability('f','admin');context.select({familyId:'f',childId:'c'});platform.reLaunch=()=>{};platform.request=o=>o.success({statusCode:403,data:{error:{code:'PRIVACY_CONSENT_REQUIRED'}}});
 await assert.rejects(createApi(platform,session,context).request('/families/f/children'));assert.equal(session.read('_','family'),'f');assert.deepEqual(session.read('f','intake-local:b'),[{local_path:'/saved/photo'}]);assert.equal(session.mutationKey('f','select',{draft_id:'d'}),key);assert.equal(context.capture().current,null);assert.equal(session.canEdit('f'),false);
});
test('my privacy entry carries the selected child so administrator deletion requests remain available',()=>{
 const {p,rt,routes}=page('my');rt.session.set({token:'t',user:{id:'u'}});rt.session.write('_','family','f');p.setData({ready:true,child:{id:'c'}});p.privacy();assert.match(routes.at(-1),/family=f/);assert.match(routes.at(-1),/child=c/);
});
test('my checks renewed consent before interpreting a temporarily empty family list as membership loss',async()=>{
 const {p,rt,routes}=page('my');rt.session.set({token:'t',user:{id:'u'}});rt.session.write('_','family','f');rt.session.write('f','intake-local:b',[{local_path:'/saved/photo'}]);const key=rt.session.mutationKey('f','select',{draft_id:'d'});rt.session.capability('f','admin');rt.context.select({familyId:'f',childId:'c'});
 rt.privacy.status=async()=>({accepted:false,guardian_accepted:false,consent_required:true});let reads=0;rt.api.request=async()=>{reads++;return {user:rt.session.user(),families:[]};};await p.onShow();
 assert.match(routes.at(-1),/privacy/);assert.equal(reads,0);assert.equal(rt.session.read('_','family'),'f');assert.deepEqual(rt.session.read('f','intake-local:b'),[{local_path:'/saved/photo'}]);assert.equal(rt.session.mutationKey('f','select',{draft_id:'d'}),key);assert.equal(rt.session.canEdit('f'),false);assert.equal(rt.context.capture().current,null);
});
test('missing or unreadable account environment never sends localhost requests or downloads',async()=>{
 for(const platform of [undefined,{}, {getAccountInfoSync:()=>null}, {getAccountInfoSync:()=>({})}, {getAccountInfoSync:()=>({miniProgram:{}})}, {getAccountInfoSync:()=>({miniProgram:{envVersion:'unknown'}})}, {getAccountInfoSync:()=>{throw new Error('unsupported');}}])assert.throws(()=>config.resolveApiBase(platform),/环境|配置/);
 const {platform,context,session}=sessionHarness();delete platform.getAccountInfoSync;let requests=0,downloads=0;platform.request=()=>requests++;platform.downloadFile=()=>downloads++;context.select({familyId:'f'});session.capability('f','editor');
 await assert.rejects(createApi(platform,session,context).request('/me'),e=>e.code==='API_NOT_CONFIGURED');
 await assert.rejects(require('../services/media').createMedia(platform,{},session,context).image('f','a'));
 assert.equal(requests,0);assert.equal(downloads,0);
});
test('anonymous first-child draft is adopted on login and purged on account switch or logout',()=>{
 const platform=storage(),session=createSession(platform,createContextStore()),draft={nickname:'小豆',yearIndex:2,monthIndex:1,selectedStyles:['casual']};
 session.firstChildDraft(draft);assert.deepEqual(session.firstChildDraft(),draft);session.set({token:'t',user:{id:'u'}});assert.deepEqual(session.firstChildDraft(),draft);assert.equal(platform.getStorageSync('v2:first-child-draft'),undefined);
 assert.deepEqual(platform.getStorageSync('v2:u:_:first-child-draft'),draft);session.set({token:'new',user:{id:'v'}});assert.equal(session.firstChildDraft(),undefined);assert.equal(platform.getStorageSync('v2:u:_:first-child-draft'),undefined);
 session.firstChildDraft({...draft,nickname:'另一孩子'});session.logout();assert.equal(session.firstChildDraft(),undefined);assert.equal(platform.getStorageSync('v2:v:_:first-child-draft'),undefined);assert.equal(platform.getStorageSync('v2:first-child-draft'),undefined);
});
test('legacy unowned first-child draft is discarded rather than attributed to another account',()=>{
 const platform=storage();platform.setStorageSync('v2:first-child-draft',{nickname:'旧账号孩子',yearIndex:3,monthIndex:4});platform.setStorageSync('v2:auth',{token:'t',user:{id:'v'}});
 const session=createSession(platform,createContextStore());assert.equal(session.firstChildDraft(),undefined);assert.equal(platform.getStorageSync('v2:first-child-draft'),undefined);
});
test('a mounted onboarding page clears old-account form when another account becomes active',async()=>{
 const {p,rt}=page('onboarding');rt.session.set({token:'t',user:{id:'u'}});rt.session.firstChildDraft({nickname:'旧账号孩子',yearIndex:3,monthIndex:4,selectedStyles:['casual']});p.onLoad();assert.equal(p.data.nickname,'旧账号孩子');
 rt.session.logout();rt.session.set({token:'new',user:{id:'v'}});rt.privacy.status=async()=>({accepted:true,guardian_accepted:true});rt.api.request=async()=>({families:[]});await p.onShow();
 assert.equal(p.data.nickname,'宝贝');assert.equal(p.data.yearIndex,-1);assert.deepEqual(p.data.selectedStyles,[]);assert.equal(rt.session.firstChildDraft(),undefined);
});
test('refusing consent preserves the authenticated owner draft without exposing it as anonymous data',async()=>{
 const {p,rt,platform,routes}=page('privacy'),draft={nickname:'小豆',yearIndex:2,monthIndex:0,selectedStyles:[]};rt.session.set({token:'t',user:{id:'u'}});rt.session.firstChildDraft(draft);rt.session.pending('invite');p.onLoad({mode:'consent'});p.refuse();
 assert.equal(rt.session.token(),'t');assert.deepEqual(rt.session.firstChildDraft(),draft);assert.equal(platform.getStorageSync('v2:first-child-draft'),undefined);assert.equal(rt.session.pending(),'invite');assert.match(routes.at(-1),/privacy=declined/);
 const restored=page('onboarding',platform);restored.p.onLoad({privacy:'declined'});await restored.p.onShow();assert.equal(restored.p.data.nickname,'小豆');assert.equal(restored.routes.length,0);
});
test('same-account renewed consent preserves the bound first-child form and unknown submission key',()=>{
 const {session}=sessionHarness(),draft={nickname:'小豆',yearIndex:2,monthIndex:0,selectedStyles:[]};session.firstChildDraft(draft);const key=session.mutationKey('_','first-child',{nickname:'小豆'});session.restrictPrivacy();session.set({token:'renewed',user:{id:'u'}});
 assert.deepEqual(session.firstChildDraft(),draft);assert.equal(session.mutationKey('_','first-child',{nickname:'小豆'}),key);
});
test('revoking consent removes the owner first-child draft before another user can read it',async()=>{
 const {p,rt,platform}=page('privacy');rt.session.set({token:'t',user:{id:'u'}});rt.session.firstChildDraft({nickname:'小豆',yearIndex:2,monthIndex:0,selectedStyles:[]});rt.privacy.revoke=async()=>({accepted:false});await p.revoke();
 assert.equal(platform.getStorageSync('v2:u:_:first-child-draft'),undefined);rt.session.set({token:'new',user:{id:'v'}});assert.equal(rt.session.firstChildDraft(),undefined);
});
test('a stale first-child page cannot save its previous account form under a new identity',async()=>{
 const {p,rt}=page('onboarding');rt.session.set({token:'t',user:{id:'u'}});p.onLoad();p.yearChange({detail:{value:'3'}});p.nicknameInput({detail:{value:'旧账号孩子'}});rt.session.set({token:'new',user:{id:'v'}});
 rt.privacy.status=async()=>({accepted:true,guardian_accepted:true});let writes=0;rt.api.request=async()=>{writes++;return {family:{id:'f'},child:{id:'c'}};};await p.saveFirst();assert.equal(writes,0);assert.equal(rt.session.firstChildDraft(),undefined);assert.equal(rt.session.read('_','family'),undefined);
});
test('a late first-child consent status cannot trigger a save after account switch',async()=>{
 const {p,rt}=page('onboarding');rt.session.set({token:'t',user:{id:'u'}});p.onLoad();p.yearChange({detail:{value:'3'}});p.nicknameInput({detail:{value:'旧账号孩子'}});let finish;rt.privacy.status=()=>new Promise(resolve=>finish=resolve);let writes=0;rt.api.request=async()=>{writes++;return {family:{id:'f'},child:{id:'c'}};};const pending=p.saveFirst();await tick();rt.session.set({token:'new',user:{id:'v'}});finish({accepted:true,guardian_accepted:true});await pending;
 assert.equal(writes,0);assert.equal(rt.session.firstChildDraft(),undefined);assert.equal(rt.session.read('_','family'),undefined);
});
test('start stops after owner change before it can validate or submit the previous first-child form',async()=>{
 const {p,rt}=page('onboarding');rt.session.set({token:'t',user:{id:'u'}});p.onLoad();p.yearChange({detail:{value:'3'}});p.nicknameInput({detail:{value:'旧账号孩子'}});rt.session.set({token:'new',user:{id:'v'}});let checks=0,writes=0;rt.privacy.status=async()=>{checks++;return {accepted:true,guardian_accepted:true};};rt.api.request=async()=>{writes++;return {family:{id:'f'},child:{id:'c'}};};
 await assert.doesNotReject(p.start());assert.equal(checks,0);assert.equal(writes,0);assert.equal(p.data.nickname,'宝贝');assert.equal(p.data.yearIndex,-1);assert.equal(rt.session.firstChildDraft(),undefined);assert.match(p.data.error,/账号已变化/);
});
