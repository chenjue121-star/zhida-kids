const {getRuntime}=require('../../services/runtime');
const {localTime}=require('../../services/account-time');
const {definePage,navigate,requireLogin,selectFamily,confirmation,membership,roles}=require('../../services/page');
Page(definePage({
  data:{family:null,members:[],adminCount:0,role:null,form:{name:'',city:'',timezone:''},profileOpen:false,memberOpenId:null,inviteRoles:['可编辑','仅查看'],inviteRole:0,invitation:null,invitationNote:'',roleOptions:['管理员','可编辑','仅查看'],inviteOpen:false,pendingAction:null,actionError:''},
  onLoad(options) { this.familyId=options.id || getRuntime().session.read('_','family'); },
  onShow() {
    this._visible=true; this.setData({busy:false});
    if (!requireLogin()) return;
    if (!this.familyId) return navigate('families','',true);
    const {session}=getRuntime(),login=session.loginGeneration(),owner=session.user().id+':'+login;
    if(this._leftLogin===login)return navigate('families','',true);
    if(this._owner && this._owner!==owner){
      this.setData({ready:false,family:null,members:[],invitation:null,pendingAction:null});
      return navigate('families','',true);
    }
    this._owner=owner;
    if(this._pendingLogin===login)this.setData({busy:true});
    selectFamily(this.familyId);return this.reload();
  },
  onUnload(){this.onHide();this._unloaded=true;},
  path() { return '/families/'+encodeURIComponent(this.familyId); },
  reload() {
    this.setData({ready:false});
    return this.run(async valid=>{
      const {api,session}=getRuntime();
      const family=await api.request(this.path());
      if(!valid())return;
      const info=await membership(this.familyId);
      if (!valid()) return;
      const members=info.members.filter(m=>m.status==='active').map(m=>({...m,roleLabel:roles[m.role],isSelf:m.user_id===session.user().id,roleIndex:['admin','editor','viewer'].indexOf(m.role),initial:(m.nickname || '家').slice(0,1)}));
      session.capability(this.familyId,info.role);
      if(info.role!=='admin')this.setData({invitation:null,inviteOpen:false});
      this.setData({family,members,adminCount:members.filter(m=>m.role==='admin').length,role:info.role,ready:true,memberOpenId:null,pendingAction:null,actionError:'',form:{name:family.name,city:family.city || '',timezone:family.timezone}});
    });
  },
  async reloadConfirm() { if(await confirmation('重新加载','将丢弃未保存的家庭修改，获取最新内容。')) this.reload(); },
  toggleProfile(){if(this.data.ready && !this.data.busy)this.setData({profileOpen:!this.data.profileOpen});},
  toggleMember(e){const id=e.currentTarget.dataset.id,member=this.data.members.find(m=>m.id===id);if(this.data.ready && this.data.role==='admin' && !this.data.busy && !this.data.conflict && member && !(member.isSelf && member.role==='admin' && this.activeAdmins()<=1))this.setData({memberOpenId:this.data.memberOpenId===id?null:id});},
  save() {
    if (this.data.role!=='admin' || !this.data.ready || this.data.conflict) return;
    return this.run(async valid=>{
      const form=this.data.form;
      const family=await getRuntime().api.request(this.path(),{method:'PUT',data:{...form,city:form.city.trim() || null,expected_version:this.data.family.version}});
      if(valid()) {this.setData({family,form:{name:family.name,city:family.city || '',timezone:family.timezone}});wx.showToast({title:'已保存',icon:'success'});}
    },true);
  },
  inviteRole(e) {
    if(this.data.busy || this.data.invitation || this.data.role!=='admin')return;
    this.setData({inviteRole:Number(e.detail.value)});
  },
  showInvite(){if(this.data.ready && this.data.role==='admin')this.setData({inviteOpen:!this.data.inviteOpen});},
  createInvitation() {
    if(this.data.invitation || this.data.role!=='admin' || !this.data.ready || this.data.busy || this.data.conflict)return;
    return this.run(async valid=>{
      const result=await getRuntime().api.request(this.path()+'/invitations',{method:'POST',data:{role:this.data.inviteRole===0?'editor':'viewer'}});
      if(valid()) this.setData({invitationNote:'',invitation:{...result,expiryLabel:localTime(result.expires_at)},invitationRole:this.data.inviteRoles[this.data.inviteRole]});
    },true);
  },
  onShareAppMessage() {
    const invitation=this.data.role==='admin' && this.data.ready && !this.data.busy && this.data.invitation;
    return invitation ? {title:'邀请你加入'+this.data.family.name,path:'/pages/invitation/invitation?token='+encodeURIComponent(invitation.token)} :
      {title:'智搭',path:'/pages/login/login'};
  },
  // Leaving and revoking stay bound to this login across hide/show and child changes.
  runForLogin(work){
    return this.run(async()=>{
      const {session}=getRuntime(),login=session.loginGeneration();
      this._pendingLogin=login;
      try{await work(login);}
      finally{
        if(this._pendingLogin===login){
          this._pendingLogin=null;
          if(!this._unloaded && session.loginGeneration()===login)this.setData({busy:false});
        }
      }
    },true);
  },
  revoke() {
    if(!this.data.invitation || this.data.role!=='admin' || !this.data.ready || this.data.busy)return;
    const {api,session}=getRuntime(),id=this.data.invitation.invitation_id;
    return this.runForLogin(async login=>{
      let invitationNote='邀请已撤销，原链接不再有效。';
      try {
        await api.request(this.path()+'/invitations/'+encodeURIComponent(id),{method:'DELETE',identityOnly:true});
      } catch(e) {
        if(e.code!=='INVITATION_USED')throw e;
        invitationNote='家人已加入，无法撤销这份邀请。可在成员列表中管理权限。';
      }
      if(!this._unloaded && session.loginGeneration()===login && this.data.invitation?.invitation_id===id){
        this.setData({invitation:null,invitationNote});
      }
    });
  },
  activeAdmins(){return this.data.members.filter(m=>m.role==='admin' && m.status!=='inactive').length;},
  changeRole(e) {
    const member=this.data.members.find(m=>m.id===e.currentTarget.dataset.id);
    const role=['admin','editor','viewer'][Number(e.detail.value)];
    if(!this.data.ready || !member || !role || role===member.role || this.data.role!=='admin' || this.data.busy || this.data.conflict)return;
    if(member.role==='admin' && role!=='admin' && this.activeAdmins()<=1)return this.setData({actionError:'必须保留至少一位家庭管理员。'});
    this.setData({actionError:'',pendingAction:{type:'role',memberId:member.id,role,
      title:'更改成员权限？',copy:'将'+(member.nickname || '该成员')+'设为'+roles[role]+'。权限变更后立即生效。',confirmLabel:'确认更改'}});
  },
  remove(e) {
    const member=this.data.members.find(m=>m.id===e.currentTarget.dataset.id);
    if(!this.data.ready || !member || member.isSelf || this.data.role!=='admin' || this.data.busy || this.data.conflict)return;
    if(member.role==='admin' && this.activeAdmins()<=1)return this.setData({actionError:'必须保留至少一位家庭管理员。'});
    this.setData({actionError:'',pendingAction:{type:'remove',memberId:member.id,title:'移除家庭成员？',
      copy:'移除'+(member.nickname || '该成员')+'后，对方将不能查看此家庭。其指定偏好会恢复为家庭共同偏好。',confirmLabel:'确认移除'}});
  },
  leave() {
    if(!this.data.ready || !['admin','editor','viewer'].includes(this.data.role) || this.data.busy || this.data.conflict)return;
    if(this.data.role==='admin' && this.activeAdmins()<=1)return this.setData({actionError:'你是最后一位管理员，请先邀请或设置另一位管理员。'});
    this.setData({actionError:'',pendingAction:{type:'leave',title:'退出这个家庭？',
      copy:'退出后你将无法查看此家庭的宝贝档案，重新加入需要家人邀请。',confirmLabel:'确认退出'}});
  },
  closeAction(){if(!this.data.busy)this.setData({pendingAction:null});},
  noop(){},
  async leaveFamily(login){
    const {api,session}=getRuntime(),family=this.familyId,generation=session.generation();
    // Returning to the child list may change context before the server commits.
    await api.request(this.path()+'/leave',{method:'POST',identityOnly:true});
    if(session.loginGeneration()!==login)return;
    const selected=session.read('_','family')===family;
    session.clearFamily(family);
    if(!this._unloaded){
      this._leftLogin=login;
      this.setData({ready:false,pendingAction:null,family:null,members:[],invitation:null});
    }
    if(!selected || session.generation()!==generation)return;
    if(this._unloaded)return wx.reLaunch({url:'/pages/families/families'});
    if(this._visible!==false)navigate('families','',true);
  },
  async confirmAction(){
    const action=this.data.pendingAction;
    if(!action || !this.data.ready || !['admin','editor','viewer'].includes(this.data.role) || this.data.busy || this.data.conflict)return;
    if(action.type!=='leave' && this.data.role!=='admin')return;
    if(action.type==='leave' && this.data.role==='admin' && this.activeAdmins()<=1)return this.setData({pendingAction:null,actionError:'必须保留至少一位家庭管理员。'});
    if(action.type==='role'){
      const member=this.data.members.find(m=>m.id===action.memberId);
      if(!member || (member.role==='admin' && action.role!=='admin' && this.activeAdmins()<=1))return this.setData({pendingAction:null,actionError:'必须保留至少一位家庭管理员。'});
    }
    if(action.type==='leave')await this.runForLogin(login=>this.leaveFamily(login));
    else await this.run(async valid=>{
      const {api}=getRuntime();
      if(action.type==='role')await api.request(this.path()+'/members/'+encodeURIComponent(action.memberId),
        {method:'PUT',data:{role:action.role,expected_family_version:this.data.family.version}});
      else if(action.type==='remove')await api.request(this.path()+'/members/'+encodeURIComponent(action.memberId),{method:'DELETE'});
      if(!valid())return;
      this.setData({pendingAction:null});
      await this.reload();
    },true);
    if(!this._unloaded && this.data.error)this.setData({pendingAction:null});
  }
}));
