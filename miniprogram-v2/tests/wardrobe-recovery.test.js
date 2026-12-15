const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { storage } = require('./helpers');

function harness(name) {
  const root=path.resolve(__dirname,'..');
  for (const key of Object.keys(require.cache)) {
    if (key.startsWith(root+'/services/') || key.startsWith(root+'/pages/')) delete require.cache[key];
  }
  let definition;
  const patches=[];
  global.wx={...storage(),showModal:o=>o.success({confirm:true}),showToast(){}};
  global.Page=d=>definition=d;
  require('../pages/'+name+'/'+name);
  delete global.Page;
  const p={...definition,data:structuredClone(definition.data),setData(values){
    patches.push(values);
    for(const [key,value] of Object.entries(values)){
      const keys=key.replace(/\[(\d+)\]/g,'.$1').split('.');
      let target=this.data;
      for(const k of keys.slice(0,-1))target=target[k];
      target[keys.at(-1)]=value;
    }
  }};
  const rt=require('../services/runtime').getRuntime();
  rt.session.set({token:'test',user:{id:'u'}});
  require('../services/page').selectFamily('f');
  rt.session.capability('f','editor');
  p.familyId='f';p._visible=true;p.data.writable=true;p.data.ready=true;
  rt.api.request=async url=>url.endsWith('/members')?[{user_id:'u',role:'editor',status:'active'}]:[{id:'a',nickname:'豆豆'},{id:'b',nickname:'果果'}];
  return {p,rt,patches};
}

function batch(selected=false){
  return {id:'batch',default_child_id:'a',items:[],candidates:[{
    id:'c',version:selected?2:1,selected,category:'top',owners:[{child_id:'a',fit:'fit'}]
  }]};
}

for (const name of ['wardrobe','wardrobe-removed']) {
  test(name+' limits thumbnail concurrency, skips previous pages and patches only individual image fields',async()=>{
    const {p,rt,patches}=harness(name);
    p.data.items=Array.from({length:30},(_,i)=>({id:String(i),asset_id:'photo'+i}));
    let pending=0,peak=0;const calls=[];
    rt.media.image=async(f,id,options)=>{
      calls.push({id,options});peak=Math.max(peak,++pending);
      await new Promise(r=>setImmediate(r));pending--;return '/thumb/'+id;
    };
    await p.loadImages(()=>true);
    assert.ok(peak<=4);assert.equal(calls.length,30);
    assert.ok(calls.every(c=>c.options?.thumbnail && !c.options?.draft));
    assert.ok(patches.every(entry=>!Object.hasOwn(entry,'items')));
    assert.equal(p.data.items[29].image,'/thumb/photo29');
    p.data.items.push({id:'30',asset_id:'photo30'});
    await p.loadImages(()=>true);
    assert.equal(calls.length,31);
  });
  test(name+' stops queued downloads after the page is hidden',async()=>{
    const {p,rt}=harness(name);
    p.data.items=Array.from({length:24},(_,i)=>({id:String(i),asset_id:'a'+i}));
    let calls=0;
    rt.media.image=async()=>{calls++;return '/late';};
    const promise=p.loadImages(()=>true);
    p.onHide();await promise;
    assert.ok(calls<=4);assert.ok(!p.data.items.some(g=>g.image));
  });
}

for(const name of ['intake','intake-confirm']){
  test(name+' preserves the batch on a temporary outage and rechecks without resubmitting',async()=>{
    const {p,rt}=harness(name);p.batchId='batch';p.update(batch());p.images=()=>{};
    let requests=0;
    rt.intake.get=async()=>{
      if(!requests++)throw Object.assign(new Error('断网'),{code:'NETWORK'});
      return batch(true);
    };
    try{
      await p.refresh();
      assert.ok(p.data.progressError);assert.ok(p._timer);assert.equal(p.data.batch.id,'batch');
      await p.refresh();assert.equal(p.data.progressError,'');assert.equal(p.data.batch.candidates[0].selected,true);
      assert.equal(requests,2);
    } finally {p.onHide();}
  });
  test(name+' drops older background reads and never retries after edit access is revoked',async()=>{
    const {p,rt}=harness(name);p.batchId='batch';p.update(batch());p.images=()=>{};
    let release;rt.intake.get=()=>new Promise(r=>release=r);
    const stale=p.refresh();
    rt.intake.get=async()=>batch(true);await p.refresh();release(batch());await stale;
    assert.equal(p.data.batch.candidates[0].selected,true);
    rt.intake.get=async()=>{rt.session.capability('f','viewer');throw Object.assign(new Error('无编辑权限'),{familyId:'f',code:'EDIT_ACCESS_REVOKED'});};
    await p.refresh();assert.equal(p.data.batch,null);assert.equal(p.data.writable,false);assert.ok(!p._timer);
  });
}

