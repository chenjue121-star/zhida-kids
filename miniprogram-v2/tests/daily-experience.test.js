const { test } = require('node:test');
const assert = require('node:assert/strict');
const { storage } = require('./helpers');
const path = require('node:path');

function setup(name) {
  const root = path.resolve(__dirname, '..');
  for (const key of Object.keys(require.cache)) {
    if (['services', 'stores', 'pages'].some(part => key.startsWith(root + '/' + part + '/'))) delete require.cache[key];
  }
  global.wx = { ...storage(), request() { throw Error('unexpected request'); }, getLocation(o) { o.fail({}); } };
  let page;
  global.Page = def => { page = { ...def, data: structuredClone(def.data), setData(patch) {
    for (const [key, value] of Object.entries(patch)) {
      const parts = key.replace(/\[(\d+)\]/g, '.$1').split('.');
      const last = parts.pop();
      parts.reduce((target, part) => target[part], this.data)[last] = value;
    }
  } }; };
  require('../pages/' + name + '/' + name);
  delete global.Page;
  const rt = require('../services/runtime').getRuntime();
  rt.session.set({ token: 't', user: { id: 'u' } });
  require('../services/page').selectFamily('f');
  require('../services/page').selectChild('c');
  rt.session.capability('f', 'editor');
  page.familyId = 'f';
  page._visible = true;
  const today = '2026-12-31', child = {id:'c',nickname:'小禾'};
  const context = {today, target_date:today, role:'editor', weather:{status:'unknown'}, child,
    garments:[], plans:[], preference_subject:{mode:'family',owner_key:'family'}};
  Object.assign(page.data,{ready:true,writable:true,child});
  rt.outfits.context = async () => context;
  rt.outfits.recommend = async () => ({items:[], missing:[{code:'MISSING_SHOES',message:'还缺鞋子'}]});
  return {page,rt,today,context};
}

test('home starts independent reads together and avoids an unused wardrobe request', async () => {
  const {page,rt,context}=setup('home');
  const calls=[];
  rt.api.request=async path=>{
    calls.push(path);
    if(path.endsWith('/members'))return [{user_id:'u',role:'editor',status:'active'}];
    if(path.endsWith('/children'))return [context.child];
    return {id:'f',name:'家'};
  };
  const pending=page.reload();
  const started=calls.length;
  await pending;
  assert.equal(started,3);
  assert.equal(calls.length,3);
  assert.ok(page.data.ready);
});

test('changing date does not retain private child labels, stale errors or previous photos',()=>{
  const {page}=setup('home');
  Object.assign(page.data,{error:'旧错误',imageMessage:'照片失败',childAge:'旧年龄',today:'2026-05-02',targetDateLabel:'旧日期',draft:{main_items:[{image:'old'}]}});
  page.clearDaily();
  for(const key of ['error','imageMessage','childAge','today','targetDateLabel'])assert.equal(page.data[key],'',key);
  assert.equal(page.data.draft,null);
});

test('a failed daily request can be retried, keeping missing garment advice visible',async()=>{
  const {page,rt,context}=setup('home');
  rt.outfits.context=async()=>{throw Error('网络中断');};
  await page.loadWeather();
  assert.match(page.data.error,/网络中断/);
  rt.outfits.context=async()=>context;
  await page.loadWeather();
  assert.equal(page.data.error,'');
  assert.deepEqual(page.data.missing,['还缺鞋子']);
  assert.equal(page.data.tomorrowLabel,'1月1日 周五');
});

test('completed draft cannot come back as tomorrow’s suggestion after the last plan was cancelled', async()=>{
  const {rt,page,context,today}=setup('home');
  const draft=rt.outfitStore.open('f','c',today,{preference_subject:context.preference_subject});
  rt.outfitStore.patch({main_items:[{id:'old'}]});
  rt.outfitStore.completeSelection({id:'cancelled',version:1},draft.draft_id);
  await page.loadWeather();
  assert.notEqual(page.data.draft.draft_id,draft.draft_id);
  assert.equal(page.data.draft.main_items.length,0);
  assert.deepEqual(page.data.missing,['还缺鞋子']);
});

