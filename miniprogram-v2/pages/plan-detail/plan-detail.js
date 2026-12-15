const {loadPieces}=require('../../services/photo-queue');
const {getRuntime}=require('../../services/runtime');
const {definePage,navigate,requireLogin,membership,selectChild,confirmation}=require('../../services/page');
const v=require('../../services/outfit-view');
const {planView,reasons,reuseChanges}=require('../../services/calendar-view');
const {styles}=require('../../services/forms');
const {newDraftId}=require('../../stores/outfit-context');
const copy=value=>JSON.parse(JSON.stringify(value));
Page(definePage({
 errorState(e){return {error:e.message || '操作失败，请重试',conflict:e.status===409,cancelPending:e.code==='RESULT_UNKNOWN' || this.data.cancelPending};},
 data:{plan:null,sourceView:null,ready:false,writable:false,role:null,childName:'',today:'',timezone:'',dateLabel:'',sceneLabel:'',preferenceLabel:'',imageMessage:'',cancelPending:false,feedbackOpen:false,feedbackSignal:'like',feedbackEvent:null,feedbackFrozen:false,feedbackStyles:[],feedbackMessage:'',reasonIndex:0,reasons,styleOptions:styles.map(s=>({...s,checked:false})),reuseOpen:false,reuseDate:'',reuseModeIndex:0,reuseModes:['家庭共同偏好','我的个人偏好'],reuseResult:null,reuseIssues:[],reuseChanged:false,reuseAcknowledged:false,reuseWeatherMessage:'',reuseWarnings:[],reuseMissing:[]},
 onLoad(o){this.id=o.id;this.familyId=getRuntime().session.read('_','family');},
 onShow(){this._visible=true;if(!requireLogin())return;const rt=getRuntime(),fid=rt.session.read('_','family'),identity=rt.session.user().id+':'+rt.session.generation()+':'+fid;if(this._identity!==identity){this._load=(this._load || 0)+1;this.clearPrivate();this._identity=identity;}if(!this.familyId)this.familyId=fid;if(!fid || this.familyId!==fid){this.clearPrivate();return navigate('calendar','',true);}return this.reload();},
 clearPrivate(){this._reuseRequest=(this._reuseRequest || 0)+1;this._imageRequest=(this._imageRequest || 0)+1;this._frozenFeedback=null;this.setData({ready:false,writable:false,plan:null,sourceView:null,childName:'',feedbackOpen:false,feedbackEvent:null,feedbackFrozen:false,feedbackMessage:'',reuseOpen:false,reuseResult:null,reuseIssues:[],reuseWarnings:[],reuseMissing:[],cancelPending:false,error:'',imageMessage:'',role:null});},
 reload(){
  if(!this.id)return;
  return this.run(async valid=>{
   const rt=getRuntime();
   this.setData({today:'',timezone:''});
   const [info,children]=await this.familyReads([membership(this.familyId),rt.api.request('/families/'+encodeURIComponent(this.familyId)+'/children')]);
   if(!valid())return;
   rt.session.capability(this.familyId,info.role);
   const plan=await rt.plans.detail(this.familyId,this.id);
   if(!valid())return;
   if(String(plan.family_id)!==String(this.familyId))throw new Error('方案不属于当前家庭');
   this.children=children;
   this.setData({role:info.role,writable:rt.session.canEdit(this.familyId),ready:true,imageMessage:'',cancelPending:!!rt.plans.pendingCancel(this.familyId,this.id)});
   this.applyPlan(plan);
   this.images();
   const context=await rt.plans.calendar(this.familyId,{start_date:plan.target_date,end_date:plan.target_date,child_id:plan.child_id,include_cancelled:true});
   if(valid())this.setData({today:context.today,timezone:context.timezone});
  });
 },
 applyPlan(plan){const present=planView(plan,this.children || []),subject=plan.preference_subject || {};this.setData({plan:copy(plan),sourceView:v.draftView({...present,draft_id:'snapshot:'+plan.id,revision:plan.version}),childName:present.childName,dateLabel:v.dateLabel(plan.target_date),sceneLabel:(v.scenes.find(s=>s.key===plan.scene) || v.scenes[0]).name,preferenceLabel:subject.mode==='family'?'家庭共同偏好':subject.mode==='current_member'?'选择时使用者的偏好':'选择时指定成员的偏好'});},
 canPrepare(){const rt=getRuntime();return !!(this.data.ready && this.data.writable && rt.session.canEdit(this.familyId) && this.data.plan && !this.data.cancelPending && !this.data.busy);},
 canChange(){return this.canPrepare() && this.data.plan.status!=='cancelled';},
 async images(){
  const rt=getRuntime(),p=this.data.sourceView;
  if(!p)return;
  const generation=rt.session.generation(),samePage=v.ticket(this,{draft:false});
  const request=this._imageRequest=(this._imageRequest||0)+1;
  const current=()=>samePage() && request===this._imageRequest && this.data.sourceView &&
    this.data.sourceView.id===p.id && this.data.sourceView.version===p.version;
  return loadPieces(this,'sourceView',current,rt.media,generation);
 },
 preview(e){
  const id=String(e.currentTarget.dataset.id),p=this.data.sourceView;
  const item=p && [...p.main_items,...p.backup.items].find(i=>v.itemId(i)===id);
  if(!item || !item.asset_id)return;
  // A photo request must not invalidate the family-date read used by reuse.
  return this.run(async valid=>{
   try{await getRuntime().media.preview(this.familyId,item.asset_id);}
   catch(e){
    if(valid() && e.code!=='STALE')this.setData({imageMessage:'暂时无法打开原图，请稍后再点一次。'});
    throw e;
   }
  },false,{background:true});
 },
 async editPlan(){if(!this.canChange())return;const rt=getRuntime(),plan=copy(this.data.plan),subject=plan.preference_subject || {},basis={scene:plan.scene,preference_mode:subject.mode || 'family',designated_member_id:subject.mode==='designated_member'?subject.membership_id:null};selectChild(plan.child_id);const d=rt.outfitStore.open(this.familyId,plan.child_id,plan.target_date,basis);if(d.dirty && !await confirmation('编辑原方案','目标日期有未保存的草稿。确认后从这套已选方案重新开始。'))return;return this.run(async valid=>{const ctx=await rt.outfits.context(this.familyId,{child_id:plan.child_id,target_date:plan.target_date,...basis,...v.location()});if(!valid())return;rt.session.capability(this.familyId,ctx.role);if(!rt.session.canEdit(this.familyId)){this.onEditRevoked();return;}const latest=(ctx.plans || []).find(p=>String(p.id)===String(plan.id));if(!latest || latest.version!==plan.version){this.setData({conflict:true,error:'家人已修改或撤销此方案，请重新读取后核对。'});return;}rt.outfitStore.beginEdit(latest);navigate('outfit-edit','?date='+encodeURIComponent(plan.target_date));},true);},
 async cancelPlan(){if(!this.canChange())return;if(!await confirmation('撤销这套方案','撤销后会释放主件和备用的使用安排，原方案快照仍可回看。'))return;if(!this.canChange())return;return this.run(async valid=>{try{const result=await getRuntime().plans.cancel(this.familyId,this.id,this.data.plan.version);if(valid())this.cancellationResult(result);}catch(e){if(valid() && e.code==='RESULT_UNKNOWN')this.setData({cancelPending:true});throw e;}},true);},
 cancellationResult(result){if(result && result.status==='completed'){if(result.plan){this.applyPlan(result.plan);this.images();this.setData({cancelPending:false,error:'',conflict:false});}else if(result.error && result.error.code==='NOT_EXECUTED')this.setData({cancelPending:false,error:'已核实原撤销没有执行。请重新读取方案后再操作。'});}},
 queryCancel(){return this.run(async valid=>{const result=await getRuntime().plans.queryCancel(this.familyId,this.id);if(valid())this.cancellationResult(result);});},
 resolveCancel(){if(!this.data.writable)return;return this.run(async valid=>{const result=await getRuntime().plans.resolveCancel(this.familyId,this.id);if(valid())this.cancellationResult(result);},true);},
 openReuse(){if(!this.canPrepare() || !this.data.today || this.data.loading)return;this._reuseDraftId=newDraftId();this.setData({reuseOpen:true,reuseDate:this.data.today,reuseModeIndex:0,reuseResult:null,reuseIssues:[],reuseChanged:false,reuseAcknowledged:false,reuseWarnings:[],reuseMissing:[],reuseWeatherMessage:''});},
 closeReuse(){if(this.data.busy)return;this._reuseRequest=(this._reuseRequest || 0)+1;this.setData({reuseOpen:false,reuseResult:null,reuseIssues:[],reuseAcknowledged:false});},
 reuseDate(e){this._reuseRequest=(this._reuseRequest || 0)+1;this.setData({reuseDate:e.detail.value,reuseResult:null,reuseAcknowledged:false});},
 reuseMode(e){this._reuseRequest=(this._reuseRequest || 0)+1;this.setData({reuseModeIndex:Number(e.detail.value),reuseResult:null,reuseAcknowledged:false});},
 reuseBody(){return {expected_source_version:this.data.plan.version,child_id:this.data.plan.child_id,target_date:this.data.reuseDate,scene:this.data.plan.scene || 'daily',draft_id:this._reuseDraftId,preference_mode:this.data.reuseModeIndex===1?'current_member':'family'};},
 stageReuse(result){const issues=reuseChanges(this.data.plan,result),weather=result.context.weather || {};this.setData({reuseResult:result,reuseIssues:issues,reuseChanged:issues.some(i=>i.changed),reuseWarnings:v.messages(result.review.warnings || []),reuseMissing:v.messages(result.review.missing || []),reuseWeatherMessage:weather.status==='known'?(weather.city || '')+' · '+weather.temp_min+'–'+weather.temp_max+'℃':'目标日天气未知，最终选定前需明确核对适宜性'});},
 prepareReuse(){if(!this.canPrepare() || !this.data.reuseOpen)return;const request=this._reuseRequest=(this._reuseRequest || 0)+1,body=this.reuseBody();return this.run(async valid=>{const result=await getRuntime().plans.reuse(this.familyId,this.id,body);if(!valid() || request!==this._reuseRequest || !this.data.reuseOpen)return;this.stageReuse(result);this.setData({reuseAcknowledged:false});},true);},
 acknowledgeReuse(e){this.setData({reuseAcknowledged:!!(e.detail.value && e.detail.value.length)});},
 async confirmReuse(){if(!this.canPrepare() || !this.data.reuseResult || this.data.reuseChanged && !this.data.reuseAcknowledged)return;const rt=getRuntime(),source=copy(this.data.plan),prior=this.data.reuseResult,body=this.reuseBody(),ack=this.data.reuseAcknowledged;selectChild(source.child_id);const draft=rt.outfitStore.open(this.familyId,source.child_id,body.target_date,{scene:body.scene,preference_mode:body.preference_mode});if(draft.dirty && !await confirmation('使用旧方案准备新搭配','目标日期有未保存草稿。确认后将从这套旧方案准备新草稿。'))return;const request=this._reuseRequest=(this._reuseRequest || 0)+1;return this.run(async valid=>{const fresh=await rt.plans.reuse(this.familyId,this.id,body);if(!valid() || request!==this._reuseRequest || !this.data.reuseOpen)return;const changed=JSON.stringify(reuseChanges(source,prior))!==JSON.stringify(reuseChanges(source,fresh));if(changed){this.stageReuse(fresh);this.setData({reuseAcknowledged:false,error:'衣物当前条件又有变化，请重新核对后继续。'});return;}rt.outfitStore.adoptReusedDraft(fresh,source,ack);this.setData({reuseOpen:false,reuseResult:null});navigate('outfit-review','?date='+encodeURIComponent(body.target_date));},true);},
 openFeedback(e){if(!this.canChange())return;if(this._frozenFeedback){const old=this._frozenFeedback;this.setData({feedbackOpen:true,feedbackSignal:old.signal,feedbackEvent:old.event_id,feedbackFrozen:true,feedbackStyles:old.styles,styleOptions:styles.map(s=>({...s,checked:old.styles.includes(s.key)})),reasonIndex:Math.max(0,reasons.findIndex(r=>r.key===old.reason))});return;}this._frozenFeedback=null;this.setData({feedbackOpen:true,feedbackSignal:e.currentTarget.dataset.signal==='dislike'?'dislike':'like',feedbackEvent:newDraftId(),feedbackFrozen:false,feedbackStyles:[],styleOptions:styles.map(s=>({...s,checked:false})),reasonIndex:0,feedbackMessage:''});},
 closeFeedback(){if(!this.data.busy)this.setData({feedbackOpen:false});},
 feedbackReason(e){if(!this.data.feedbackFrozen)this.setData({reasonIndex:Number(e.detail.value)});},
 feedbackStyles(e){if(!this.data.feedbackFrozen)this.setData({feedbackStyles:e.detail.value,styleOptions:styles.map(s=>({...s,checked:e.detail.value.includes(s.key)}))});},
 sendFeedback(){if(!this.data.ready || !this.data.writable || !getRuntime().session.canEdit(this.familyId) || !this.data.plan || this.data.plan.status==='cancelled' || this.data.cancelPending || !this.data.feedbackOpen)return;const p=this.data.plan;this._frozenFeedback=this._frozenFeedback || {event_id:this.data.feedbackEvent,plan_id:p.id,plan_version:p.version,signal:this.data.feedbackSignal,reason:reasons[this.data.reasonIndex].key,styles:this.data.feedbackStyles};this.setData({feedbackFrozen:true});const event=copy(this._frozenFeedback);return this.run(async valid=>{try{const result=await getRuntime().plans.feedback(this.familyId,p.child_id,event);if(!valid())return;this._frozenFeedback=null;this.setData({feedbackOpen:false,feedbackFrozen:false,feedbackMessage:'反馈已保存到'+(result.target==='family'?'家庭共同偏好':'我的个人偏好')+'。'+(event.reason==='aesthetic'?'风格推断会单独展示，仍可采纳或移除。':'本次原因不会推断长期审美偏好。')});}catch(e){if(valid() && e.code!=='NETWORK' && e.code!=='STALE' && !(e.status>=500)){this._frozenFeedback=null;this.setData({feedbackFrozen:false});}throw e;}},true);},
 preferences(){if(this.data.plan)navigate('preferences','?id='+encodeURIComponent(this.data.plan.child_id));},
 onHide(){this._visible=false;this._load=(this._load || 0)+1;this._reuseRequest=(this._reuseRequest || 0)+1;this._imageRequest=(this._imageRequest || 0)+1;this.setData({reuseOpen:false,reuseResult:null,reuseIssues:[],feedbackOpen:false});},onUnload(){this.onHide();},
 onEditRevoked(){this.setData({writable:false,reuseOpen:false,reuseResult:null,reuseIssues:[],feedbackOpen:false,feedbackEvent:null,feedbackFrozen:false});this._frozenFeedback=null;if(getRuntime().session.capability(this.familyId).role===null){const error=this.data.error;this.clearPrivate();this.children=[];this.setData({error});}},
 back(){wx.navigateBack();},home(){wx.reLaunch({url:'/pages/home/home'});},wardrobe(){wx.reLaunch({url:'/pages/wardrobe/wardrobe'});},calendar(){wx.reLaunch({url:'/pages/calendar/calendar'});},my(){wx.reLaunch({url:'/pages/my/my'});},noop(){}
}));
