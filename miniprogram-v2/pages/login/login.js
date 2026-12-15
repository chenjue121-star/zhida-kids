const {getRuntime}=require('../../services/runtime');
const {definePage,navigate}=require('../../services/page');
const {resolveEntry}=require('../../services/entry');
Page(definePage({
  data:{hasInvitation:false,signedIn:false},
  onShow(){
    this._visible=true;
    const {session}=getRuntime();
    this.setData({hasInvitation:!!session.pending(),signedIn:!!session.token(),loading:false});
    if(session.token())return this.next();
  },
  openPolicy(){navigate('privacy');},
  next(){
    return this.run(current=>resolveEntry(getRuntime(),{current,open:target=>navigate(target,'',true)}));
  },
  async login(){
    if(this.data.busy || this.data.loading)return;
    if(getRuntime().session.token())return this.next();
    await this.run(async valid=>{
      const result=await new Promise((resolve,reject)=>wx.login({
        success:r=>r.code?resolve(r):reject(new Error('微信登录未完成，请重试')),
        fail:()=>reject(new Error('微信登录失败，请重试'))
      }));
      if(!valid())return;
      const {api,session}=getRuntime();
      const identity=await api.request('/auth/wechat-login',{method:'POST',public:true,data:{code:result.code}});
      if(!valid())return;
      session.set(identity);
      this.setData({busy:false,signedIn:true});
      await this.next();
    },true);
  }
}));