test('city edits dismiss slow suggestions and stop the old request from disabling manual entry',async()=>{
  const {page,rt}=setup('location');
  let resolve;
  rt.api.request=()=>new Promise(r=>{resolve=r;});
  page.inputCity({detail:{value:'苏州'}});
  const pending=page.search();
  page.inputCity({detail:{value:'成都'}});
  assert.equal(page.data.loading,false);
  resolve([{name:'苏州市'}]);
  await pending;
  assert.deepEqual(page.data.suggestions,[]);
  assert.equal(page.data.city,'成都');
});

test('calendar switches years and returns to family today without losing filters',async()=>{
  const {page,rt,today,context}=setup('calendar');
  const calls=[];
  Object.assign(page.data,{today,month:'2026-12',selectedDate:today,children:[context.child],childIndex:1,includeCancelled:true});
  rt.plans.calendar=async(f,q)=>{calls.push(q);return {today,role:'editor',plans:[]};};
  await page.stepMonth({currentTarget:{dataset:{step:1}}});
  assert.equal(page.data.month,'2027-01');
  await page.goToday();
  assert.equal(page.data.selectedDate,today);
  assert.equal(calls[1].child_id,'c');
  assert.equal(calls[1].include_cancelled,true);
});

test('calendar keeps the child by identity after the household list changes order', async()=>{
  const {page,rt,today,context}=setup('calendar');
  const other={id:'d',nickname:'小云'};
  Object.assign(page.data,{today,month:'2026-12',selectedDate:today,children:[context.child,other],childIndex:1});
  rt.api.request=async path=>path.endsWith('/members')?[{user_id:'u',role:'editor',status:'active'}]:[other,context.child];
  let query;
  rt.plans.calendar=async(f,q)=>{query=q;return {today,role:'editor',plans:[]};};
  await page.reload();
  assert.equal(query.child_id,'c');
  assert.equal(page.data.childIndex,2);
});

test('thumbnail queue bounds work, stops after navigation and preserves indices', async()=>{
  const {forEachPhoto}=require('../services/photo-queue');
  let active=0,peak=0,visible=true;
  const seen=[];
  await forEachPhoto(Array.from({length:20},(_,i)=>i),()=>visible,async (item,index)=>{
    assert.equal(item,index); seen.push(index); peak=Math.max(peak,++active);
    await Promise.resolve();
    active--;visible=false;
  });
  assert.equal(peak,4);
  assert.deepEqual(seen,[0,1,2,3]);
});

test('photo preview failure leaves the family date request running for calendar reuse',async()=>{
  const {page,rt,today}=setup('plan-detail');
  const garment={id:'top',asset_id:'photo',category:'top'};
  page.id='p';
  rt.api.request=async path=>path.endsWith('/members')?[{user_id:'u',role:'editor',status:'active'}]:[];
  rt.plans.detail=async()=>({id:'p',family_id:'f',version:1,child_id:'c',status:'selected',target_date:'2026-01-01',
    main_items:[garment],backup:{mode:'none',items:[]}});
  let resolve;
  rt.plans.calendar=()=>new Promise(r=>{resolve=r;});
  rt.media.image=async()=>'/test-thumb';
  rt.media.preview=async()=>{throw Error('离线');};
  const request=page.reload();
  await new Promise(r=>setImmediate(r));
  await page.preview({currentTarget:{dataset:{id:'top'}}});
  const stillLoading=page.data.loading;
  resolve({today,timezone:'Asia/Shanghai'});
  await request;
  page.openReuse();
  assert.equal(stillLoading,true);
  assert.equal(page.data.reuseDate,today);
  assert.ok(page.data.imageMessage);
});

test('unknown family day never defaults reuse to the historical date',()=>{
  const {page}=setup('plan-detail');
  page.data.plan={target_date:'2024-01-01'};
  page.openReuse();
  assert.equal(page.data.reuseOpen,false);
});

test('late shared thumbnail cannot open after a membership change',async()=>{
  const {rt}=setup('home');
  let response,previewed=false,deleted=false;
  wx.downloadFile=o=>{response=o;};
  wx.getFileSystemManager=()=>({unlink:()=>{deleted=true;}});
  wx.previewImage=()=>{previewed=true;};
  const pending=rt.media.preview('f','garment');
  rt.session.capability('f',null);
  response.success({statusCode:200,tempFilePath:'stale'});
  await assert.rejects(pending,{code:'STALE'});
  assert.equal(previewed,false);
  assert.equal(deleted,true);
});

