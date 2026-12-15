const {getRuntime}=require('../../services/runtime');
const {definePage}=require('../../services/page');
const {styles,ageMonths}=require('../../services/forms');
const {resolveEntry}=require('../../services/entry');

function draftOwner() {const user=getRuntime().session.user();return user?'user:'+user.id:'anonymous';}
function go(name) {wx.reLaunch({url:'/pages/'+name+'/'+name});}
function wxCode() {return new Promise((resolve,reject)=>wx.login({
  success:r=>r.code?resolve(r.code):reject(new Error('微信登录未完成，请重试')),
  fail:()=>reject(new Error('微信登录失败，请重试'))
}));}

Page(definePage({
  data:{nickname:'宝贝',yearIndex:-1,monthIndex:-1,years:[0,1,2,3,4,5,6],months:[0,1,2,3,4,5,6,7,8,9,10,11],
    selectedStyles:[],styleOptions:styles,loginSheet:false,loginError:'',signedIn:false,resumeFailed:false},
  onLoad(options={}){
    this._privacyDeclined=options.privacy==='declined';this.restoreDraft();
  },
  restoreDraft(){
    this._draftOwner=draftOwner();
    const draft=getRuntime().session.firstChildDraft(),chosen=draft && draft.selectedStyles || [];
    this.setData({nickname:draft && draft.nickname || '宝贝',yearIndex:draft?draft.yearIndex:-1,
      monthIndex:draft?draft.monthIndex:-1,selectedStyles:chosen,loginSheet:false,loginError:'',
      styleOptions:styles.map(s=>({...s,selected:chosen.includes(s.key)}))});
  },
  onShow(){
    this._visible=true;
    const runtime=getRuntime();
    if(this._draftOwner!==draftOwner()){this.restoreDraft();this._privacyDeclined=false;}
    this.setData({signedIn:!!runtime.session.token(),loading:false});
    if(this._privacyDeclined)return;
    if(runtime.session.pending())return go(runtime.session.token()?'invitation':'login');
    if(runtime.session.token())return this.resume();
  },
  resume(){
    if(this.data.loading)return;
    this.setData({resumeFailed:false});
    return this.run(async current=>{
      try {
        await resolveEntry(getRuntime(),{current,open:target=>{if(target!=='onboarding')go(target);}});
      } catch(e) {
        if(current())this.setData({resumeFailed:true});
        throw e;
      }
    });
  },
  openLogin(){
    if(!this.data.busy && !this.data.loading && !getRuntime().session.token())wx.navigateTo({url:'/pages/login/login'});
  },
  nicknameInput(e){this.setData({nickname:e.detail.value});this.remember();},
  yearChange(e){this.setData({yearIndex:Number(e.detail.value),monthIndex:this.data.monthIndex<0?0:this.data.monthIndex});this.remember();},
  monthChange(e){this.setData({monthIndex:Number(e.detail.value)});this.remember();},
  chooseStyle(e){
    if(this.data.busy)return;
    const key=e.currentTarget.dataset.key;
    const chosen=this.data.selectedStyles.includes(key)?this.data.selectedStyles.filter(s=>s!==key):[...this.data.selectedStyles,key];
    this.setData({selectedStyles:chosen,styleOptions:styles.map(s=>({...s,selected:chosen.includes(s.key)}))});this.remember();
  },
  chooseForMe(){
    if(this.data.busy)return;
    this.setData({selectedStyles:[],styleOptions:styles.map(s=>({...s,selected:false}))});this.remember();
  },
  remember(){
    if(this._draftOwner && this._draftOwner!==draftOwner()){this.restoreDraft();return;}
    this._draftOwner=draftOwner();getRuntime().session.firstChildDraft({nickname:this.data.nickname,yearIndex:this.data.yearIndex,
    monthIndex:this.data.monthIndex,selectedStyles:this.data.selectedStyles});},
  async start(){
    if(this.data.busy || this.data.loading || this.data.resumeFailed)return;
    if(this._draftOwner && this._draftOwner!==draftOwner()){
      this.restoreDraft();this.setData({error:'账号已变化，请重新确认当前账号的孩子资料'});return;
    }
    try{ageMonths(this.data.yearIndex<0?'':this.data.years[this.data.yearIndex],
      this.data.monthIndex<0?'':this.data.months[this.data.monthIndex]);}
    catch(e){this.setData({error:e.message});return;}
    this.remember();this.setData({error:''});
    if(!getRuntime().session.token())return this.setData({loginSheet:true,loginError:''});
    return this.saveFirst();
  },
  closeLogin(){if(!this.data.busy)this.setData({loginSheet:false,loginError:''});},
  noop(){},
  openPolicy(){wx.navigateTo({url:'/pages/privacy/privacy'});},
  async loginAndSave(){
    if(this.data.busy || this.data.loading || !this.data.loginSheet)return;
    this.setData({busy:true,error:'',loginError:''});
    const runtime=getRuntime(),generation=runtime.session.generation(),load=this._load;
    const current=()=>this._visible!==false && this._load===load && generation===runtime.session.generation();
    try{
      const code=await wxCode();
      if(!current())return;
      const identity=await runtime.api.request('/auth/wechat-login',{method:'POST',public:true,data:{code}});
      if(!current())return;
      runtime.session.set(identity);
      this._draftOwner=draftOwner();
      this.setData({loginSheet:false,signedIn:true,busy:false});
    }catch(e){if(current())this.setData({busy:false,loginError:e.message || '登录失败，请重试'});return;}
    return this.saveFirst();
  },
  async saveFirst(){
    if(this.data.busy)return;
    if(this._draftOwner && this._draftOwner!==draftOwner()){
      this.restoreDraft();this.setData({error:'账号已变化，请重新确认当前账号的孩子资料'});return;
    }
    this.setData({busy:true,error:''});
    const runtime=getRuntime();
    const generation=runtime.session.generation(),ticket=runtime.context.capture(),load=this._load || 0;
    const current=()=>generation===runtime.session.generation() && this._visible!==false &&
      load===(this._load || 0) && runtime.context.isCurrent(ticket);
    try{
      const payload={nickname:this.data.nickname.trim() || '宝贝',
        age_months:ageMonths(this.data.years[this.data.yearIndex],this.data.months[this.data.monthIndex]),
        styles:this.data.selectedStyles};
      this.remember();
      // A returning parent may also enter via the welcome form after a reinstall.
      // Resolve consent, invitations and existing families before any creation.
      const target=await resolveEntry(runtime,{current,open:page=>{
        if(page!=='onboarding')go(page);
      }});
      if(target!=='onboarding' || !current() || !runtime.session.token())return;
      const key=runtime.session.mutationKey('_','first-child',payload);
      const result=await runtime.api.request('/onboarding/child',{method:'POST',data:payload,idempotencyKey:key});
      if(!current())return;
      runtime.session.completeMutation('_','first-child');
      runtime.session.write('_','family',result.family.id);
      runtime.session.write(result.family.id,'child',result.child.id);
      runtime.session.write(result.family.id,'children',[result.child]);
      runtime.context.select({familyId:result.family.id,childId:result.child.id});
      runtime.session.firstChildDraft(null);go('home');
    }catch(e){
      if(!current())return;
      if(e.code==='CHILD_EXISTS')return this.resume();
      this.setData({error:e.message || '保存失败，请重试'});
    }finally{if(generation===runtime.session.generation() && load===(this._load || 0) && this._visible!==false)this.setData({busy:false});}
  }
}));
