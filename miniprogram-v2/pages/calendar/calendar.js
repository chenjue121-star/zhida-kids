const {getRuntime} = require('../../services/runtime');
const {definePage,navigate,requireLogin,membership,selectChild} = require('../../services/page');
const {monthRange,monthGrid,planView} = require('../../services/calendar-view');
const {dateLabel,ticket} = require('../../services/outfit-view');
const {forEachPhoto} = require('../../services/photo-queue');

function initialCalendar() {
  return {role:null,month:'',today:'',timezone:'',selectedDate:'',selectedLabel:'',children:[],
    childOptions:['全部宝贝'],childIndex:0,includeCancelled:false,plans:[],cells:[],dayPlans:[],
    weekdays:['日','一','二','三','四','五','六'],imageMessage:'',ready:false,monthSummary:''};
}

Page(definePage({
  data:initialCalendar(),
  onShow(){
    this._visible=true;
    if(!requireLogin()){this.setData(initialCalendar());return;}
    const rt=getRuntime(),fid=rt.session.read('_','family');
    const identity=rt.session.user().id+':'+rt.session.generation()+':'+fid;
    if(this._identity!==identity){
      this._load=(this._load||0)+1;
      this.setData(initialCalendar());
      this._identity=identity;
    }
    this.familyId=fid;
    if(!fid)return navigate('families');
    return this.reload();
  },
  reload(){
    return this.run(async valid=>{
      const rt=getRuntime();
      const selected=this.data.children[this.data.childIndex-1];
      const [info,children]=await this.familyReads([
        membership(this.familyId),rt.api.request('/families/'+encodeURIComponent(this.familyId)+'/children')
      ]);
      if(!valid())return;
      rt.session.capability(this.familyId,info.role);
      const childIndex=selected?children.findIndex(c=>c.id===selected.id)+1:0;
      this.setData({role:info.role,children,childOptions:['全部宝贝',...children.map(c=>c.nickname || '宝贝')],childIndex});
      if(!this.data.month){
        const now=new Date();
        this.setData({month:now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0')});
        this._initialMonth=true;
      }
      await this.loadMonth(valid);
    });
  },
  async loadMonth(valid=()=>true){
    const rt=getRuntime(),{month,children,childIndex,includeCancelled}=this.data;
    const child=children[childIndex-1],request=this._monthRequest=(this._monthRequest||0)+1;
    const current=()=>valid() && this._visible!==false && request===this._monthRequest &&
      month===this.data.month && childIndex===this.data.childIndex && includeCancelled===this.data.includeCancelled;
    const result=await rt.plans.calendar(this.familyId,{...monthRange(month),...(child?{child_id:child.id}:{}),include_cancelled:includeCancelled});
    if(!current())return;
    rt.session.capability(this.familyId,result.role);
    this.setData({role:result.role,today:result.today,timezone:result.timezone});
    if(this._initialMonth){
      this._initialMonth=false;
      if(result.today.slice(0,7)!==month){
        this.setData({month:result.today.slice(0,7),selectedDate:result.today});
        return this.loadMonth(valid);
      }
    }
    const plans=result.plans || [];
    const first=plans.map(p=>p.target_date).sort()[0];
    const selected=this.data.selectedDate.startsWith(month)?this.data.selectedDate:
      result.today.startsWith(month)?result.today:first || month+'-01';
    this.setData({ready:true,plans,selectedDate:selected,error:'',imageMessage:''});
    this.decorate();
    // The calendar is usable even when private previews are still loading.
    this.images();
  },
  decorate(){
    const rows=this.data.plans.filter(p=>this.data.includeCancelled || p.status!=='cancelled');
    const selected=rows.filter(p=>p.status!=='cancelled');
    const days=new Set(selected.map(p=>p.target_date)).size;
    this.setData({
      cells:monthGrid(this.data.month,rows,this.data.today),
      monthSummary:days?days+' 天已选 · '+selected.length+' 套':'本月暂无已选搭配',
    });
    this.decorateDay(rows);
  },
  decorateDay(rows=this.data.plans){
    const dayPlans=rows.filter(p=>p.target_date===this.data.selectedDate && (this.data.includeCancelled || p.status!=='cancelled'))
      .map(p=>({...planView(p,this.data.children),photoItems:(p.main_items||[]).filter(i=>i.asset_id).slice(0,3)
        .map(i=>({id:String(i.garment_id || i.id),asset_id:i.asset_id,name:i.name,image:''}))}));
    this.setData({selectedLabel:dateLabel(this.data.selectedDate),dayPlans});
  },
  changeFilter(patch){
    this._load=(this._load||0)+1;
    this._monthRequest=(this._monthRequest||0)+1;
    this._initialMonth=false;
    this.setData({...patch,plans:[],dayPlans:[],ready:false,busy:false,imageMessage:'',monthSummary:''});
    if(this.familyId && this.data.month)return this.run(valid=>this.loadMonth(valid));
  },
  month(e){
    if(e.detail.value===this.data.month)return;
    return this.changeFilter({month:e.detail.value,selectedDate:''});
  },
  stepMonth(e){
    const step=Number(e.currentTarget.dataset.step);
    if(!this.data.month || Math.abs(step)!==1 || this.data.loading)return;
    const [year,month]=this.data.month.split('-').map(Number);
    const next=new Date(Date.UTC(year,month-1+step,1)).toISOString().slice(0,7);
    if(next<'1970-01' || next>'2100-12')return;
    return this.changeFilter({month:next,selectedDate:''});
  },
  goToday(){
    const {today,month,loading}=this.data;
    if(!today || loading)return;
    if(today.startsWith(month))return this.selectDate(today);
    return this.changeFilter({month:today.slice(0,7),selectedDate:today});
  },
  day(e){return this.selectDate(e.currentTarget.dataset.date);},
  selectDate(date){
    if(!date || !date.startsWith(this.data.month) || !this.data.ready)return;
    this.setData({selectedDate:date,imageMessage:''});
    this.decorateDay();
    return this.images();
  },
  child(e){
    const index=Number(e.detail.value);
    if(!Number.isInteger(index) || index<0 || index>this.data.children.length || index===this.data.childIndex)return;
    const child=this.data.children[index-1];
    if(child)selectChild(child.id);
    return this.changeFilter({childIndex:index});
  },
  cancelled(e){return this.changeFilter({includeCancelled:!!e.detail.value});},
  async images(){
    const rt=getRuntime(),generation=rt.session.generation();
    const valid=ticket(this,{draft:false}),request=this._imageRequest=(this._imageRequest||0)+1;
    const current=()=>valid() && request===this._imageRequest;
    const photos=[];
    this.data.dayPlans.forEach((plan,p)=>plan.photoItems.forEach((item,i)=>photos.push({p,i,asset:item.asset_id})));
    await forEachPhoto(photos,current,async ({p,i,asset})=>{
      try{
        const image=await rt.media.image(this.familyId,asset,{thumbnail:true});
        if(current())this.setData({['dayPlans['+p+'].photoItems['+i+'].image']:image});
      }catch(e){
        if(this.handleAccessError(e,generation))return;
        if(current())this.setData({imageMessage:'部分照片暂时无法显示，仍可查看搭配详情。'});
      }
    });
  },
  detail(e){if(this.data.ready)navigate('plan-detail','?id='+encodeURIComponent(e.currentTarget.dataset.id));},
  onHide(){
    this._visible=false;
    this._load=(this._load||0)+1;
    this._monthRequest=(this._monthRequest||0)+1;
    this._imageRequest=(this._imageRequest||0)+1;
  },
  onUnload(){this.onHide();},
  onEditRevoked(){if(getRuntime().session.capability(this.familyId).role===null)this.setData(initialCalendar());},
  home(){wx.reLaunch({url:'/pages/home/home'});},
  wardrobe(){wx.reLaunch({url:'/pages/wardrobe/wardrobe'});},
  calendar(){return this.goToday();},
  my(){wx.reLaunch({url:'/pages/my/my'});}
}));
