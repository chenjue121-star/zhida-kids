const {getRuntime}=require('../../services/runtime');const {definePage,navigate}=require('../../services/page');const {workspace,bind}=require('../../services/b-page');const forms=require('../../services/garment-forms');const {ageLabel}=require('../../services/forms');
Page(definePage({
 data:{role:null,writable:false,choices:[],children:[],garment:null,canSave:false,mode:'sharing',fitOptions:forms.fits,latest:null,oldDraft:null,pendingRestore:false,image:'',imageError:'',historyOwners:[],previousOwner:null,targetOwner:null,transferChoices:[],targetIndex:-1},
 onLoad(o){this.id=o.id;this.batchId=o.batch||null;this.mode=o.mode||'sharing';this.setData({mode:this.mode});if(wx.setNavigationBarTitle)wx.setNavigationBarTitle({title:this.mode==='restore'?'恢复核对':this.mode==='transfer'?'转交确认':'调整归属'});},
 onShow(){
  this._visible=true;
  if(!bind(this))return;
  if(!this.data.ready || !this._edited && !this.data.conflict)return this.reload();
  // A hidden submission may have finished without updating this page.
  if(this.hasPendingRestore())this.setData({pendingRestore:true,canSave:false});
  else if(this._restoreSubmitted || this.data.pendingRestore)return this.reload();
  return this.run(async valid=>{
   const env=await workspace(this,valid,{edit:true});
   if(!env || !valid())return;
   // Reconcile the active children without replacing this version's unsaved fits.
   const draft=new Map(this.data.choices.map(c=>[c.id,c]));
   this.initialize(env.children,this.data.garment);
   const choices=this.data.choices.map(c=>{
    const old=draft.get(c.id);
    return old?{...c,selected:old.selected,fit:old.fit,fitIndex:old.fitIndex,fitLabel:old.fitLabel}:c;
   });
   const target=choices.find(c=>c.selected);
   this.setData({choices,targetIndex:this.data.transferChoices.findIndex(c=>c.id===target?.id)});
   this.validate();
  },false,{background:true});
 },
 initialize(children,g){const old=this.mode==='restore'?(g.last_owners || g.history_owners || g.owners || []):(g.owners||[]);const choices=children.map(c=>{const prior=old.find(o=>o.child_id===c.id);const fit=this.mode==='restore'?'':prior && prior.fit || '';return {...c,initial:(c.nickname||'宝贝').slice(0,1),ageLabel:ageLabel(c),isNew:!prior,selected:this.mode!=='transfer' && !!prior,fit,fitIndex:forms.fits.findIndex(f=>f.key===fit),fitLabel:fit?forms.label(forms.fits,fit):'尚未确认'};});const garment=forms.display(g),previousOwner=garment.owners.find(o=>!o.archived)||null;this.setData({choices,garment,historyOwners:old.map(o=>({...o,fitLabel:forms.label(forms.fits,o.fit)})),previousOwner,targetOwner:null,targetIndex:-1,transferChoices:choices.filter(c=>!previousOwner||c.id!==previousOwner.child_id)});this.validate();},
 validate(){const selected=this.data.choices.filter(c=>c.selected);this.setData({targetOwner:this.mode==='transfer'?selected[0]||null:null,canSave:!this.data.pendingRestore && !!selected.length && selected.every(c=>!!c.fit) && (this.mode!=='transfer' || selected.length===1 && selected[0].id!==(this.data.garment.owners||[]).find(o=>!o.archived)?.child_id)});},
 hasPendingRestore(){return this.mode==='restore' && !!getRuntime().session.read(this.familyId,'wardrobe-action:restore:'+this.id);},
 reload(){this._edited=false;this._restoreSubmitted=false;this.setData({ready:false,image:'',imageError:'',pendingRestore:this.hasPendingRestore()});return this.run(async valid=>{const env=await workspace(this,valid,{edit:true});if(!env)return;const generation=env.rt.session.generation();let g;if(this.batchId){const b=await env.rt.intake.get(env.f,this.batchId);g=b.candidates.find(c=>c.id===this.id);}else g=await env.rt.wardrobe.get(env.f,this.id);if(!valid())return;if(!g)throw new Error('待确认衣物已不可访问');this.initialize(env.children,g);this.setData({ready:true,alreadyRestored:this.mode==='restore' && !g.archived_at,canSave:this.mode==='restore' && !g.archived_at?false:this.data.canSave});if(g.asset_id){try{const image=await env.rt.media.image(env.f,g.asset_id,{draft:!!this.batchId});if(valid())this.setData({image});}catch(error){if(this.handleAccessError(error,generation))return;if(valid())this.setData({imageError:error.message});}}});},
 choose(e){this._edited=true;const ids=e.detail.value;this.setData({choices:this.data.choices.map(c=>({...c,selected:ids.includes(c.id),fit:this.mode==='transfer' && !ids.includes(c.id)?'':c.fit}))});this.validate();},
 target(e){const index=Number(e.detail.value),id=this.data.transferChoices[index]?.id;if(!id)return;this._edited=true;this.setData({targetIndex:index,choices:this.data.choices.map(c=>({...c,selected:c.id===id,fit:'',fitIndex:-1,fitLabel:'尚未确认'}))});this.validate();},
 fit(e){this._edited=true;const id=e.currentTarget.dataset.id,index=Number(e.detail.value);this.setData({choices:this.data.choices.map(c=>c.id===id && c.selected?{...c,fit:forms.fits[index].key,fitIndex:index,fitLabel:forms.fits[index].label}:c)});this.validate();},
 save(){
  if(!this.data.writable || !this.data.canSave || this.data.busy || this.data.conflict || this.data.alreadyRestored || this.data.pendingRestore)return;
  if(this.hasPendingRestore()){
   this.setData({pendingRestore:true,canSave:false});
   return;
  }
  return this.run(async valid=>{
   const rt=getRuntime(),g=this.data.garment,owners=this.data.choices.filter(c=>c.selected).map(c=>({child_id:c.id,fit:c.fit}));
   let result;
   try{
    if(this.batchId)result=await rt.intake.candidate(this.familyId,this.batchId,{expected_version:g.version,owners,ownership_exception:true},this.id);
    else if(this.mode==='restore'){
     this._restoreSubmitted=true;
     result=await rt.wardrobe.action(this.familyId,this.id,'restore',{expected_version:g.version,owners});
    }else if(this.mode==='transfer')result=await rt.wardrobe.transfer(this.familyId,this.id,{expected_version:g.version,child_id:owners[0].child_id,fit:owners[0].fit});
    else result=await rt.wardrobe.owners(this.familyId,this.id,{expected_version:g.version,owners});
   }catch(e){
    if(valid() && this.mode==='restore'){
     this._restoreSubmitted=false;
     this.setData({pendingRestore:this.hasPendingRestore()});
     this.validate();
    }
    if(valid() && e.status===409){
     const oldDraft=this.data.choices;
     const latest=this.batchId?(await rt.intake.get(this.familyId,this.batchId)).candidates.find(c=>c.id===this.id):await rt.wardrobe.get(this.familyId,this.id);
     if(valid() && latest)this.setData({latest:forms.display(latest),oldDraft});
    }
    throw e;
   }
   if(valid()){this.setData({garment:result,pendingRestore:false});wx.navigateBack();}
  },true);
 },
 adoptLatest(){if(!this.data.latest)return;this._edited=false;const latest=this.data.latest,alreadyRestored=this.mode==='restore'&&!latest.archived_at;this.initialize(this.data.children,latest);this.setData({latest:null,oldDraft:null,conflict:false,error:'',alreadyRestored,canSave:alreadyRestored?false:this.data.canSave});},
 queryRestore(){if(!this.data.writable)return;return this.run(async valid=>{const rt=getRuntime(),operation=await rt.wardrobe.queryAction(this.familyId,this.id,'restore'),result=await rt.wardrobe.get(this.familyId,this.id);if(valid()){this._restoreSubmitted=false;if(!result.archived_at)this.setData({alreadyRestored:true,garment:forms.display(result),pendingRestore:false});else this.setData({pendingRestore:false,latest:forms.display(result),oldDraft:this.data.choices,conflict:true,error:(operation.results[0] && operation.results[0].error && operation.results[0].error.message)||'请核对当前衣物后继续'});}},true);},
 resolveRestore(){if(!this.data.writable || this.mode!=='restore')return;return this.run(async valid=>{const result=await getRuntime().wardrobe.resolveAction(this.familyId,this.id,'restore');const item=result.results[0];if(valid()){this._restoreSubmitted=false;this.setData({pendingRestore:false});if(item.status==='success'){this.setData({alreadyRestored:true,garment:forms.display(item.garment),error:''});}else{this.setData({error:item.error.message});this.validate();}}},true);},
 addChild(){if(this.data.writable)navigate('child-edit');},
 preview(){const g=this.data.garment;if(g && g.asset_id)return this.run(()=>getRuntime().media.preview(this.familyId,g.asset_id,{draft:!!this.batchId}),false,{background:true});},
 viewCurrent(){if(this.data.alreadyRestored && this.data.garment)navigate('garment-detail','?id='+encodeURIComponent(this.id));},
 onEditRevoked(){this.setData({choices:[],canSave:false,garment:null,latest:null,ready:false,image:'',historyOwners:[],previousOwner:null,targetOwner:null,transferChoices:[],oldDraft:null});},back(){wx.navigateBack();}
}));
