const {getRuntime}=require('../../services/runtime');
const {localTime}=require('../../services/account-time');
const {definePage,navigate,confirmation,membership}=require('../../services/page');
const {needsConsent}=require('../../services/privacy');
const {resolveEntry}=require('../../services/entry');
const labels={account_deletion:'账号注销申请',child_deletion:'儿童资料删除申请',feedback:'帮助与反馈'};
const statusLabels={pending:'待处理',approved:'已审核，待执行',processing:'处理中',completed:'已处理',rejected:'未通过'};
function requestSlot(session,kind,family,child){
  const operation='privacy-request:'+kind;
  if(kind!=='child_deletion')return ['_',operation];
  // Older clients kept one pending child request per account. Only its owner can finish it.
  const previous=session.pendingMutation('_',operation)?.payload;
  if(previous && previous.family_id===family && previous.child_id===child)return ['_',operation];
  return [family,operation+':'+child];
}
Page(definePage({
  data:{policy:null,status:null,loggedIn:false,consentRequired:false,accepted:false,guardian:false,role:null,child:null,
    errorArea:'',requestKind:'feedback',policyOpen:true,historyError:'',reason:'',requests:[],requestMessage:'',requestFrozen:false,platformPrivacyAvailable:false},
  onLoad(options={}){
    this.familyId=options.family || null;this.childId=options.child || null;
    this._reasons={};
    if(['feedback','child_deletion'].includes(options.kind))this.setData({requestKind:options.kind,policyOpen:false});
    this.setData({platformPrivacyAvailable:typeof wx.openPrivacyContract==='function'});
  },
  onShow(){
    this._visible=true;
    const session=getRuntime().session;
    if(this._withdrawal && this.resumeWithdrawal())return;
    const owner=(session.user() && session.user().id || 'public')+':'+(session.read('_','family') || '_');
    if(this._owner && this._owner!==owner){
      this._requestAttempt=null;this._reasons={};
      this.setData({errorArea:'',requestKind:'feedback',policyOpen:true});
      this.setData({reason:'',requestFrozen:false,requestMessage:'',accepted:false,guardian:false,role:null,child:null,requests:[]});
    }
    this._owner=owner;return this.reload();
  },
  onUnload(){
    this.onHide();
    this._unloaded=true;
    // Native back removes the instance, so there will be no onShow to finish navigation.
    if(this._withdrawal && !this._withdrawal.pending)this.resumeWithdrawal();
  },
  reload(){this.setData({ready:false,errorArea:'',policy:null,status:null,child:null,role:null,requests:[]});return this.run(async valid=>{
    const rt=getRuntime(),loggedIn=!!rt.session.token();
    const [policy,status]=await Promise.all([rt.privacy.policy(),loggedIn?rt.privacy.status():null]);
    if(!valid())return;
    let requests=[],historyError='';
    if(loggedIn){
      try{requests=await rt.privacy.requests();}
      catch(e){historyError=e.message || '申请记录暂时无法读取，请稍后重试';}
      if(!valid())return;
    }
    let role=null,child=null;
    if(loggedIn && !needsConsent(status) && this.familyId && this.childId){
      const selected=rt.session.read('_','family');
      if(selected && selected!==this.familyId)throw new Error('当前家庭已变化，请从宝贝档案重新进入');
      const info=await membership(this.familyId);if(!valid())return;
      role=info.role;
      if(role==='admin'){
        try{child=await rt.api.request('/families/'+encodeURIComponent(this.familyId)+'/children/'+encodeURIComponent(this.childId));}
        catch(e){
          // Archiving a child removes that target, not the account's policy and request history.
          if(e.status!==404 || e.code!=='NOT_FOUND')throw e;
        }
      }
      if(!valid())return;
    }
    if(!child && this.data.requestKind==='child_deletion'){
      delete this._reasons.child_deletion;
      this.setData({requestKind:'feedback',reason:this._reasons.feedback || '',requestFrozen:false,requestMessage:''});
    }
    const consentRequired=loggedIn && needsConsent(status);
    this.setData({policy,status,loggedIn,consentRequired,ready:true,role,child,historyError,
      policyOpen:!loggedIn || consentRequired || this.data.policyOpen,
      requests:this.requestViews(requests),accepted:false,guardian:false});
    this.restoreRequest();
  });},
  togglePolicy(){if(this.data.loggedIn && !this.data.consentRequired)this.setData({policyOpen:!this.data.policyOpen});},
  requestViews(items){
    return items.map(item=>{
      let kindLabel=labels[item.kind] || '资料申请';
      if(item.kind==='child_deletion'){
        kindLabel+=' #'+item.id;
        if(item.child_nickname)kindLabel+=' · '+item.child_nickname;
      }
      return {...item,kindLabel,createdLabel:localTime(item.created_at),message:item.kind==='feedback'?'':item.message,
        statusLabel:statusLabels[item.status] || '已登记'};
    });
  },
  agreement(e){if(!this.data.busy)this.setData({accepted:e.detail.value.includes('accepted')});},
  guardianCheck(e){if(!this.data.busy)this.setData({guardian:e.detail.value.includes('guardian')});},
  accept(){if(this.data.busy)return;this.setData({errorArea:'consent'});return this.run(async valid=>{
    if(!this.data.ready || !this.data.policy || !this.data.policy.ready)throw new Error('运营主体与联系信息尚未配置完成，暂不能确认政策');
    if(!getRuntime().session.token())throw new Error('请先登录，再确认资料处理政策');
    if(!this.data.accepted)throw new Error('请主动勾选同意隐私政策');
    if(!this.data.guardian)throw new Error('请独立确认你是孩子的监护人或已获得监护人授权');
    const rt=getRuntime();
    try{await rt.privacy.accept(this.data.policy.version,true);}
    catch(e){
      if(e.code!=='PRIVACY_VERSION_CHANGED')throw e;
      if(!valid())return;
      this.setData({accepted:false,guardian:false});
      await this.reload();
      if(valid() && this.data.ready && this.data.consentRequired)this.setData({errorArea:'consent',error:e.message});
      return;
    }
    if(!valid())return;
    await resolveEntry(rt,{current:valid,open:target=>wx.reLaunch({url:'/pages/'+target+'/'+target})});
  },true);},
  refuse(){if(this.data.busy)return;const rt=getRuntime();
    if(rt.session.token())rt.session.restrictPrivacy();
    wx.reLaunch({url:'/pages/onboarding/onboarding?privacy=declined'});
  },
  login(){navigate('login');},
  back(){if(this.data.busy)return;if(this.data.consentRequired)this.refuse();else if(typeof getCurrentPages==='function' && getCurrentPages().length>1)wx.navigateBack({delta:1});else if(getRuntime().session.token())wx.reLaunch({url:'/pages/my/my'});else wx.navigateBack({delta:1});},
  resumeWithdrawal(){
    const login=getRuntime().session.loginGeneration();
    if(this._withdrawal.pending && this._withdrawal.login===login){
      this.setData({busy:true});
      return true;
    }
    const signedOut=this._withdrawal.signedOut===login;
    this._withdrawal=null;
    if(signedOut)wx.reLaunch({url:'/pages/onboarding/onboarding'});
    else if(!this._unloaded)this.setData({busy:false});
    return signedOut;
  },
  async revoke(){if(this.data.busy || !getRuntime().session.token())return;
    if(!await confirmation('撤回资料处理同意','撤回后将退出登录并清除本机账号缓存，家庭服务暂停。云端资料不会自动删除，可在本页另行提交删除申请。'))return;
    if(this.data.busy)return;
    const {session,privacy}=getRuntime();
    const withdrawal={login:session.loginGeneration(),pending:true};
    this._withdrawal=withdrawal;
    this.setData({errorArea:''});
    await this.run(async()=>{
      await privacy.revoke();
      // A hidden page must still purge the original login. Only navigation waits.
      if(session.loginGeneration()!==withdrawal.login)return;
      session.logout();
      withdrawal.signedOut=session.loginGeneration();
    },true);
    withdrawal.pending=false;
    if((this._visible!==false || this._unloaded) && this._withdrawal===withdrawal)this.resumeWithdrawal();
  },
  restoreRequest(){
    const session=getRuntime().session,kind=this.data.requestKind;
    const authorized=kind!=='child_deletion' || (this.data.role==='admin' && this.data.child);
    const pending=authorized && session.pendingMutation(...requestSlot(session,kind,this.familyId,this.childId));
    this._requestAttempt=pending?{...pending.payload,client_id:pending.value}:null;
    if(pending)this.setData({requestFrozen:true,reason:pending.payload.reason});
    else if(this.data.requestFrozen || !authorized)this.setData({requestFrozen:false,reason:''});
  },
  requestKind(e){if(this.data.busy || this.data.requestFrozen)return;const kind=e.currentTarget.dataset.kind;
    if(!labels[kind])return;
    if(kind==='child_deletion' && (this.data.role!=='admin' || !this.data.child))return this.setData({error:'只有家庭管理员可以为所选孩子提交删除申请'});
    if(kind===this.data.requestKind)return;
    this._reasons[this.data.requestKind]=this.data.reason;
    this.setData({requestKind:kind,reason:this._reasons[kind] || '',error:'',requestMessage:''});
    this.restoreRequest();
  },
  reasonInput(e){if(!this.data.requestFrozen && !this.data.busy)this.setData({reason:e.detail.value});},
  submitRequest(){if(this.data.busy)return;this.setData({errorArea:'request'});return this.run(async valid=>{
    if(!this.data.ready || !getRuntime().session.token())throw new Error('请先登录，再提交申请或反馈');
    const kind=this._requestAttempt?this._requestAttempt.kind:this.data.requestKind;
    if(kind==='child_deletion' && (this.data.role!=='admin' || !this.data.child))throw new Error('只有家庭管理员可以提交孩子资料删除申请');
    const rt=getRuntime(),slot=requestSlot(rt.session,kind,this.familyId,this.childId);
    if(!this._requestAttempt){
      const payload={kind,reason:this.data.reason.trim()};
      if(kind==='feedback' && !payload.reason)throw new Error('请填写遇到的问题或意见');
      if(kind==='child_deletion'){payload.family_id=this.familyId;payload.child_id=this.childId;}
      this._requestAttempt={...payload,client_id:rt.session.mutationKey(...slot,payload)};
    }
    this.setData({requestFrozen:true});
    try{
      const result=await rt.privacy.request(this._requestAttempt);if(!valid())return;
      rt.session.completeMutation(...slot);this._requestAttempt=null;
      delete this._reasons[kind];
      this.setData({requestFrozen:false,reason:'',requestMessage:kind==='feedback'?'反馈已收到，可在下方查看处理进度。':result.message || '申请已登记，处理进度见下方。',
        requests:this.requestViews([result,...this.data.requests.filter(item=>item.id!==result.id)])});
    }catch(e){
      if(valid() && e.code!=='NETWORK' && e.code!=='STALE' && !(e.status>=500)){
        rt.session.completeMutation(...slot);
        this._requestAttempt=null;this.setData({requestFrozen:false});
      }
      throw e;
    }
  },true);},
  openPlatformPrivacy(){this.setData({errorArea:''});if(typeof wx.openPrivacyContract!=='function')return this.setData({error:'当前微信版本不支持查看平台隐私指引，请更新微信；应用政策可在上方查阅。'});
    wx.openPrivacyContract({fail:()=>{if(this._visible!==false)this.setData({error:'微信隐私指引暂时无法打开，请重试'});}});
  },
  copyEmail(){this.setData({errorArea:''});const email=this.data.policy && this.data.policy.contact_email;
    if(!email)return this.setData({error:'联系邮箱尚未配置，可使用本页帮助反馈登记问题'});
    if(typeof wx.setClipboardData!=='function')return this.setData({error:'请使用上方显示的邮箱联系运营者'});
    wx.setClipboardData({data:email,fail:()=>{if(this._visible!==false)this.setData({error:'邮箱复制失败，请手动复制上方邮箱'});}});
  }
}));
