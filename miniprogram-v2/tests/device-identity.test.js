const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createSession } = require('../services/session');
const { createContextStore } = require('../stores/context');
const { createApi } = require('../services/api');
const { resolveEntry } = require('../services/entry');
const { storage } = require('./helpers');

function start(platform, appId='wx1111111111111111') {
  platform.getAccountInfoSync = () => ({miniProgram:{envVersion:'trial',appId}});
  const context = createContextStore();
  const session = createSession(platform, context);
  return {session,context,api:createApi(platform,session,context)};
}
const first = {user:{id:'101'},token:'synthetic-1'};
const second = {user:{id:'102'},token:'synthetic-2'};

test('cold start never sends a pre-switch bearer or adopts an unbound invitation or anonymous form', async () => {
  const platform = storage();
  platform.setStorageSync('v2:auth', first);
  platform.setStorageSync('v2:pending-invitation','old');
  platform.setStorageSync('v2:first-child-draft',{owner:'anonymous',form:{nickname:'old'}});
  platform.setStorageSync('v2:101:_:family','old-family');
  platform.setStorageSync('v2:101:old-family:intake-local:b',[{id:'saved'}]);
  const runtime = start(platform);
  platform.request = () => assert.fail('do not send old credentials');
  assert.equal(await resolveEntry(runtime),'onboarding');
  assert.equal(runtime.session.token(),undefined);
  assert.equal(runtime.session.firstChildDraft(),undefined);
  assert.equal(runtime.session.pending(),undefined);
  runtime.session.set(second);
  assert.equal(runtime.session.read('_','family'),undefined);
  assert.deepEqual(platform.getStorageSync('v2:101:old-family:intake-local:b'),[{id:'saved'}]);
});

test('the same app restores the same identity, scoped drafts and invitation across restarts', () => {
  const platform=storage();
  const a=start(platform).session;
  a.set(first);a.pending('invite-a');
  a.write('_','family','fa');
  const id=a.mutationKey('fa','upload',{id:'file'});
  const b=start(platform,'wx2222222222222222').session;
  assert.equal(b.token(),undefined);
  assert.equal(b.pending(),undefined);
  assert.equal(b.read('_','family'),undefined);
  b.set(second);b.write('_','family','fb');
  const restored=start(platform).session;
  assert.equal(restored.token(),first.token);
  assert.equal(restored.pending(),'invite-a');
  assert.equal(restored.read('_','family'),'fa');
  assert.equal(restored.mutationKey('fa','upload',{id:'file'}),id);
});

test('anonymous forms and incoming invitations survive only a matching app restart', () => {
  const platform=storage();
  const session=start(platform).session;
  session.pending('invitation');
  session.firstChildDraft({nickname:'saved'});
  const other=start(platform,'wx2222222222222222').session;
  assert.equal(other.pending(),undefined);
  assert.equal(other.firstChildDraft(),undefined);
  const restored=start(platform).session;
  assert.equal(restored.pending(),'invitation');
  assert.deepEqual(restored.firstChildDraft(),{nickname:'saved'});
  restored.set(first);
  assert.equal(restored.pending(),'invitation');
  assert.deepEqual(restored.firstChildDraft(),{nickname:'saved'});
});

test('unavailable platform identity never resumes a saved account or damages its session', () => {
  const platform=storage();
  start(platform).session.set(first);
  platform.getAccountInfoSync=()=>{throw new Error('unsupported');};
  const unavailable=createSession(platform,createContextStore());
  assert.equal(unavailable.token(),undefined);
  unavailable.logout();
  assert.equal(start(platform).session.token(),first.token);
});

test('an expired login followed by a cold start with another account cannot expose the previous invitation', async () => {
  const platform=storage();
  const {session,api}=start(platform);
  session.set(first);session.pending('invite-1');
  platform.request=o=>o.success({statusCode:401,data:{error:{code:'UNAUTHORIZED'}}});
  platform.reLaunch=()=>{};
  await assert.rejects(api.request('/privacy/status'),e=>e.status===401);
  const restored=start(platform).session;
  assert.equal(restored.pending(),'invite-1');
  restored.set(second);
  assert.equal(restored.pending(),undefined);
});

test('a logged-out invitation binds to the first signer and survives 401 and restart for that signer only', async () => {
  const platform=storage();
  const {session,api}=start(platform);
  session.pending('invite-1');session.set(first);
  platform.request=o=>o.success({statusCode:401,data:{error:{code:'UNAUTHORIZED'}}});
  platform.reLaunch=()=>{};
  await assert.rejects(api.request('/privacy/status'),e=>e.status===401);
  const restored=start(platform).session;
  restored.set(first);
  assert.equal(restored.pending(),'invite-1');
  restored.logout();
  assert.equal(start(platform).session.pending(),undefined);
});

function mediaHarness(statusCode, respond) {
  const platform=storage(), routes=[], removed=[];
  const {session,api,context}=start(platform);
  session.set(first);
  context.select({familyId:'f'});
  session.capability('f','editor');
  session.write('f','intake-local:b',[{id:'saved'}]);
  session.write('f','media-files',['/saved/img']);
  platform.removeSavedFile=({filePath})=>removed.push(filePath);
  platform.reLaunch=({url})=>routes.push(url);
  platform.downloadFile=o=>o.success({statusCode});
  platform.request=respond;
  const media=require('../services/media').createMedia(platform,api,session,context);
  return {session,routes,removed,media};
}

test('a 403 during a draft download checks renewed consent before removing unsent files',async()=>{
  const h=mediaHarness(403,o=>o.success({statusCode:403,data:{error:{code:'PRIVACY_CONSENT_REQUIRED'}}}));
  await assert.rejects(h.media.image('f','photo',{draft:true}),e=>e.code==='PRIVACY_CONSENT_REQUIRED');
  assert.deepEqual(h.routes,['/pages/privacy/privacy?mode=consent']);
  assert.deepEqual(h.removed,[]);
  assert.deepEqual(h.session.read('f','intake-local:b'),[{id:'saved'}]);
  assert.equal(h.session.canEdit('f'),false);
});

test('a failed membership check after a rejected download cannot be treated as a role change',async()=>{
  const h=mediaHarness(403,o=>o.fail({}));
  await assert.rejects(h.media.image('f','photo',{draft:true}),e=>e.code==='NETWORK');
  assert.deepEqual(h.removed,[]);
  assert.deepEqual(h.session.read('f','intake-local:b'),[{id:'saved'}]);
});

test('an expired session discovered during an original download follows normal reauthentication',async()=>{
  const h=mediaHarness(401,o=>o.success({statusCode:401,data:{error:{code:'UNAUTHORIZED'}}}));
  await assert.rejects(h.media.image('f','photo'),e=>e.status===401);
  assert.deepEqual(h.routes,['/pages/login/login']);
  assert.equal(h.session.token(),undefined);
});

test('a confirmed viewer after restart cannot retain previous editor uploads',()=>{
  const platform=storage(),removed=[];
  platform.removeSavedFile=({filePath})=>removed.push(filePath);
  const firstSession=start(platform).session;
  firstSession.set(first);
  firstSession.capability('f','editor');
  firstSession.write('f','media-files',['/saved/img']);
  firstSession.write('f','intake-local:b',[{id:'saved'}]);
  firstSession.write('other','media-files',['/saved/other']);
  const restored=start(platform).session;
  restored.capability('f','viewer');
  assert.deepEqual(removed,['/saved/img']);
  assert.equal(restored.read('f','intake-local:b'),undefined);
  assert.deepEqual(restored.read('other','media-files'),['/saved/other']);
});