test('one thumbnail hydrates repeated pieces and failure becomes an actionable placeholder',async()=>{
  const {page,rt}=setup('home');
  const shared={id:'top',asset_id:'photo'};
  page.data.draft={draft_id:'d',revision:1,main_items:[shared,{id:'hat',asset_id:'missing'}],backup:{items:[{...shared}]}};
  const calls=[];
  rt.media.image=async(f,id,options)=>{
    calls.push({id,options});
    if(id==='missing')throw Error('离线');
    return 'thumb';
  };
  await require('../services/outfit-view').images(page);
  assert.equal(calls.length,2);
  assert.ok(calls.every(c=>c.options.thumbnail));
  assert.equal(page.data.draft.main_items[0].image,'thumb');
  assert.equal(page.data.draft.backup.items[0].image,'thumb');
  assert.equal(page.data.draft.main_items[1].imageError,true);
});

test('viewer cannot see a cached unselected suggestion or request one',async()=>{
  const {page,rt,context}=setup('home');
  context.role='viewer';
  context.suggestion={items:[{id:'private'}]};
  let attempts=0;
  rt.outfits.recommend=async()=>{attempts++;};
  await page.loadWeather();
  assert.equal(page.data.draft,null);
  assert.equal(attempts,0);
});

test('a child and date switch can reuse the same live position only for the same child',async()=>{
  const {page,rt}=setup('home');
  let count=0;
  wx.getLocation=({success})=>{count++;success({latitude:31,longitude:120});};
  await page.loadWeather();
  await page.mode({currentTarget:{dataset:{mode:'tomorrow'}}});
  assert.equal(count,1);
  require('../services/page').selectChild('d');
  assert.deepEqual(rt.outfitLocation.read('f','d'),{});
});

test('returning to home never sends a previous location after permission is withdrawn',async()=>{
  const {page,rt,context}=setup('home');
  wx.getLocation=({success})=>success({latitude:31,longitude:120});
  await page.loadWeather();
  assert.equal(rt.outfitLocation.read('f','c').lat,31);
  page.onHide();
  wx.getLocation=({fail})=>fail({});
  const requests=[];
  rt.api.request=async p=>p.endsWith('/members')?[{user_id:'u',role:'editor',status:'active'}]:p.endsWith('/children')?[context.child]:{id:'f'};
  rt.outfits.context=async(f,q)=>{requests.push(q);return context;};
  await page.onShow();
  await new Promise(r=>setImmediate(r));
  assert.equal(requests.length,1);
  assert.equal(requests[0].lat,undefined);
});

test('backup drafts never retain temporary paths and old previews are revalidated',async()=>{
  const {page,rt,today}=setup('home');
  rt.outfitStore.open('f','c',today);
  const piece={id:'hat',asset_id:'h',image:'wxfile://expired.jpg',imageError:true};
  rt.outfitStore.stageBackup({mode:'partial',items:[piece]});
  const confirmed=rt.outfitStore.confirmBackup();
  assert.equal(confirmed.backup.items[0].image,undefined);
  assert.equal(confirmed.backup.items[0].imageError,undefined);
  page.data.draft={...confirmed,backup:{mode:'partial',items:[piece]}};
  rt.media.image=async()=>'/fresh-thumb';
  await require('../services/outfit-view').images(page);
  assert.equal(page.data.draft.backup.items[0].image,'/fresh-thumb');
  assert.equal(page.data.draft.backup.items[0].imageError,false);
});

for(const name of ['calendar','plan-detail'])test(name+' clears private data when access revocation arrives after a parallel network failure',async()=>{
  const {page,rt}=setup(name);
  page.id='p';
  Object.assign(page.data,{children:[{id:'c',nickname:'private'}],dayPlans:[{id:'old'}],plan:{id:'old'},sourceView:{image:'private'}});
  let rejectMembers;
  rt.api.request=path=>path.endsWith('/members')?new Promise((_,reject)=>{rejectMembers=reject;}):Promise.reject(Error('offline'));
  await page.reload();
  rt.session.clearFamily('f');
  rejectMembers(Object.assign(Error('无权查看此家庭'),{familyId:'f',contextEpoch:rt.context.capture().epoch,code:'FAMILY_ACCESS_REVOKED'}));
  await new Promise(r=>setImmediate(r));
  assert.equal(page.data.ready,false);
  assert.equal(page.data.accessRevoked,true);
  assert.match(page.data.error,/无权/);
  if(name==='calendar')assert.deepEqual(page.data.dayPlans,[]);
  else assert.equal(page.data.sourceView,null);
});

