const {getRuntime}=require('../../services/runtime');
const {definePage,navigate,selectChild}=require('../../services/page');
const {workspace,bind,loadImages}=require('../../services/b-page');
const forms=require('../../services/garment-forms');
const {ageLabel}=require('../../services/forms');
Page(definePage({
 data:{filterLabel:'',filtering:false,childIndex:0,bulkExpanded:false,role:null,writable:false,children:[],child:null,items:[],total:0,nextCursor:null,batches:[],pendingCandidates:0,pendingPhotos:0,pendingTitle:'继续未完成的录入',draftSheet:false,selectedItems:[],selectedSharedCount:0,selected:[],bulkMode:false,allSelected:false,targetState:'',bulkSheet:false,bulkAction:'state',bulkResult:null,pendingOperation:false,
 categories:[{key:'',label:'全部'},...forms.categories],categoryKey:'',states:[{key:'',label:'全部状态'},...forms.states],fits:[{key:'',label:'全部合身'},...forms.fits],sharedOptions:[{key:'',label:'全部使用'}, {key:'false',label:'独用'}, {key:'true',label:'共用'}],stateIndex:0,fitIndex:0,sharedIndex:0,stateOptions:forms.states,filterSheet:false,filterDraft:{stateIndex:0,fitIndex:0,sharedIndex:0},hasFilters:false,emptyCloset:true,addSheet:false,addChildIndex:0},
 onShow(){this._visible=true;if(!bind(this))return;this.setData({selected:[],selectedItems:[],selectedSharedCount:0,bulkMode:false,bulkSheet:false,filterSheet:false,addSheet:false,draftSheet:false});this.reload();},
 reload(filtersOnly=false){
  if(filtersOnly===true && this.data.ready && this.data.child){
   this.setData({filtering:true,emptyCloset:false,items:[],nextCursor:null,total:0});
   return this.readWardrobe(this.data.child,true);
  }
  this._needDrafts=true;
  this.setData({ready:false,filtering:false});
  return this.run(async valid=>{
   const env=await workspace(this,valid);if(!env)return;
   const id=env.rt.session.read(env.f,'child');
   const child=env.children.find(c=>c.id===id)||env.children[0]||null;
   if(child && child.id!==id)selectChild(child.id);
   this.setData({
    child:child?{...child,ageLabel:ageLabel(child)}:null,
    childIndex:Math.max(0,env.children.indexOf(child))
   });
   this.syncPendingBulk();
   // Selecting a fallback child invalidates the outer request's context.
   return this.readWardrobe(child,false);
  });
 },
 readWardrobe(child,filtersOnly){
  return this.run(async valid=>{
   const rt=getRuntime(),f=this.familyId;
   try{
    const result=await rt.wardrobe.list(f,this.filters(child && child.id));
    if(!valid())return;
    this.setData({ready:true,filtering:false,items:result.items.map(forms.display),total:result.total,nextCursor:result.next_cursor});
   }catch(e){
    if(valid())this.setData({ready:false,filtering:false});
    throw e;
   }
   this.syncFilters();this.setSelection([]);this.loadImages(valid);
   if(this.data.emptyCloset || !this.data.writable)this.setData({bulkMode:false,bulkSheet:false});
   if(filtersOnly && !this._needDrafts)return;
   const receipt=rt.session.read(f,'wardrobe-result');
   this.setData({bulkResult:receipt?this.describeResult(receipt):null,bulkExpanded:false});
   if(!rt.session.canEdit(f)){this._needDrafts=false;this.setData({batches:[],pendingCandidates:0,pendingPhotos:0});return;}
   const batches=await rt.intake.list(f);
   if(!valid())return;
   this._needDrafts=false;
   const pendingCandidates=batches.reduce((n,b)=>n+(b.pending_candidates_count||0),0);
   const unknown=batches.filter(b=>b.pendingConfirmation).length;
   this.setData({
    batches:batches.map(batch=>({...batch,draftTitle:batch.pendingConfirmation?'入库结果待核实':batch.localCount?'待上传 · '+batch.localCount+' 张照片':batch.pending_candidates_count?'待确认 · '+batch.pending_candidates_count+' 件候选':batch.unresolved_items_count?'待完善 · '+batch.unresolved_items_count+' 件记录':'继续上次录入'})),
    pendingCandidates,pendingPhotos:batches.reduce((n,b)=>n+(b.unresolved_items_count||0),0),
    pendingTitle:unknown?unknown+' 批入库结果待核实':pendingCandidates?'待确认 · '+pendingCandidates+' 件候选':'继续未完成的录入'
   });
  });
 },
 filters(childId){return {child_id:childId,category:this.data.categoryKey,state:this.data.states[this.data.stateIndex].key,fit:this.data.fits[this.data.fitIndex].key,shared:this.data.sharedOptions[this.data.sharedIndex].key};},
 loadImages,
 more(){if(!this.data.nextCursor)return;return this.run(async valid=>{const result=await getRuntime().wardrobe.list(this.familyId,{...this.filters(this.data.child && this.data.child.id),cursor:this.data.nextCursor});if(!valid())return;const byId=new Map(this.data.items.map(g=>[g.id,g]));result.items.forEach(g=>byId.set(g.id,forms.display(g)));this.setData({items:[...byId.values()],nextCursor:result.next_cursor,total:result.total,allSelected:false});this.setSelection(this.data.selected);this.loadImages(valid);});},
 category(e){if(this.data.categoryKey===e.currentTarget.dataset.key)return;this.setData({categoryKey:e.currentTarget.dataset.key});this.syncFilters();this.setSelection([]);return this.reload(true);},
 filter(e){this.setData({[e.currentTarget.dataset.field]:Number(e.detail.value)});this.syncFilters();this.setSelection([]);return this.reload(true);},
 child(e){const child=this.data.children[Number(e.detail.value)];if(!child || child.id===this.data.child?.id)return;selectChild(child.id);this.setData({child:{...child,ageLabel:ageLabel(child)}});this.setSelection([]);this.reload();},
 emptyClosetFor(count){return !count && !(this.data.categoryKey || this.data.stateIndex || this.data.fitIndex || this.data.sharedIndex);},
 syncFilters(){
  const d=this.data;
  const active=[d.categories.find(c=>c.key===d.categoryKey),d.states[d.stateIndex],d.fits[d.fitIndex],d.sharedOptions[d.sharedIndex]].filter(item=>item?.key);
  this.setData({filterLabel:active.map(item=>item.label).join(' · '),hasFilters:!!active.length,emptyCloset:this.emptyClosetFor(d.total)});
 },
 openFilters(){this.setData({filterSheet:true,filterDraft:{stateIndex:this.data.stateIndex,fitIndex:this.data.fitIndex,sharedIndex:this.data.sharedIndex}});},
 closeFilters(){this.setData({filterSheet:false});},
 chooseFilter(e){const {field,index}=e.currentTarget.dataset;if(['stateIndex','fitIndex','sharedIndex'].includes(field))this.setData({filterDraft:{...this.data.filterDraft,[field]:Number(index)}});},
 resetFilterDraft(){this.setData({filterDraft:{stateIndex:0,fitIndex:0,sharedIndex:0}});},
 applyFilters(){this.setData({...this.data.filterDraft,filterSheet:false});this.syncFilters();this.setSelection([]);return this.reload(true);},
 clearFilters(){this.setData({categoryKey:'',stateIndex:0,fitIndex:0,sharedIndex:0,filterSheet:false});this.syncFilters();this.setSelection([]);return this.reload(true);},
 add(){if(this.data.ready && this.data.writable && this.data.child)this.setData({addSheet:true,addChildIndex:Math.max(0,this.data.children.findIndex(c=>c.id===this.data.child.id))});},
 closeAdd(){this.setData({addSheet:false});},
 addChildChoice(e){this.setData({addChildIndex:Number(e.detail.value)});},
 begin(e){if(!this.data.ready || !this.data.writable)return;const child=this.data.addSheet?this.data.children[this.data.addChildIndex]:this.data.child;const method=e.currentTarget.dataset.method;if(!child || !['camera','album','manual'].includes(method))return;this.setData({addSheet:false});navigate('intake','?child='+encodeURIComponent(child.id)+'&method='+method);},
 openDrafts(){if(!this.data.writable)return;if(this.data.batches.length===1)this.resume({currentTarget:{dataset:{id:this.data.batches[0].id}}});else this.setData({draftSheet:true});},
 closeDrafts(){this.setData({draftSheet:false});},
 resume(e){
  if(!this.data.writable)return;
  const id=e.currentTarget.dataset.id;
  const pending=getRuntime().session.read(this.familyId,'intake-operation:'+id);
  navigate(pending?'intake-confirm':'intake','?batch='+encodeURIComponent(id));
 },
 open(e){const id=e.currentTarget.dataset.id;if(this.data.bulkMode){if(this.data.writable)this.setSelection(this.data.selected.includes(id)?this.data.selected.filter(value=>value!==id):[...this.data.selected,id]);return;}navigate('garment-detail','?id='+encodeURIComponent(id));},
 removed(){this.setData({filterSheet:false});navigate('wardrobe-removed');},home(){wx.reLaunch({url:'/pages/home/home'});},calendar(){wx.reLaunch({url:'/pages/calendar/calendar'});},my(){wx.reLaunch({url:'/pages/my/my'});},
 toggleBulk(){if(!this.data.writable || this.data.pendingOperation)return;this.setData({bulkMode:!this.data.bulkMode});this.setSelection([]);},
 selectionChange(e){this.setSelection(e.detail.value);},
 setSelection(values){
  const ids=new Set(values);
  const selectedItems=this.data.items.filter(item=>ids.has(item.id));
  const selected=selectedItems.map(item=>item.id);
  this.setData({selected,selectedItems,
   selectedSharedCount:selectedItems.filter(g=>(g.owners||[]).length>1).length,
   allSelected:!!this.data.items.length && selected.length===this.data.items.length,
   items:this.data.items.map(g=>({...g,checked:ids.has(g.id)}))
  });
 },
 selectAll(){this.setSelection(this.data.allSelected?[]:this.data.items.map(g=>g.id));},
 state(e){this.setData({targetState:e.currentTarget.dataset.key});},
 openBulk(e){if(!this.data.writable || this.data.pendingOperation)return;this.setSelection(this.data.selected);if(!this.data.selected.length || this.data.selected.length>100)return;this.setData({bulkSheet:true,bulkAction:e.currentTarget.dataset.action,targetState:'',bulkResult:null});},
 closeBulk(){
  if(this.data.busy)return;
  this.setData({bulkSheet:false});
  if(this.data.pendingOperation){this.setData({bulkMode:false});this.setSelection([]);}
 },noop(){},
 toggleResult(){this.setData({bulkExpanded:!this.data.bulkExpanded});},
 describeResult(result){const names=getRuntime().session.read(this.familyId,'wardrobe-operation-names')||{};return {...result,failedCount:(result.results||[]).filter(r=>r.status==='failed').length,results:(result.results||[]).map(r=>({...r,name:r.garment?.name || r.name || this.data.items.find(g=>g.id===r.id)?.name || names[r.id] || '衣物 '+r.id}))};},
 showResult(result){const display=this.describeResult(result);getRuntime().session.write(this.familyId,'wardrobe-result',display);this.setData({bulkResult:display,bulkExpanded:!!display.failedCount});},
 syncPendingBulk(){
  this._pendingBulkId=getRuntime().session.read(this.familyId,'wardrobe-pending')?.operation_id;
  this.setData({pendingOperation:!!this._pendingBulkId});
 },
 async trackBulk(request,valid){
  const {session}=getRuntime(),generation=session.generation(),f=this.familyId;
  const id=session.read(f,'wardrobe-pending')?.operation_id;
  try{return await request;}
  finally{
   if(valid())this.syncPendingBulk();
   // onShow may have read the pending operation before the old request finished.
   else if(id && id===this._pendingBulkId && this._visible && !this.data.busy &&
     generation===session.generation() && session.read('_','family')===f && session.canEdit(f) &&
     !session.read(f,'wardrobe-pending'))this.reload();
  }
 },
 applyBulk(){
  if(!this.data.writable || this.data.busy || this.data.pendingOperation || this.data.selected.length>100 ||
    !this.data.selected.length || this.data.bulkAction==='state' && !this.data.targetState)return;
  return this.run(async valid=>{
   const rt=getRuntime(),targets=this.data.items.filter(g=>this.data.selected.includes(g.id));
   rt.session.write(this.familyId,'wardrobe-operation-names',Object.fromEntries(targets.map(g=>[g.id,g.name])));
   const items=targets.map(g=>({id:g.id,expected_version:g.version}));
   const result=await this.trackBulk(rt.wardrobe.bulk(this.familyId,this.data.bulkAction,items,this.data.targetState),valid);
   if(!valid())return;
   this.showResult(result);
   const failed=result.results.filter(r=>r.status==='failed' && !['FORBIDDEN','VERSION_CONFLICT','IDEMPOTENCY_CONFLICT'].includes(r.error && r.error.code)).map(r=>r.id);
   this.setSelection(failed);
   if(!failed.length){this.setData({bulkSheet:false,bulkMode:false});this.reload();}
  },true);
 },
 async refreshItems(valid){const rt=getRuntime(),generation=rt.session.generation(),readEpoch=this._readEpoch,filters=this.filters(this.data.child && this.data.child.id),query=JSON.stringify(filters);const current=()=>valid() && readEpoch===this._readEpoch && query===JSON.stringify(this.filters(this.data.child && this.data.child.id));try{const result=await rt.wardrobe.list(this.familyId,filters);if(current()){this.setData({items:result.items.map(forms.display),total:result.total,nextCursor:result.next_cursor});this.syncFilters();this.setSelection(this.data.selected);this.loadImages(current);}}catch(e){if(this.handleAccessError(e,generation))return;if(current())this.setData({error:'原操作已核实，当前衣橱暂未刷新，请重新读取。'});}},
 recoveredResult(result,valid){this.showResult(result);this.setData({pendingOperation:false,error:''});const failed=(result.results||[]).filter(r=>r.status==='failed' && !['FORBIDDEN','VERSION_CONFLICT','IDEMPOTENCY_CONFLICT'].includes(r.error && r.error.code)).map(r=>r.id);this.setSelection(failed);if(!failed.length)this.setData({bulkMode:false,bulkSheet:false});this.refreshItems(valid);},
 queryBulk(){if(!this.data.writable)return;return this.run(async valid=>{const result=await this.trackBulk(getRuntime().wardrobe.queryBulk(this.familyId,this._pendingBulkId),valid);if(valid())this.recoveredResult(result,valid);},true);},
 resolveBulk(){if(!this.data.writable)return;return this.run(async valid=>{const result=await this.trackBulk(getRuntime().wardrobe.resolveBulk(this.familyId,this._pendingBulkId),valid);if(valid())this.recoveredResult(result,valid);},true);},
 onEditRevoked(){this.setData({batches:[],selected:[],selectedItems:[],selectedSharedCount:0,bulkMode:false,bulkSheet:false,addSheet:false,draftSheet:false});},
 addChild(){if(this.data.writable)navigate('child-edit');}
}));
