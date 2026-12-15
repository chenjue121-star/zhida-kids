const {getRuntime}=require('../../services/runtime');
const {definePage,navigate,confirmation}=require('../../services/page');
const {needsConsent}=require('../../services/privacy');
Page(definePage({
  data:{user:null,families:[],family:null,childCount:0,child:null,nickname:'',nameEditing:false},
  onShow(){this._visible=true;const session=getRuntime().session;if(!session.token())return wx.reLaunch({url:'/pages/login/login'});
    if(this._owner && this._owner!==session.user().id)this.setData({nameEditing:false,nickname:''});
    this._owner=session.user().id;return this.reload();},
  reload(){this.setData({ready:false,user:null,child:null,families:[],family:null,childCount:0});return this.run(async valid=>{
    const runtime=getRuntime();const status=await runtime.privacy.status();if(!valid())return;
    if(needsConsent(status)){runtime.session.restrictPrivacy();wx.reLaunch({url:'/pages/privacy/privacy?mode=consent'});return;}
    const me=await runtime.api.request('/me');if(!valid())return;
    const fid=runtime.session.read('_','family');
    const family=(me.families || []).find(f=>f.id===fid) || null;
    const accessible=!!family;
    this.familyId=accessible?fid:null;
    const children=accessible?await runtime.api.request('/families/'+encodeURIComponent(fid)+'/children'):[];
    if(!valid())return;
    const selectedId=accessible?runtime.session.read(fid,'child'):null;
    const child=children.find(c=>c.id===selectedId) || children[0] || null;
    const user=me.user || runtime.session.user();
    this.setData({user,initial:Array.from(user.nickname || '我')[0],families:me.families || [],family,
      child,childCount:children.length,ready:true,loading:false});
    if(fid && !accessible)runtime.session.clearFamily(fid);
  });},
  editName(){if(!this.data.ready || this.data.busy)return;this.setData({nickname:(this.data.user && this.data.user.nickname) || '',nameEditing:true,error:''});},
  nicknameInput(e){if(!this.data.busy)this.setData({nickname:e.detail.value});},
  cancelName(){if(!this.data.busy)this.setData({nameEditing:false});},
  saveName(){return this.run(async valid=>{
    if(!this.data.ready)throw new Error('请先重新读取账号资料');
    const user=await getRuntime().privacy.rename(this.data.nickname);if(!valid())return;
    this.setData({user,initial:Array.from(user.nickname || '我')[0],nickname:user.nickname,nameEditing:false});wx.showToast({title:'显示名已保存',icon:'success'});
  },true);},
  privacy(){if(this.data.busy)return;const family=getRuntime().session.read('_','family'),child=this.data.child;
    navigate('privacy',family && child?'?family='+encodeURIComponent(family)+'&child='+encodeURIComponent(child.id):'');},
  help(){if(!this.data.busy)navigate('privacy','?kind=feedback');},
  home(){wx.reLaunch({url:'/pages/home/home'});},
  wardrobe(){wx.reLaunch({url:'/pages/wardrobe/wardrobe'});},
  calendar(){wx.reLaunch({url:'/pages/calendar/calendar'});},
  children(){if(!this.data.busy && this.data.ready)navigate(this.data.family?'children':'families');},
  currentFamily(){if(this.data.family && !this.data.busy)navigate('family-detail','?id='+encodeURIComponent(this.data.family.id));},
  preferences(){if(!this.data.busy && this.data.child)navigate('preferences','?id='+encodeURIComponent(this.data.child.id));},
  families(){if(!this.data.ready || this.data.busy)return;const list=this.data.families;
    if(list.length===1)return navigate('family-detail','?id='+encodeURIComponent(list[0].id));
    navigate('families');},
  async logout(){if(await confirmation('退出登录','将清除这台设备保存的账号记录，云端孩子资料会保留。')){
    getRuntime().session.logout();wx.reLaunch({url:'/pages/login/login'});
  }}
}));
