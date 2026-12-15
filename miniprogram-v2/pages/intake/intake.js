const {getRuntime}=require('../../services/runtime');const {definePage,navigate,confirmation}=require('../../services/page');const {workspace,bind,batchProgress}=require('../../services/b-page');
const PAGE_SIZE=12;
const statusLabel={local:'本机照片',uploading:'上传中',queued:'识别排队中',running:'识别中',succeeded:'待核对',failed:'识别未完成',uncertain:'识别结果待核实',manual:'可手填',uploadFailed:'上传未完成'};
Page(definePage({
 ...batchProgress,
 data:{progressError:'',defaultChildIndex:0,children:[],role:null,writable:false,batch:null,photos:[],visiblePhotos:[],photoPage:0,photoPages:1,manualDrafts:[],defaultChild:null,creating:false,photoCount:0,candidateCount:0,picking:false},
 onLoad(o){this.batchId=o.batch || null;this.entryChildId=o.child||null;this.entryMethod=['camera','album','manual'].includes(o.method)?o.method:null;},
 onShow(){this._visible=true;if(!bind(this))return;if(!this._choosing)this.reload();},
 onHide(){this._visible=false;this._imageToken=(this._imageToken||0)+1;this._load=(this._load||0)+1;this.stopProgress();},
 onUnload(){this.onHide();},
 local(){return getRuntime().session.read(this.familyId,'intake-local:'+this.batchId)||[];},
 store(photos){getRuntime().session.write(this.familyId,'intake-local:'+this.batchId,photos);},
 pruneDiscarded(items){
  const locals=this.local();
  const discarded=new Map(items.filter(i=>i.discarded && i.source!=='manual').map(i=>[i.client_id,i.id]));
  const removed=[],keep=[];
  for(const photo of locals){
   const id=discarded.get(photo.client_id);
   if(id && (!photo.item_id || photo.item_id===id))removed.push(photo);
   else keep.push(photo);
  }
  if(!removed.length)return locals;
  // Drop references before checking whether another batch needs the same saved file.
  this.store(keep);
  for(const photo of removed)getRuntime().media.discardLocal(this.familyId,photo);
  return keep;
 },
 update(batch){
  this._imageToken=(this._imageToken||0)+1;const prior=new Map(this.data.photos.map(p=>[p.item_id||p.client_id,p]));
  const items=batch.items||[],locals=this.pruneDiscarded(items),candidates=batch.candidates||[],photoItems=items.filter(i=>i.source!=='manual'&&!i.discarded);
  const byClient=new Map(items.map(i=>[i.client_id,i]));
  const localIds=new Set(locals.map(p=>p.client_id));
  let changed=false;
  const reconciled=locals.map(p=>{
   const item=byClient.get(p.client_id);
   if(!item || item.discarded || !item.asset_id)return p;
   if(p.asset_id===item.asset_id && !!p.discarded===!!item.discarded)return p;
   changed=true;
   return {...p,item_id:item.id,asset_id:item.asset_id,status:item.status,discarded:!!item.discarded,error:item.error||''};
  });
  if(changed)this.store(reconciled);
  const photos=reconciled.map(p=>{
   const item=byClient.get(p.client_id);
   const status=item?.asset_id?item.status:p.status;
   return {...p,...(item?{item_id:item.id,version:item.version}:{}),status,
    error:item?.asset_id?item.error:p.error,statusLabel:statusLabel[status]||'待核对'};
  });
  for(const item of photoItems)if(!localIds.has(item.client_id))photos.push({...item,item_id:item.id,statusLabel:statusLabel[item.status]||'待核对'});
  let next=photoItems.length;
  const visible=photos.filter(p=>!p.discarded).map(p=>{const number=photoItems.findIndex(i=>i.id===p.item_id);const photoNumber=number>=0?number+1:++next;const own=candidates.filter(c=>c.item_id===p.item_id&&!c.discarded);const old=prior.get(p.item_id||p.client_id);return {...p,...(old?.image && old.asset_id===p.asset_id?{image:old.image}:{}),photoNumber,sourceLabel:'照片 '+photoNumber,candidateCount:own.filter(c=>!c.confirmed_garment_id).length,multi:own.length>1};}).sort((a,b)=>a.photoNumber-b.photoNumber);
  const manualDrafts=items.filter(i=>i.source==='manual'&&!i.discarded&&!(i.candidates||[]).length&&!candidates.some(c=>c.item_id===i.id)).map(i=>({...i,item_id:i.id}));
  const photoPages=Math.max(1,Math.ceil(visible.length/PAGE_SIZE)),photoPage=Math.min(this.data.photoPage,photoPages-1);
  this.setData({batch,photos:visible,visiblePhotos:visible.slice(photoPage*PAGE_SIZE,(photoPage+1)*PAGE_SIZE),photoPage,photoPages,manualDrafts,photoCount:visible.length,candidateCount:candidates.filter(c=>!c.discarded&&!c.confirmed_garment_id).length});
 },
 reload(){this.stopProgress();this._readFailures=0;this.setData({ready:false,progressError:''});return this.run(async valid=>{const env=await workspace(this,valid,{edit:true});if(!env)return;let batch=null;if(this.batchId)batch=await env.rt.intake.get(env.f,this.batchId);if(!valid())return;const requested=this.entryChildId && env.children.some(c=>c.id===this.entryChildId)?this.entryChildId:env.rt.session.read(env.f,'child');const child=env.children.find(c=>c.id===(batch?batch.default_child_id:requested))||(!batch?env.children[0]:null);this.setData({defaultChild:child,defaultChildIndex:Math.max(0,env.children.indexOf(child)),ready:true});if(batch){this.update(batch);this.pump();this.schedule();this.images(valid);}}).then(()=>this.startEntry());},
 startEntry(){if(this._entryStarted || this.batchId || !this.entryMethod || !this.data.ready || !this.data.writable)return;this._entryStarted=true;if(this.entryMethod==='manual')return this.manual({currentTarget:{dataset:{}}});return this[this.entryMethod]();},
 defaultChild(e){if(this.batchId || this._creating)return;const defaultChildIndex=Number(e.detail.value),child=this.data.children[defaultChildIndex];if(child)this.setData({defaultChild:child,defaultChildIndex});},
 async ensureBatch(){if(this.batchId)return this.batchId;if(!this.data.defaultChild)throw new Error('请先添加一个宝贝');if(!this._creating){this.setData({creating:true});this._creating=getRuntime().intake.create(this.familyId,this.data.defaultChild.id).then(batch=>{this.batchId=batch.id;if(this._visible!==false)this.setData({batch,defaultChild:this.data.children.find(c=>c.id===batch.default_child_id)||null});return batch.id;}).finally(()=>{this._creating=null;if(this._visible!==false)this.setData({creating:false});});}return this._creating;},
 camera(){return this.pick('camera');},album(){return this.pick('album');},
 async pick(source){if(!this.data.ready || !this.data.writable || this._choosing)return;const rt=getRuntime(),generation=rt.session.generation();this._choosing=true;this.setData({picking:true,error:''});try{await this.ensureBatch();const photos=await rt.media.choose(this.familyId,source);if(generation!==rt.session.generation() || !rt.session.canEdit(this.familyId))return;this.store([...this.local(),...photos]);if(this._visible!==false)this.update(this.data.batch);this.pump();}catch(e){if(generation===rt.session.generation() && e.code!=='STALE' && !(e.errMsg||'').includes('cancel'))this.setData({error:e.message || '照片未能添加，请重试'});}finally{this._choosing=false;if(generation===rt.session.generation() && this._visible!==false)this.setData({picking:false});}},
 async pump(){if(this._uploading || !this.batchId)return;const queue=this.local().filter(p=>!p.asset_id && p.status!=='uploadFailed' && !p.discarded);if(!queue.length)return;const rt=getRuntime(),generation=rt.session.generation(),ticket=rt.context.capture(),epoch=rt.session.capability(this.familyId).epoch;const owned=()=>generation===rt.session.generation() && rt.context.isCurrent(ticket) && rt.session.canEdit(this.familyId) && epoch===rt.session.capability(this.familyId).epoch;this._uploading=true;try{let index=0;const uploadOne=async()=>{while(index<queue.length && owned()){const photo=queue[index++];this.store(this.local().map(p=>p.client_id===photo.client_id?{...p,status:'uploading'}:p));try{const item=photo.item_id?{id:photo.item_id}:await rt.intake.item(this.familyId,this.batchId,{client_id:photo.client_id,source:photo.source});if(!owned())break;this.store(this.local().map(p=>p.client_id===photo.client_id?{...p,item_id:item.id}:p));const uploaded=await rt.media.upload(this.familyId,this.batchId,item.id,photo.local_path);if(!owned())break;this.store(this.local().map(p=>p.client_id===photo.client_id?{...p,item_id:item.id,asset_id:uploaded.asset_id,status:uploaded.status}:p));}catch(e){if(generation===rt.session.generation() && this._visible!==false && ['EDIT_ACCESS_REVOKED','FAMILY_ACCESS_REVOKED'].includes(e.code)){this.onEditRevoked();this.setData({writable:false,role:'viewer',error:e.message,accessRevoked:e.code==='FAMILY_ACCESS_REVOKED'});}if(!owned())break;this.store(this.local().map(p=>p.client_id===photo.client_id?{...p,status:'uploadFailed',error:e.message || '上传失败，可续传'}:p));}if(owned() && this._visible!==false)this.update(this.data.batch);}};await Promise.all([uploadOne(),uploadOne()]);}finally{this._uploading=false;if(owned() && this._visible!==false){await this.refresh();if(this.local().some(p=>!p.asset_id && p.status!=='uploadFailed' && !p.discarded))await this.pump();}}},
 changePhotoPage(e){if(!this.data.ready || !this.data.writable || this.data.busy)return;const photoPage=Math.max(0,Math.min(this.data.photoPages-1,this.data.photoPage+Number(e.currentTarget.dataset.step)));if(!Number.isInteger(photoPage)||photoPage===this.data.photoPage)return;this._imageToken=(this._imageToken||0)+1;this.setData({photoPage,visiblePhotos:this.data.photos.slice(photoPage*PAGE_SIZE,(photoPage+1)*PAGE_SIZE)});return this.images(()=>true);},
 async images(valid){
  const rt=getRuntime(),generation=rt.session.generation(),ticket=rt.context.capture(),epoch=rt.session.capability(this.familyId).epoch,token=this._imageToken=(this._imageToken||0)+1;
  const current=()=>token===this._imageToken && this._visible!==false && valid() && generation===rt.session.generation() && rt.context.isCurrent(ticket) && epoch===rt.session.capability(this.familyId).epoch && rt.session.canEdit(this.familyId);
  for(const p of this.data.visiblePhotos){
   if(!current())return;if(p.local_path || p.image || !p.asset_id)continue;
   try{
    const image=await rt.media.image(this.familyId,p.asset_id,{draft:true,thumbnail:true});if(!current())return;
    const index=this.data.photos.findIndex(x=>x.item_id===p.item_id && x.asset_id===p.asset_id),visibleIndex=this.data.visiblePhotos.findIndex(x=>x.item_id===p.item_id && x.asset_id===p.asset_id);
    if(index>=0 && visibleIndex>=0)this.setData({['photos['+index+'].image']:image,['visiblePhotos['+visibleIndex+'].image']:image});
   }catch(e){if(this.handleAccessError(e,generation))return;if(current() && ['EDIT_ACCESS_REVOKED','FAMILY_ACCESS_REVOKED'].includes(e.code)){this.onEditRevoked();this.setData({writable:false,role:'viewer',error:e.message,accessRevoked:e.code==='FAMILY_ACCESS_REVOKED'});return;}if(!current())return;}
  }
 },
 retry(e){if(!this.data.writable)return;const photo=this.data.photos.find(p=>p.client_id===e.currentTarget.dataset.client);if(photo && !photo.asset_id){this.store(this.local().map(p=>p.client_id===photo.client_id?{...p,status:'local',error:''}:p));this.pump();return;}const id=e.currentTarget.dataset.id;if(id)return this.run(async valid=>{await getRuntime().intake.retry(this.familyId,this.batchId,id);if(valid())this.refresh();},true);},
 manual(e){if(!this.data.writable)return;return this.run(async valid=>{await this.ensureBatch();let itemId=e.currentTarget.dataset.id;if(!itemId){const rt=getRuntime(),key=rt.session.mutationKey(this.familyId,'manual-item:'+this.batchId,{source:'manual'});const item=await rt.intake.item(this.familyId,this.batchId,{client_id:key,source:'manual'});itemId=item.id;rt.session.completeMutation(this.familyId,'manual-item:'+this.batchId);}if(valid())navigate('garment-edit','?batch='+encodeURIComponent(this.batchId)+'&item='+encodeURIComponent(itemId));},true);},
 confirm(){if(this.data.writable && this.batchId)navigate('intake-confirm','?batch='+encodeURIComponent(this.batchId));},
 async discardLocal(e){
  if(!this.data.writable || this.data.busy)return;
  const client=e.currentTarget.dataset.client;
  const canRemove=p=>p.client_id===client && !p.item_id && !p.asset_id && p.status==='uploadFailed';
  if(!this.local().some(canRemove) || !await confirmation('放弃本机照片','这张照片尚未上传。放弃后，将从本批待上传列表移除。'))return;
  if(this._visible===false || !getRuntime().session.canEdit(this.familyId))return;
  const photos=this.local(),photo=photos.find(canRemove);
  if(!photo)return;
  this.store(photos.filter(p=>!canRemove(p)));
  getRuntime().media.discardLocal(this.familyId,photo);
  this.update(this.data.batch);
 },
 async discard(e){
  if(!this.data.writable || this.data.busy)return;
  const id=e.currentTarget.dataset.id;
  const photo=this.data.photos.find(p=>p.item_id===id)||this.data.manualDrafts.find(p=>p.item_id===id);
  if(!photo || !await confirmation(photo.source==='manual'?'放弃这次手动补充':'放弃这张照片','对应的未入库候选会停止处理，已经入库的衣物会保留。'))return;
  return this.run(async valid=>{
   const rt=getRuntime(),generation=rt.session.generation(),batchId=this.batchId;
   const item=await rt.intake.discardItem(this.familyId,batchId,id,photo.version);
   if(generation!==rt.session.generation() || this.batchId!==batchId || !rt.session.canEdit(this.familyId))return;
   // The server may have confirmed the discard just as the user left the page.
   if(!valid()){this.pruneDiscarded([item]);return;}
   const batch=this.data.batch;
   const items=batch.items.map(i=>i.id===id?item:i);
   const candidates=(batch.candidates||[]).filter(c=>c.item_id!==id).concat(item.candidates||[]);
   this.update({...batch,items,candidates});
   await this.refresh();
  },true);
 },
 onEditRevoked(){this.stopProgress();this._imageToken=(this._imageToken||0)+1;this.setData({batch:null,photos:[],visiblePhotos:[],photoPage:0,photoPages:1,manualDrafts:[],candidateCount:0,photoCount:0,ready:false});},back(){wx.navigateBack();}
}));
