const {getRuntime}=require('../../services/runtime');const {definePage,navigate,confirmation}=require('../../services/page');const {workspace,bind,batchProgress}=require('../../services/b-page');const forms=require('../../services/garment-forms');
const PAGE_SIZE=12;
function unknownFitCount(candidates){return candidates.filter(c=>(c.owners||[]).some(o=>o.fit==='unknown')).length;}
Page(definePage({
 ...batchProgress,
 data:{progressError:'',role:null,writable:false,batch:null,children:[],candidates:[],visibleCandidates:[],candidatePage:0,candidatePages:1,selectedCount:0,unknownFitCount:0,result:null,resultRows:[],resultMode:false,defaultChildLabel:'',remainingCandidates:0,processingPhotos:0,attentionPhotos:0,unfinishedManualCount:0,hasRemaining:false,bulkSheet:false,bulkChildIndex:-1,bulkFitIndex:-1,fitOptions:forms.fits,unknownResult:false,undoCount:0},
 onLoad(o){this.batchId=o.batch;},onShow(){this._visible=true;if(bind(this))this.reload();},
 onHide(){this._visible=false;this._imageToken=(this._imageToken||0)+1;this._load=(this._load||0)+1;this._reviewToken=null;this.stopProgress();},onUnload(){this.onHide();},
 update(batch){
  this._imageToken=(this._imageToken||0)+1;const prior=new Map(this.data.candidates.map(c=>[c.id,c]));
  const rt=getRuntime(),choices=rt.session.read(this.familyId,'duplicate-choices:'+this.batchId)||{},items=batch.items||[],photoItems=items.filter(i=>i.source!=='manual'&&!i.discarded),active=(batch.candidates||[]).filter(c=>!c.discarded);
  const candidates=active.map(c=>{const photoIndex=photoItems.findIndex(i=>i.id===c.item_id),siblings=active.filter(x=>x.item_id===c.item_id),source=photoIndex>=0?'照片 '+(photoIndex+1):'手动补充';const old=prior.get(c.id);return {...forms.display(c),...(old?.image && old.asset_id===c.asset_id?{image:old.image}:{}),sourceLabel:source+(siblings.length>1?' · 候选 '+(siblings.findIndex(x=>x.id===c.id)+1)+' / '+siblings.length:''),decision:choices[c.id]||null,duplicates:(c.duplicate_garments||[]).map(forms.display)};});
  const pending=candidates.filter(c=>!c.confirmed_garment_id),processing=photoItems.filter(i=>['queued','running'].includes(i.status)),attention=photoItems.filter(i=>['failed','uncertain','manual'].includes(i.status)&&!active.some(c=>c.item_id===i.id)),unfinishedManualCount=items.filter(i=>i.source==='manual'&&!i.discarded&&!(i.candidates||[]).length&&!(batch.candidates||[]).some(c=>c.item_id===i.id)).length;
  const unknownResult=!!rt.session.read(this.familyId,'intake-operation:'+this.batchId),result=this.data.result||rt.session.read(this.familyId,'intake-result:'+this.batchId)||null;
  const resultRows=(result?.results||[]).map(r=>{const candidate=candidates.find(c=>c.id===r.candidate_id),garment=forms.display(r.garment||candidate||{});return {...r,...garment,candidate_id:r.candidate_id,name:garment.name||'待核对单品',kindLabel:r.kind==='existing'?'使用已有':'新入库',errorMessage:r.error?.message||'该项未完成，请重新核对'};});
  const defaultChild=this.data.children.find(c=>c.id===batch.default_child_id);
  const candidatePages=Math.max(1,Math.ceil(pending.length/PAGE_SIZE)),candidatePage=Math.min(this.data.candidatePage,candidatePages-1);
  this.setData({batch,candidates,visibleCandidates:pending.slice(candidatePage*PAGE_SIZE,(candidatePage+1)*PAGE_SIZE),candidatePage,candidatePages,selectedCount:forms.selectedCandidates(candidates).length,unknownFitCount:unknownFitCount(pending),defaultChildLabel:defaultChild?.nickname||'原默认宝贝',remainingCandidates:pending.filter(c=>!c.selected).length,processingPhotos:processing.length,attentionPhotos:attention.length,unfinishedManualCount,hasRemaining:!!(pending.length||processing.length||attention.length||unfinishedManualCount),result,resultRows,resultMode:!!result&&!unknownResult&&this._showResult!==false,unknownResult,undoCount:(rt.session.read(this.familyId,'bulk-owners-undo:'+this.batchId)||[]).length});
 },
 reload(){this.stopProgress();this._readFailures=0;this.setData({ready:false,progressError:''});return this.run(async valid=>{const env=await workspace(this,valid,{edit:true});if(!env)return;const batch=await env.rt.intake.get(env.f,this.batchId);if(!valid())return;this.update(batch);this.setData({ready:true});this.images(valid);this.schedule();});},
 changeCandidatePage(e){if(!this.data.ready || !this.data.writable || this.data.busy)return;const candidatePage=Math.max(0,Math.min(this.data.candidatePages-1,this.data.candidatePage+Number(e.currentTarget.dataset.step)));if(!Number.isInteger(candidatePage)||candidatePage===this.data.candidatePage)return;this._imageToken=(this._imageToken||0)+1;const pending=this.data.candidates.filter(c=>!c.confirmed_garment_id);this.setData({candidatePage,visibleCandidates:pending.slice(candidatePage*PAGE_SIZE,(candidatePage+1)*PAGE_SIZE)});return this.images(()=>true);},
 async images(valid){
  const rt=getRuntime(),generation=rt.session.generation(),ticket=rt.context.capture(),epoch=rt.session.capability(this.familyId).epoch,token=this._imageToken=(this._imageToken||0)+1;
  const current=()=>token===this._imageToken && this._visible!==false && valid() && generation===rt.session.generation() && rt.context.isCurrent(ticket) && epoch===rt.session.capability(this.familyId).epoch && rt.session.canEdit(this.familyId);
  for(const c of this.data.visibleCandidates){
   if(!current())return;if(c.image || !c.asset_id)continue;
   try{
    const image=await rt.media.image(this.familyId,c.asset_id,{draft:true,thumbnail:true});if(!current())return;
    const index=this.data.candidates.findIndex(x=>x.id===c.id && x.asset_id===c.asset_id),visibleIndex=this.data.visibleCandidates.findIndex(x=>x.id===c.id && x.asset_id===c.asset_id);
    if(index>=0 && visibleIndex>=0)this.setData({['candidates['+index+'].image']:image,['visibleCandidates['+visibleIndex+'].image']:image});
   }catch(e){if(this.handleAccessError(e,generation))return;if(current() && ['EDIT_ACCESS_REVOKED','FAMILY_ACCESS_REVOKED'].includes(e.code)){this.onEditRevoked();this.setData({writable:false,role:'viewer',error:e.message,accessRevoked:e.code==='FAMILY_ACCESS_REVOKED'});return;}if(!current())return;}
  }
 },
 changeDraft(work){
  if(!this.data.writable || this.data.progressError || this.data.unknownResult)return;
  return this.run(async valid=>{
   this.stopProgress();
   try{await work(valid);}
   finally{
    // Wait for server versions even after a partially successful bulk edit.
    if(valid() && getRuntime().session.canEdit(this.familyId))await this.refresh();
   }
  },true);
 },
 select(e){
  const ids=new Set(e.detail.value),candidates=this.data.visibleCandidates.slice();
  return this.changeDraft(async valid=>{
   for(const c of candidates){
    if(!valid())return;
    if(c.confirmed_garment_id || c.selected===ids.has(c.id))continue;
    await getRuntime().intake.candidate(this.familyId,this.batchId,{expected_version:c.version,selected:ids.has(c.id)},c.id);
   }
  });
 },
 review(e){
  const id=e.currentTarget.dataset.id,candidate=this.data.candidates.find(c=>c.id===id);
  if(!this.data.ready || !this.data.writable || this.data.busy || this._reviewToken || !candidate || candidate.confirmed_garment_id || candidate.discarded)return;
  const rt=getRuntime(),generation=rt.session.generation(),ticket=rt.context.capture(),epoch=rt.session.capability(this.familyId).epoch,load=this._load||0,token={};this._reviewToken=token;
  wx.showActionSheet({itemList:['核对资料','归属与合身','明确放弃这个候选'],success:result=>{
   if(this._reviewToken!==token)return;this._reviewToken=null;
   const current=this.data.candidates.find(c=>c.id===id);
   if(this._visible===false || load!==(this._load||0) || generation!==rt.session.generation() || !rt.context.isCurrent(ticket) || epoch!==rt.session.capability(this.familyId).epoch || !rt.session.canEdit(this.familyId) || !this.data.writable || this.data.busy || !current || current.confirmed_garment_id || current.discarded)return;
   const action=['edit','owners','discard'][result.tapIndex];if(action)return this[action]({currentTarget:{dataset:{id}}});
  },fail:()=>{if(this._reviewToken===token)this._reviewToken=null;}});
 },
 edit(e){if(this.data.writable)navigate('garment-edit','?batch='+encodeURIComponent(this.batchId)+'&id='+encodeURIComponent(e.currentTarget.dataset.id));},
 owners(e){if(this.data.writable)navigate('garment-owners','?batch='+encodeURIComponent(this.batchId)+'&id='+encodeURIComponent(e.currentTarget.dataset.id));},
 preview(e){const asset=e.currentTarget.dataset.asset;if(asset)return this.run(()=>getRuntime().media.preview(this.familyId,asset,{draft:true}),false,{background:true});},
 decision(e){const {id,action,garment}=e.currentTarget.dataset;const choices=getRuntime().session.read(this.familyId,'duplicate-choices:'+this.batchId)||{};choices[id]={action,existing_garment_id:garment||null};getRuntime().session.write(this.familyId,'duplicate-choices:'+this.batchId,choices);this.update(this.data.batch);this.images(()=>true);},
 reviewExisting(e){navigate('garment-owners','?id='+encodeURIComponent(e.currentTarget.dataset.garment)+'&mode='+ (e.currentTarget.dataset.archived?'restore':'sharing'));},
 entries(){return forms.selectedCandidates(this.data.candidates).map(c=>{if(!c.category)throw new Error('请核对每件衣物的类别');if(c.duplicates.length && !c.decision)throw new Error('请先核对同图已有衣物：使用已有或另一件同款');const decision=c.decision||{action:'new'};const old=c.duplicates.find(g=>g.id===decision.existing_garment_id);return {candidate_id:c.id,expected_version:c.version,...decision,...(old?{expected_garment_version:old.version}:{})};});},
 errorState(e){return e.code==='RESULT_UNKNOWN'?{unknownResult:true,resultMode:false}:{};},
 showResult(result){this._showResult=true;this.setData({result,unknownResult:false});if(this.data.batch)this.update(this.data.batch);},
 continueProcessing(){this._showResult=false;this.setData({resultMode:false});},
 async save(){
  if(!this.data.writable || this.data.busy || this._confirming)return;
  const rt=getRuntime();
  if(this.data.unknownResult || rt.session.read(this.familyId,'intake-operation:'+this.batchId))return this.query();
  if(this.data.progressError)return;
  const selected=forms.selectedCandidates(this.data.candidates);
  if(!selected.length || selected.length>100)return;
  const unknown=unknownFitCount(selected),content=unknown?'本次选中的衣物按所列宝贝归属入库，其中 '+unknown+' 件合身待确认，会保留该状态，不用于搭配；确认合身后可用于推荐。已调整的例外会保留。':'本次选中的衣物按所列宝贝归属入库，默认合身、可穿；已调整的例外会保留。';
  let entries;
  try{entries=this.entries();}
  catch(e){this.setData({error:e.message});return;}
  const load=this._load,epoch=rt.session.capability(this.familyId).epoch;
  this._confirming=true;
  try{if(!await confirmation('确认放入衣橱 · '+entries.length+' 件',content))return;}
  finally{this._confirming=false;}
  if(this._visible===false || load!==this._load || epoch!==rt.session.capability(this.familyId).epoch ||
     !rt.session.canEdit(this.familyId) || this.data.progressError)return;
  return this.run(async valid=>{
   if(JSON.stringify(entries)!==JSON.stringify(this.entries()))throw new Error('待确认衣物有变化，请重新核对选中的衣物。');
   try{
    const result=await rt.intake.confirm(this.familyId,this.batchId,entries);
    if(valid()){this.showResult(result);await this.refresh();}
   }catch(e){
    if(valid() && rt.session.read(this.familyId,'intake-operation:'+this.batchId))this.setData({unknownResult:true,resultMode:false});
    throw e;
   }
  },true);
 },
 query(){if(!this.data.writable)return;return this.run(async valid=>{const result=await getRuntime().intake.query(this.familyId,this.batchId);if(valid()){this.showResult(result);await this.refresh();}},true);},
 resolve(){if(!this.data.writable)return;return this.run(async valid=>{const result=await getRuntime().intake.resolve(this.familyId,this.batchId);if(valid()){this.showResult(result);await this.refresh();}},true);},
 retryFailed(){if(!this.data.writable)return;return this.run(async valid=>{const result=await getRuntime().intake.retryFailed(this.familyId,this.batchId,this.entries());if(valid()){this.showResult(result);await this.refresh();}},true);},
 openBulk(){if(this.data.selectedCount)this.setData({bulkSheet:true,bulkChildIndex:-1,bulkFitIndex:-1});},closeBulk(){if(!this.data.busy)this.setData({bulkSheet:false});},noop(){},
 bulkChild(e){this.setData({bulkChildIndex:Number(e.detail.value),bulkFitIndex:-1});},bulkFit(e){this.setData({bulkFitIndex:Number(e.detail.value)});},
 bulkOwners(){if(!this.data.writable || this.data.bulkChildIndex<0 || this.data.bulkFitIndex<0)return;return this.changeDraft(async valid=>{const child=this.data.children[this.data.bulkChildIndex],fit=forms.fits[this.data.bulkFitIndex].key,changed=forms.bulkOwners(this.data.candidates,child.id,fit);const undo=[];getRuntime().session.write(this.familyId,'bulk-owners-undo:'+this.batchId,undo);for(const c of changed){if(!valid())break;const old=this.data.candidates.find(o=>o.id===c.id);if(JSON.stringify(old.owners)===JSON.stringify(c.owners))continue;const updated=await getRuntime().intake.candidate(this.familyId,this.batchId,{expected_version:c.version,owners:c.owners,ownership_exception:false},c.id);undo.push({id:c.id,expected_version:updated.version,owners:old.owners.map(o=>({child_id:o.child_id,fit:o.fit})),ownership_exception:!!old.ownership_exception});getRuntime().session.write(this.familyId,'bulk-owners-undo:'+this.batchId,undo);if(valid())this.setData({undoCount:undo.length});}if(valid()){this.setData({bulkSheet:false});}});},
 undoBulk(){if(!this.data.writable)return;return this.changeDraft(async valid=>{const rt=getRuntime(),slot='bulk-owners-undo:'+this.batchId,undo=rt.session.read(this.familyId,slot)||[];for(const item of undo){if(!valid())break;await rt.intake.candidate(this.familyId,this.batchId,{expected_version:item.expected_version,owners:item.owners,ownership_exception:item.ownership_exception},item.id);const remaining=(rt.session.read(this.familyId,slot)||[]).filter(x=>x.id!==item.id);rt.session.write(this.familyId,slot,remaining);if(valid())this.setData({undoCount:remaining.length});}});},
 async discard(e){if(!this.data.writable || !await confirmation('放弃这个候选','未选候选会继续保留，只有明确放弃才停止处理。'))return;const c=this.data.candidates.find(x=>x.id===e.currentTarget.dataset.id);if(c)return this.changeDraft(async valid=>{await getRuntime().intake.candidate(this.familyId,this.batchId,{expected_version:c.version,discarded:true,selected:false},c.id);});},
 onEditRevoked(){this.stopProgress();this._imageToken=(this._imageToken||0)+1;this.setData({batch:null,candidates:[],visibleCandidates:[],candidatePage:0,candidatePages:1,result:null,resultRows:[],resultMode:false,selectedCount:0,unknownFitCount:0,ready:false,bulkSheet:false});},wardrobe(){wx.reLaunch({url:'/pages/wardrobe/wardrobe'});},back(){wx.navigateBack();}
}));