test('saving cannot race the authoritative reread of a checkbox change',async()=>{
  const {p,rt}=harness('intake-confirm');p.batchId='batch';p.update(batch());p.images=()=>{};
  let release;rt.intake.get=()=>new Promise(r=>release=r);rt.intake.candidate=async()=>({});
  const changing=p.select({detail:{value:['c']}});
  await new Promise(r=>setImmediate(r));assert.equal(p.data.busy,true);
  release(batch(true));await changing;
  assert.equal(p.data.busy,false);assert.equal(p.entries()[0].expected_version,2);
});

test('a different selection arriving during the confirmation dialog is not silently submitted',async()=>{
  const {p,rt}=harness('intake-confirm');p.batchId='batch';p.update(batch(true));
  let modal,saves=0;global.wx.showModal=opts=>modal=opts;
  rt.intake.confirm=async()=>{saves++;};p.refresh=()=>{};
  const pending=p.save();const changed=batch(true);changed.candidates.push({...changed.candidates[0],id:'extra'});
  p.update(changed);modal.success({confirm:true});await pending;
  assert.equal(saves,0);assert.match(p.data.error,/重新核对/);
});

test('returning from a preview retains unsaved owner choices after rechecking access',async()=>{
  const {p,rt}=harness('garment-owners');p.mode='sharing';p.id='g';
  rt.wardrobe.get=async()=>({id:'g',version:1,owners:[{child_id:'a',fit:'fit'}]});
  await p.reload();p.choose({detail:{value:['a','b']}});p.fit({currentTarget:{dataset:{id:'b'}},detail:{value:2}});
  p.onHide();await p.onShow();await new Promise(r=>setImmediate(r));
  assert.equal(p.data.choices[1].selected,true);assert.equal(p.data.choices[1].fit,'large');
  p.onHide();rt.api.request=async()=>[{user_id:'u',role:'viewer',status:'active'}];
  await p.onShow();await new Promise(r=>setImmediate(r));
  assert.deepEqual(p.data.choices,[]);assert.equal(p.data.writable,false);
});

test('an initial network failure can be retried without opening another page',()=>{
  for(const name of ['intake','intake-confirm','garment-edit','garment-owners']){
    const markup=fs.readFileSync(path.resolve(__dirname,'../pages',name,name+'.wxml'),'utf8');
    assert.match(markup,/wx:elif="{{!ready[^"]*}}" bindtap="reload"/,name);
  }
});

test('when the last selected child has gone, wardrobe and subsequent garment actions use the same active child', async()=>{
  const {p,rt}=harness('wardrobe');rt.session.write('f','child','archived');
  let filters;rt.wardrobe.list=async(f,query)=>{filters=query;return {items:[],total:0};};
  rt.intake.list=async()=>[];await p.reload();
  assert.equal(filters.child_id,'a');assert.equal(p.data.child.id,'a');
  assert.equal(rt.session.read('f','child'),'a');assert.equal(rt.context.capture().current.childId,'a');
  assert.equal(p.data.loading,false);
});

test('switching a filter only reloads matching garments and exposes the active filters', async()=>{
  const {p,rt}=harness('wardrobe');let calls=0;
  p.data.child={id:'a'};p.data.stateIndex=2;p.data.categoryKey='top';p.syncFilters();
  rt.api.request=async()=>{throw new Error('unexpected membership request');};
  rt.wardrobe.list=async(f,query)=>{calls++;assert.equal(query.category,'top');assert.equal(query.state,'washing');return {items:[],total:0};};
  await p.reload(true);
  assert.equal(calls,1);assert.match(p.data.filterLabel,/待洗/);assert.match(p.data.filterLabel,/上衣/);
  assert.equal(p.data.emptyCloset,false);
});

