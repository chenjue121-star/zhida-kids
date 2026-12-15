const {getRuntime}=require('../../services/runtime');
const {definePage}=require('../../services/page');

Page(definePage({
  data:{city:'',selectedCity:'',selectedRegion:'',suggestions:[],message:''},
  onShow(){
    this._visible=true;
    const session=getRuntime().session;
    if(!session.token())return wx.reLaunch({url:'/pages/onboarding/onboarding'});
    const owner=session.user().id+':'+session.generation();
    if(this._owner!==owner){
      this._owner=owner;
      const location=session.read('_','location');
      const city=location && location.mode==='manual'?location.city:'';
      this.setData({city,selectedCity:city,selectedRegion:'',suggestions:[],message:'',error:''});
    }
    this.setData({loading:false});
  },
  inputCity(e){this._readEpoch=(this._readEpoch||0)+1;this.setData({loading:false,city:e.detail.value,selectedCity:'',selectedRegion:'',suggestions:[],message:'',error:''});},
  search(){
    if(this.data.loading)return;
    const city=this.data.city.trim();if(!city)return this.setData({error:'请输入城市名称'});
    this.setData({suggestions:[],message:'',selectedCity:'',selectedRegion:''});
    return this.run(async valid=>{
      const list=await getRuntime().api.request('/location/search?city='+encodeURIComponent(city));
      if(valid())this.setData({suggestions:list,message:list.length?'':'没有找到该城市，可直接使用输入的城市'});
    });
  },
  choose(e){const city=e.currentTarget.dataset.city;const region=e.currentTarget.dataset.region || '';
    if(city)this.setData({city,selectedCity:city,selectedRegion:region,error:''});},
  confirmCity(){if(this.data.loading || this.data.busy)return;
    const city=(this.data.selectedCity || this.data.city).trim();if(!city)return this.setData({error:'请输入城市名称'});
    this.save(city);},
  save(city){getRuntime().outfitLocation.clear();getRuntime().session.write('_','location',{mode:'manual',city});wx.navigateBack({delta:1});},
  auto(){getRuntime().outfitLocation.clear();getRuntime().session.remove('_','location');wx.navigateBack({delta:1});}
}));
