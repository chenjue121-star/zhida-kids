const {forEachPhoto}=require('./photo-queue');
const {getRuntime}=require('./runtime');
const {membership,selectFamily,navigate}=require('./page');
async function workspace(page,valid,{edit=false}={}){
 const rt=getRuntime(),f=page.familyId || rt.session.read('_','family');
 if(!f){navigate('families');return null;}page.familyId=f;
 const info=await membership(f);if(!valid())return null;
 rt.session.capability(f,info.role);
 page.setData({role:info.role,writable:['admin','editor'].includes(info.role)});
 if(edit && !rt.session.canEdit(f))throw Object.assign(new Error('当前仅可查看衣橱，待确认草稿暂不可访问。'),{code:'EDIT_ACCESS_REVOKED',familyId:f});
 const children=await rt.api.request('/families/'+encodeURIComponent(f)+'/children');if(!valid())return null;
 rt.session.write(f,'children',children);
 page.setData({children});return {rt,f,children,role:info.role};
}
function bind(page){const rt=getRuntime();if(!rt.session.token()){wx.reLaunch({url:'/pages/login/login'});return false;}const fid=rt.session.read('_','family');if(!fid || page.familyId && page.familyId!==fid || page.owner && page.owner!==rt.session.user().id+':'+fid){navigate('families','',true);return false;}page.familyId=fid;page.owner=rt.session.user().id+':'+fid;selectFamily(fid);return true;}
// Both lists show thumbnails. Original files are loaded on the detail page.
async function loadImages(valid){
 const {media,session,context}=getRuntime();
 const generation=session.generation(),ticket=context.capture(),token={};
 this._imageRequest=token;
 const current=()=>this._imageRequest===token && this._visible!==false && valid() &&
   generation===session.generation() && context.isCurrent(ticket);
 await forEachPhoto(this.data.items,current,async(item,index)=>{
  if(!item.asset_id || item.image)return;
  const matches=()=>current() && item.id===this.data.items[index]?.id &&
    item.asset_id===this.data.items[index]?.asset_id;
  try{
   const image=await media.image(this.familyId,item.asset_id,{thumbnail:true});
   if(matches())this.setData({['items['+index+'].image']:image});
  }catch(e){
   if(this.handleAccessError(e,generation))return;
   if(matches())this.setData({['items['+index+'].imageError']:true});
  }
 });
}

// Poll reads only. A newer read, mutation, page exit or permission change
// invalidates previously scheduled work. Never repeat a write automatically.
const batchProgress={
 preview(e){
  const {asset,path}=e.currentTarget.dataset;
  if(!asset && !path)return;
  return this.run(async valid=>{
   const {session,media}=getRuntime();
   const fail=()=>{
    if(valid() && session.canEdit(this.familyId))wx.showToast({title:'原图加载失败，请重试',icon:'none'});
   };
   try{
    if(asset)await media.preview(this.familyId,asset,{draft:true,onFailure:fail});
    else wx.previewImage({current:path,urls:[path],fail});
   }catch(e){
    if(['EDIT_ACCESS_REVOKED','FAMILY_ACCESS_REVOKED','STALE'].includes(e.code))throw e;
    fail();
   }
  },false,{background:true});
 },
 stopProgress(){
  clearTimeout(this._timer);this._timer=null;
  this._progressEpoch=(this._progressEpoch||0)+1;
 },
 schedule(retry=false){
  clearTimeout(this._timer);this._timer=null;
  if(this._visible===false || !this.data.writable || !this.batchId)return;
  const pending=(this.data.batch?.items||[]).some(i=>!i.discarded && ['queued','running'].includes(i.status));
  if(!pending && !retry)return;
  const rt=getRuntime(),ticket=rt.context.capture(),generation=rt.session.generation();
  const epoch=rt.session.capability(this.familyId).epoch;
  this._timer=setTimeout(()=>{
   if(generation===rt.session.generation() && rt.context.isCurrent(ticket) &&
     epoch===rt.session.capability(this.familyId).epoch && rt.session.canEdit(this.familyId))this.refresh();
  },retry?Math.min(30000,2500*2**this._readFailures):2500);
 },
 refresh(){
  if(this._visible===false || !this.data.writable || !this.batchId)return;
  this.stopProgress();
  const epoch=this._progressEpoch,rt=getRuntime();
  return this.run(async valid=>{
   const current=()=>valid() && epoch===this._progressEpoch && rt.session.canEdit(this.familyId);
   let batch;
   try{batch=await rt.intake.get(this.familyId,this.batchId);}
   catch(e){
    if(['EDIT_ACCESS_REVOKED','FAMILY_ACCESS_REVOKED'].includes(e.code))throw e;
    if(!current() || e.code==='STALE')return;
    this._readFailures=(this._readFailures||0)+1;
    const retry=this._readFailures<=3 && (e.code==='NETWORK' || e.status>=500);
    this.setData({progressError:retry?'进度暂未更新，稍后会自动重试。':'进度暂未更新，请重新读取。'});
    if(retry)this.schedule(true);
    return;
   }
   if(!current())return;
   this._readFailures=0;
   this.setData({progressError:''});
   this.update(batch);this.images(current);this.schedule();
  },false,{background:true});
 }
};
module.exports={workspace,bind,loadImages,batchProgress};