test('more than 100 selections cannot start a bulk write', async()=>{
  const {p,rt}=harness('wardrobe');p.data.items=Array.from({length:101},(_,i)=>({id:String(i)}));
  let requests=0;rt.wardrobe.bulk=async()=>{requests++;throw new Error('over limit');};
  p.selectAll();p.openBulk({currentTarget:{dataset:{action:'archive'}}});
  assert.equal(p.data.bulkSheet,false);
  p.data.bulkAction='archive';await p.applyBulk();assert.equal(requests,0);
});

test('the unknown color choice is exclusive and users can switch back to it',()=>{
  const {p}=harness('garment-edit');p.openColors();p.colors({detail:{value:['unknown','red']}});
  assert.deepEqual(p.data.colorDraft,['red']);p.colors({detail:{value:['unknown','red']}});
  assert.deepEqual(p.data.colorDraft,['unknown']);
});

test('garment detail explains fit and availability before an outfit is attempted',()=>{
  const {p,rt}=harness('garment-detail');rt.session.write('f','child','a');
  const garment={id:'coat',version:1,state:'washing',owners:[{child_id:'a',fit:'unknown'}]};
  p.showGarment(garment);assert.match(p.data.outfitHint,/待洗/);
  p.showGarment({...garment,state:'ready'});assert.match(p.data.outfitHint,/合身/);
  p.showGarment({...garment,state:'ready',owners:[{child_id:'a',fit:'fit'}]});
  assert.equal(p.data.outfitHint,'');
  p.data.pendingArchive=true;p.outfit();assert.equal(rt.session.read('f','outfit-origin'),undefined);
});

test('closing a bulk dialog with an uncertain outcome keeps recovery reachable without trapping selection mode',()=>{
  const {p}=harness('wardrobe');
  p.data.bulkMode=true;p.data.bulkSheet=true;p.data.pendingOperation=true;p.data.items=[{id:'g'}];p.setSelection(['g']);
  p.closeBulk();
  assert.equal(p.data.bulkMode,false);assert.equal(p.data.bulkSheet,false);assert.equal(p.data.pendingOperation,true);
  assert.deepEqual(p.data.selected,[]);
});

test('unfinished local uploads and missing receipts stay reachable when the cloud pending list is empty',async()=>{
  const {rt}=harness('wardrobe');
  rt.session.write('f','intake-operation:last',{operation_id:'lost',entries:[{candidate_id:'c'}]});
  rt.session.write('f','intake-local:first',[{client_id:'p',status:'uploadFailed',local_path:'/local'}]);
  rt.session.write('f','intake-local:done',[{client_id:'other',asset_id:'file'}]);
  rt.session.write('f','intake-local:removed',[{client_id:'r',discarded:true}]);
  rt.session.write('other','intake-operation:elsewhere',{operation_id:'other'});
  rt.api.request=async()=>[];
  const list=await rt.intake.list('f');
  assert.deepEqual(list.map(b=>b.id).sort(),['first','last']);
  assert.equal(list.find(b=>b.id==='first').localCount,1);
  assert.equal(list.find(b=>b.id==='last').pendingConfirmation,true);
  assert.ok(!JSON.stringify(list).includes('/local'));
  rt.session.set({token:'new',user:{id:'someone'}});rt.session.capability('f','editor');
  assert.deepEqual(await rt.intake.list('f'),[]);
});

test('a failed local upload and a server draft for the same batch have a single continuation entry',async()=>{
  const {rt}=harness('wardrobe');
  rt.session.write('f','intake-local:b',[{client_id:'p',status:'uploadFailed'}]);
  rt.api.request=async()=>[{id:'b',items:[{client_id:'p'}],pending_candidates_count:3,unresolved_items_count:1}];
  const list=await rt.intake.list('f');
  assert.equal(list.length,1);assert.equal(list[0].pending_candidates_count,3);assert.equal(list[0].localCount,1);
});