test('home restores child storage even when the visible child did not change',async()=>{
  const {page,rt,context}=setup('home');
  rt.session.remove('f','child');
  rt.api.request=async p=>p.endsWith('/members')?[{user_id:'u',role:'editor',status:'active'}]:p.endsWith('/children')?[context.child]:{id:'f'};
  await page.onShow();
  await new Promise(r=>setImmediate(r));
  assert.equal(rt.session.read('f','child'),'c');
  assert.equal(page.data.contextReady,true);
});

test('archiving a sibling keeps the current child selected',async()=>{
  const {page,rt}=setup('child-edit');
  page.childId='d';
  Object.assign(page.data,{role:'editor',version:1,archiveSheet:true});
  rt.api.request=async()=>({});
  wx.reLaunch=()=>{};
  await page.confirmArchive();
  assert.equal(rt.session.read('f','child'),'c');
});

test('returning to family preferences after a cross-date cancellation starts a fresh editable recommendation',async()=>{
  const {page,rt,today,context}=setup('home');
  const tomorrow='2027-01-01',requests=[];
  const mode=mode=>page.mode({currentTarget:{dataset:{mode}}});
  const switchPreference=async index=>{
    page.criteria();
    assert.equal(page.data.criteriaSheet,true);
    page.preference({detail:{value:index}});
    await page.applyCriteria();
  };
  let plan;
  rt.api.request=async(path,options={})=>{
    if(path.endsWith('/plans')){
      plan={...options.data,id:'p',version:1,status:'selected',preference_subject:context.preference_subject};
      return {status:'completed',operation_id:options.data.operation_id,plan};
    }
    if(path.endsWith('/plans/p/cancel')){
      plan={...plan,version:2,status:'cancelled'};
      return {status:'completed',operation_id:options.data.operation_id,plan};
    }
    if(path.endsWith('/members'))return [{user_id:'u',role:'editor',status:'active'}];
    if(path.endsWith('/children'))return [context.child];
    return {id:'f'};
  };
  rt.outfits.context=async(f,q)=>{
    const target_date=q.target_date || (q.date_mode==='tomorrow'?tomorrow:today);
    return {...context,target_date,plans:plan && plan.status==='selected' && plan.target_date===target_date?[plan]:[],
      preference_subject:q.preference_mode==='family'?context.preference_subject:{mode:'current_member',owner_key:'member:u'}};
  };
  rt.outfits.recommend=async(f,q)=>{
    requests.push(q);
    return {items:[{id:'item'+requests.length,version:1}]};
  };
  await page.loadWeather();
  const original=rt.outfitStore.get();
  const receipt=await rt.outfits.save('f',rt.outfitStore.payload());
  rt.outfitStore.completeSelection(receipt.plan,original.draft_id);
  await page.loadWeather();
  assert.equal(page.data.selectedPlan.id,plan.id);
  await mode('tomorrow');
  await switchPreference(1);
  assert.equal(page.data.draft.preference_mode,'current_member');
  const otherDay=rt.outfitStore.get();
  page.onHide();
  await rt.plans.cancel('f',plan.id,plan.version);
  assert.equal(plan.status,'cancelled');
  await page.onShow();
  await new Promise(resolve=>setImmediate(resolve));
  await mode('today');
  assert.equal(page.data.draft.preference_mode,'current_member');
  await switchPreference(0);
  assert.equal(page.data.error,'');
  const replacement=rt.outfitStore.get();
  assert.notEqual(replacement.draft_id,original.draft_id);
  assert.notEqual(replacement.action_id,original.action_id);
  assert.equal(replacement.draft_id,page.data.draft.draft_id);
  assert.equal(replacement.target_date,today);
  assert.equal(replacement.preference_mode,'family');
  assert.equal(requests.at(-1).draft_id,replacement.draft_id);
  await page.changeOutfit();
  assert.deepEqual(requests.at(-1).exclude_combination,[replacement.main_items[0].id]);
  assert.equal(page.data.draft.main_items[0].id,'item'+requests.length);
  assert.deepEqual(rt.outfitStore.open('f','c',tomorrow,otherDay),otherDay);
});