test('reconciling an acknowledged upload never resends an already stored or discarded photo',()=>{
  const {p}=harness('intake');p.batchId='b';
  p.store([{client_id:'one',local_path:'/one',status:'uploading'},{client_id:'two',local_path:'/two',status:'uploadFailed'}]);
  p.update({id:'b',items:[
    {id:'i',source:'camera',client_id:'one',asset_id:'asset',status:'succeeded'},
    {id:'j',source:'camera',client_id:'two',discarded:true}
  ],candidates:[]});
  assert.equal(p.local()[0].asset_id,'asset');assert.ok(!p.local().some(x=>!x.asset_id && !x.discarded));
});

const discardEvent=client=>({currentTarget:{dataset:{client}}});

test('discarding an unsent photo removes its saved copy and preserves other photos and families',async()=>{
  const {p,rt}=harness('intake');
  p.batchId='batch';p.update(batch());
  const removed=[];
  wx.chooseMedia=o=>o.success({tempFiles:[{tempFilePath:'/temp/photo'}]});
  wx.saveFile=o=>o.success({savedFilePath:'/saved/photo'});
  wx.removeSavedFile=o=>{removed.push(o.filePath);o.success();};
  rt.session.write('other','media-files',['/saved/other']);
  rt.session.write('f','media-files',['/saved/keep']);
  rt.intake.item=async()=>{throw new Error('not connected');};
  rt.intake.get=async()=>batch();
  await p.album();
  await new Promise(resolve=>setImmediate(resolve));
  const [photo]=p.local();
  assert.equal(photo.status,'uploadFailed');
  assert.equal(photo.local_saved,true);
  await p.discardLocal(discardEvent(photo.client_id));
  assert.deepEqual(p.local(),[]);
  assert.equal(p.data.photoCount,0);
  assert.deepEqual(removed,['/saved/photo']);
  assert.deepEqual(rt.session.read('f','media-files'),['/saved/keep']);
  assert.deepEqual(rt.session.read('other','media-files'),['/saved/other']);
});

test('failed deletion keeps the saved path for cleanup on logout but never resumes upload',async()=>{
  const {p,rt}=harness('intake');
  p.batchId='batch';p.update(batch());
  const removed=[];
  wx.removeSavedFile=o=>{removed.push(o.filePath);o.fail({errMsg:'busy'});};
  rt.session.write('f','media-files',['/saved/photo']);
  p.store([{client_id:'c',local_path:'/saved/photo',local_saved:true,status:'uploadFailed'}]);
  await p.discardLocal(discardEvent('c'));
  assert.deepEqual(p.local(),[]);
  assert.deepEqual(removed,['/saved/photo']);
  assert.deepEqual(rt.session.read('f','media-files'),['/saved/photo']);
  rt.session.logout();
  assert.deepEqual(removed,['/saved/photo','/saved/photo']);
});

test('late file deletion confirmation never edits another account’s saved paths',async()=>{
  const {p,rt}=harness('intake');
  p.batchId='batch';p.update(batch());
  let done;
  wx.removeSavedFile=o=>{if(o.success)done=o.success;};
  rt.session.write('f','media-files',['/saved/photo']);
  p.store([{client_id:'c',local_path:'/saved/photo',local_saved:true,status:'uploadFailed'}]);
  const discarded=p.discardLocal(discardEvent('c'));
  await new Promise(resolve=>setImmediate(resolve));
  rt.session.set({token:'new',user:{id:'other'}});
  rt.session.write('f','media-files',['/saved/photo']);
  done();await discarded;
  assert.deepEqual(rt.session.read('f','media-files'),['/saved/photo']);
});

test('cancellation, temporary files and saved files still used by another batch never trigger deletion',async()=>{
  const {p,rt}=harness('intake');
  p.batchId='batch';p.update(batch());
  const removed=[];
  wx.removeSavedFile=o=>removed.push(o.filePath);
  const saved={client_id:'c',local_path:'/saved/photo',local_saved:true,status:'uploadFailed'};
  rt.session.write('f','media-files',['/saved/photo']);
  p.store([saved,{client_id:'temp',local_path:'/temp/photo',local_saved:false,status:'uploadFailed'}]);
  wx.showModal=o=>o.success({confirm:false});
  await p.discardLocal(discardEvent('c'));
  assert.equal(p.local().length,2);
  wx.showModal=o=>o.success({confirm:true});
  rt.session.write('f','intake-local:other',[{...saved,client_id:'other'}]);
  await p.discardLocal(discardEvent('c'));
  await p.discardLocal(discardEvent('temp'));
  assert.deepEqual(p.local(),[]);
  assert.deepEqual(removed,[]);
  assert.deepEqual(rt.session.read('f','media-files'),['/saved/photo']);
});

for(const outcome of ['lost','success','not-executed'])test(
  'restore after backgrounding reconciles the first submission before saving a changed owner ('+outcome+')',
  async()=>{
    const {p,rt}=harness('garment-owners');
    const archived={id:'g',version:1,archived_at:'2026-10-01',owners:[],last_owners:[{child_id:'a',fit:'fit'}]};
    const restored={...archived,version:2,archived_at:null,owners:[{child_id:'a',fit:'fit'}]};
    const other=rt.api.request,submissions=[],queries=[];
    let hiddenResponse,current=archived,backs=0;
    wx.navigateBack=()=>{backs++;};
    rt.api.request=async(url,options={})=>{
      if(url.endsWith('/garments/g'))return current;
      if(url.endsWith('/restore')){
        submissions.push(options.data);
        if(submissions.length>1)return {...restored,owners:options.data.owners};
        return new Promise((resolve,reject)=>{hiddenResponse=()=>{
          if(outcome!=='not-executed')current=restored;
          if(outcome==='success')resolve(current);
          else reject(Object.assign(new Error('timeout'),{code:'NETWORK'}));
        };});
      }
      if(url.includes('/wardrobe-operations/')){
        queries.push(url);
        return {status:'completed',results:[{status:'success',garment:current}]};
      }
      if(url.endsWith('/restore/resolve')){
        assert.deepEqual(options.data,submissions[0]);
        return {status:'completed',results:[{status:'failed',error:{code:'NOT_EXECUTED',message:'未执行'}}]};
      }
      return other(url,options);
    };
    p.onLoad({mode:'restore',id:'g'});
    await p.onShow();
    const fit=id=>p.fit({currentTarget:{dataset:{id}},detail:{value:1}});
    fit('a');
    const saving=p.save();
    p.onHide();hiddenResponse();await saving;
    assert.deepEqual(submissions[0].owners,[{child_id:'a',fit:'fit'}]);
    await p.onShow();
    if(outcome==='success'){
      assert.equal(p.data.alreadyRestored,true);
      assert.equal(p.data.garment.owners[0].child_id,'a');
      assert.equal(p.data.pendingRestore,false);
      assert.equal(backs,0);
      return;
    }
    assert.equal(p.data.pendingRestore,true);
    p.choose({detail:{value:['b']}});fit('b');
    assert.equal(p.data.canSave,false);
    await p.save();
    assert.deepEqual(queries,[]);assert.equal(backs,0);assert.equal(submissions.length,1);
    if(outcome==='lost'){
      await p.queryRestore();
      assert.deepEqual(queries,['/families/f/wardrobe-operations/'+submissions[0].operation_id]);
      assert.equal(p.data.alreadyRestored,true);
      assert.equal(p.data.garment.owners[0].child_id,'a');
    }else{
      await p.resolveRestore();
      assert.equal(p.data.canSave,true);
      await p.save();
      assert.deepEqual(submissions[1].owners,[{child_id:'b',fit:'fit'}]);
      assert.notEqual(submissions[1].operation_id,submissions[0].operation_id);
      assert.equal(backs,1);
    }
    assert.equal(p.data.pendingRestore,false);
  });

function registeredPhoto(){
  const {p,rt}=harness('intake'),removed=[];
  const item={id:'i',client_id:'p',source:'album',status:'manual',asset_id:null,version:2};
  const photo={...item,item_id:'i',status:'uploadFailed',local_path:'/saved/photo',local_saved:true};
  const draft={...batch(),items:[item],candidates:[]};
  const discarded={...item,discarded:true,version:3};
  p.batchId=draft.id;
  p.store([photo]);p.update(draft);
  rt.session.write('f','media-files',[photo.local_path]);
  wx.removeSavedFile=o=>{removed.push(o.filePath);o.success?.();};
  rt.intake.discardItem=async()=>discarded;
  rt.intake.get=async()=>({...draft,items:[discarded]});
  return {p,rt,removed,photo,discard:()=>p.discard({currentTarget:{dataset:{id:item.id}}})};
}

test('discard after photo registration and failed upload removes the saved copy before the next refresh',async()=>{
  const {p,rt,removed,photo,discard}=registeredPhoto();
  rt.intake.get=async()=>{throw new Error('offline');};
  await discard();
  assert.deepEqual(p.local(),[]);
  assert.deepEqual(removed,[photo.local_path]);
  assert.equal(rt.session.read('f','media-files'),undefined);
  assert.equal(p.data.photoCount,0);
});

test('a confirmed server discard cleans up once on reload after losing the original reply',async()=>{
  const {p,rt,removed,photo,discard}=registeredPhoto();
  rt.intake.discardItem=async()=>{throw Object.assign(new Error('offline'),{code:'NETWORK'});};
  await discard();
  assert.deepEqual(p.local(),[photo]);assert.deepEqual(removed,[]);
  await p.reload();await p.refresh();
  assert.equal(p.data.photoCount,0);assert.deepEqual(p.local(),[]);
  assert.deepEqual(removed,[photo.local_path]);
});

test('a registered photo discarded in one batch keeps a saved file used in another',async()=>{
  const {p,rt,removed,photo,discard}=registeredPhoto();
  rt.session.write('f','intake-local:second',[{...photo,item_id:'other'}]);
  await discard();
  assert.deepEqual(p.local(),[]);
  assert.deepEqual(removed,[]);
  assert.deepEqual(rt.session.read('f','media-files'),[photo.local_path]);
});

test('discarding a registered photo while leaving the page only cleans up the original account',async()=>{
  const {p,rt,removed,photo,discard}=registeredPhoto();
  const reply=rt.intake.discardItem;
  let finish;
  rt.intake.discardItem=()=>new Promise(resolve=>{finish=()=>resolve(reply());});
  const pending=discard();await new Promise(r=>setImmediate(r));p.onHide();
  finish();await pending;
  assert.deepEqual(p.local(),[]);assert.deepEqual(removed,[photo.local_path]);
});

test('late registered photo discard cannot delete a matching draft in a new session',async()=>{
  const {p,rt,removed,photo,discard}=registeredPhoto();
  const reply=rt.intake.discardItem;
  let finish;
  rt.intake.discardItem=()=>new Promise(resolve=>{finish=()=>resolve(reply());});
  const pending=discard();await new Promise(r=>setImmediate(r));
  rt.session.set({token:'new',user:{id:'another'}});removed.length=0;
  rt.session.capability('f','editor');p.store([photo]);rt.session.write('f','media-files',[photo.local_path]);
  finish();await pending;
  assert.deepEqual(p.local(),[photo]);assert.deepEqual(removed,[]);
});

for(const name of ['intake','intake-confirm']){
  test(name+' reports an original download failure and supports retry without replacing existing errors',async()=>{
    const {p}=harness(name),messages=[],opened=[];
    const event={currentTarget:{dataset:{asset:'asset'}}};
    wx.showToast=o=>messages.push(o.title);
    wx.downloadFile=o=>o.fail({errMsg:'offline'});
    wx.previewImage=o=>opened.push(o.current);
    p.data.error='提交结果尚待核实';
    await p.preview(event);
    assert.equal(messages.length,1);assert.match(messages[0],/原图.*重试/);
    assert.equal(p.data.error,'提交结果尚待核实');
    wx.downloadFile=o=>o.success({tempFilePath:'/original',statusCode:200});
    await p.preview(event);
    assert.deepEqual(opened,['/original']);assert.equal(messages.length,1);
  });

  test(name+' handles lost edit access and suppresses feedback from a hidden preview',async()=>{
    const {p,rt}=harness(name),messages=[];
    const event={currentTarget:{dataset:{asset:'asset'}}};
    wx.showToast=o=>messages.push(o.title);
    let finish;
    wx.downloadFile=o=>{finish=o.fail;};
    const request=p.preview(event);
    p.onHide();finish({errMsg:'offline'});await request;
    p._visible=true;
    wx.downloadFile=o=>o.success({statusCode:403});
    rt.api.request=async()=>[{user_id:'u',role:'viewer',status:'active'}];
    await p.preview(event);
    assert.equal(p.data.writable,false);assert.equal(p.data.ready,false);
    assert.match(p.data.error,/权限/);assert.deepEqual(messages,[]);
  });
}

test('intake reports native preview failures for both local files and downloaded originals',async()=>{
  const {p}=harness('intake'),messages=[];
  wx.showToast=o=>messages.push(o.title);
  wx.downloadFile=o=>o.success({tempFilePath:'/original',statusCode:200});
  wx.previewImage=o=>o.fail?.({errMsg:'previewImage:fail'});
  await p.preview({currentTarget:{dataset:{path:'/local'}}});
  await p.preview({currentTarget:{dataset:{asset:'a'}}});
  assert.equal(messages.length,2);assert.ok(messages.every(message=>/原图.*重试/.test(message)));
});

const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function bulkHarness(){
  const {p,rt}=harness('wardrobe');
  rt.api.request=require('../services/api').createApi(wx,rt.session,rt.context).request;
  const posts=[],lookups=[];
  let garment={id:'g',name:'外套',owners:[],state:'ready',version:1};
  wx.request=o=>{
    const path=new URL(o.url).pathname;
    if(path.endsWith('/garments/bulk'))return posts.push(o);
    if(path.includes('/wardrobe-operations/'))return lookups.push(o);
    const data=path.endsWith('/members')?[{user_id:'u',role:'editor',status:'active'}]:
      path.endsWith('/children')?[{id:'a',nickname:'豆豆'}]:
      path.endsWith('/garments')?{items:[garment],total:1}:[];
    o.success({statusCode:200,data});
  };
  const submit=state=>{
    p.toggleBulk();p.setSelection(['g']);
    p.openBulk({currentTarget:{dataset:{action:'state'}}});
    p.state({currentTarget:{dataset:{key:state}}});
    return p.applyBulk();
  };
  const receipt=post=>{
    garment={...garment,version:post.data.items[0].expected_version+1,state:post.data.state};
    return {operation_id:post.data.operation_id,status:'completed',results:[{id:'g',status:'success',garment}]};
  };
  const resume=async()=>{p.onHide();p.onShow();await tick();assert.equal(p.data.pendingOperation,true);};
  p.onShow();await tick();
  assert.equal(p.data.ready,true);
  return {p,rt,posts,lookups,submit,receipt,resume};
}

test('a bulk receipt delivered after return from background updates the current wardrobe without a dead query button',async()=>{
  const {p,rt,posts,lookups,submit,receipt,resume}=await bulkHarness();
  const sending=submit('washing');
  await resume();
  posts[0].success({statusCode:200,data:receipt(posts[0])});
  await sending;await tick();
  assert.equal(rt.session.read('f','wardrobe-pending'),undefined);
  assert.equal(p.data.pendingOperation,false);
  assert.equal(p.data.bulkResult.operation_id,posts[0].data.operation_id);
  assert.equal(p.data.items[0].state,'washing');
  assert.equal(lookups.length,0);
});

for(const late of ['success','rejected'])test('late bulk POST '+late+' cannot erase a newer timed-out operation',async()=>{
  const {p,rt,posts,lookups,submit,receipt,resume}=await bulkHarness();
  const sending=submit('washing');
  await resume();
  const recovering=p.queryBulk(),first=receipt(posts[0]);
  lookups[0].success({statusCode:200,data:first});await recovering;await tick();
  const newer=submit('ready');
  assert.equal(posts.length,2);
  if(late==='success')posts[0].success({statusCode:200,data:first});
  else posts[0].success({statusCode:409,data:{error:{code:'VERSION_CONFLICT'}}});
  await sending;
  posts[1].fail({});await newer;
  assert.equal(p.data.pendingOperation,true);
  assert.deepEqual(rt.session.read('f','wardrobe-pending'),posts[1].data);
  const lookup=p.queryBulk();
  assert.ok(lookups[1].url.endsWith('/wardrobe-operations/'+posts[1].data.operation_id));
  lookups[1].success({statusCode:200,data:receipt(posts[1])});await lookup;
  assert.equal(p.data.bulkResult.operation_id,posts[1].data.operation_id);
  assert.equal(posts.length,2);
});

for(const method of ['queryBulk','resolveBulk'])test('late '+method+' cannot replace a newer completed bulk operation',async()=>{
  const {p,rt,posts,lookups,submit,receipt,resume}=await bulkHarness();
  const sending=submit('washing');
  posts[0].fail({});await sending;
  p.closeBulk();
  const old=p[method]();
  await resume();
  const retry=p.queryBulk(),first=receipt(posts[0]);
  lookups[1].success({statusCode:200,data:first});await retry;await tick();
  const newer=submit('ready');
  posts[1].success({statusCode:200,data:receipt(posts[1])});await newer;await tick();
  lookups[0].success({statusCode:200,data:first});await old;
  assert.equal(rt.session.read('f','wardrobe-result').operation_id,posts[1].data.operation_id);
  assert.equal(p.data.bulkResult.operation_id,posts[1].data.operation_id);
});

test('a bulk response with another operation id leaves the original request available to verify',async()=>{
  const {p,rt,posts,submit,receipt}=await bulkHarness();
  const sending=submit('washing');
  posts[0].success({statusCode:200,data:{...receipt(posts[0]),operation_id:'different'}});
  await sending;
  assert.equal(p.data.pendingOperation,true);
  assert.deepEqual(rt.session.read('f','wardrobe-pending'),posts[0].data);
  assert.equal(rt.session.read('f','wardrobe-result'),undefined);
});

for(const method of ['queryBulk','resolveBulk'])test(method+' consumes a matching receipt that arrived after a different page loaded',async()=>{
  const {p,posts,lookups,submit,receipt}=await bulkHarness();
  const sending=submit('washing');
  p.onUnload();
  const next={...p,data:structuredClone(p.data)};
  next.onShow();await tick();
  assert.equal(next.data.pendingOperation,true);
  posts[0].success({statusCode:200,data:receipt(posts[0])});await sending;
  await next[method]();
  assert.equal(next.data.pendingOperation,false);assert.equal(next.data.error,'');
  assert.equal(next.data.bulkResult.operation_id,posts[0].data.operation_id);
  assert.equal(lookups.length,0);
});

for(const outcome of ['offline','unknown'])test('a completed bulk POST supersedes an overlapping '+outcome+' receipt query',async()=>{
  const {p,posts,lookups,submit,receipt,resume}=await bulkHarness();
  const sending=submit('washing');
  await resume();
  const querying=p.queryBulk(),first=receipt(posts[0]);
  posts[0].success({statusCode:200,data:first});await sending;
  if(outcome==='offline')lookups[0].fail({});
  else lookups[0].success({statusCode:200,data:{operation_id:first.operation_id,status:'unknown'}});
  await querying;await tick();
  assert.equal(p.data.error,'');
  assert.equal(p.data.pendingOperation,false);
  assert.equal(p.data.bulkResult.operation_id,first.operation_id);
  assert.equal(p.data.items[0].state,'washing');
});

test('a server discard also removes its unconfirmed candidate count before refresh recovers',async()=>{
  const {p,rt,discard}=registeredPhoto();
  p.update({...p.data.batch,candidates:[{item_id:'i',id:'candidate'}]});
  assert.equal(p.data.candidateCount,1);
  rt.intake.get=async()=>{throw new Error('offline');};
  await discard();
  assert.equal(p.data.candidateCount,0);
});
