const {test}=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const {storage}=require('./helpers');
const POINT={lat:31.234567,lon:121.345678};
const DATE='2026-10-15';
function page(name){
 let definition;global.Page=value=>definition=value;
 const file=require.resolve('../pages/'+name+'/'+name);delete require.cache[file];require(file);delete global.Page;
 return {...definition,data:structuredClone(definition.data),_visible:true,familyId:'f',setData(patch){for(const [key,value] of Object.entries(patch)){const parts=key.split('.');let target=this.data;for(const part of parts.slice(0,-1))target=target[part];target[parts.at(-1)]=value;}}};
}
function setup(){
 const root=path.resolve(__dirname,'..');for(const key of Object.keys(require.cache))if(['/services/','/stores/','/pages/'].some(part=>key.startsWith(root+part)))delete require.cache[key];
 const platform=storage(),routes=[],calls=[];let locationCalls=0,provider='known';
 Object.assign(platform,{request(){throw new Error('unexpected platform request');},getLocation(options){locationCalls++;options.success({latitude:POINT.lat,longitude:POINT.lon});},navigateTo:options=>routes.push(options.url),navigateBack(){},reLaunch:options=>routes.push(options.url),showToast(){}});global.wx=platform;
 const rt=require('../services/runtime').getRuntime(),selection=require('../services/page');rt.session.set({token:'t',user:{id:'u'}});selection.selectFamily('f');selection.selectChild('c');rt.session.capability('f','editor');
 const weather=input=>({status:provider,target_date:DATE,city:input.city||'合成城市',...(input.lat!==undefined?{lat:Number(input.lat),lon:Number(input.lon)}:{}),temp_min:20,temp_max:24.8,condition:'cloudy'});
 rt.api.request=async(url,options={})=>{
  calls.push({url,options});
  if(url.includes('/outfits/context')){const query=Object.fromEntries(new URL('https://fixture.invalid'+url).searchParams);return {target_date:DATE,today:DATE,role:'editor',child:{id:'c',nickname:'合成宝贝'},weather:weather(query),plans:[],garments:[],preference_subject:{mode:'family',owner_key:'family'}};}
  if(url.endsWith('/review'))return {valid:true,input_version:'fresh',weather:weather(options.data),warnings:[],missing:[],conflicts:[]};
  if(url.endsWith('/plans'))return {status:'completed',operation_id:options.data.operation_id,plan:{id:'plan',version:1,child_id:'c',target_date:DATE,main_items:options.data.main_items,backup:options.data.backup,weather:weather(options.data)}};
  throw new Error('unexpected synthetic route');
 };
 rt.outfitStore.open('f','c',DATE);rt.outfitStore.patch({main_items:[{id:'top',version:1,category:'top'},{id:'bottom',version:1,category:'bottom'}]});
 const home=page('home');Object.assign(home.data,{ready:true,writable:true,child:{id:'c'},targetDate:DATE});
 const next=name=>{const p=page(name);Object.assign(p.data,{ready:true,writable:true,targetDate:DATE});return p;};
 return {rt,platform,home,next,calls,routes,selection,weather,setProvider:value=>provider=value,locationCalls:()=>locationCalls};
}
test('home GPS is retained across edit, fresh review and save without another location request',async()=>{
 const h=setup(),v=require('../services/outfit-view');await h.home.loadWeather();assert.equal(h.rt.outfitStore.get().lat,undefined);assert.equal(h.rt.outfitStore.get().lon,undefined);h.home.onHide();
 const edit=h.next('outfit-edit');await v.refreshContext(edit);const editQuery=new URL('https://fixture.invalid'+h.calls.at(-1).url).searchParams;
 assert.equal(Number(editQuery.get('lat')),POINT.lat);assert.equal(Number(editQuery.get('lon')),POINT.lon);
 const review=h.next('outfit-review');await v.refreshContext(review);await review.preflight();const validated=h.calls.find(call=>call.url.endsWith('/review')).options.data;
 assert.equal(validated.lat,POINT.lat);assert.equal(validated.lon,POINT.lon);assert.equal(review.data.weather.status,'known');
 await review.save();const saved=h.calls.find(call=>call.url.endsWith('/plans')).options.data;assert.equal(saved.lat,POINT.lat);assert.equal(saved.lon,POINT.lon);
 assert.equal(h.locationCalls(),1);assert.ok(h.routes.every(route=>!route.includes('lat=')&&!route.includes('lon=')));
});
test('manual city overrides an old home GPS and switching back to auto cannot revive it',async()=>{
 const h=setup(),v=require('../services/outfit-view');await h.home.loadWeather();const chooser=page('location');chooser.save('杭州');
 assert.equal(v.payload(h.home).city,'杭州');assert.equal(v.payload(h.home).lat,undefined);assert.equal(v.payload(h.home).lon,undefined);
 chooser.auto();assert.equal(v.payload(h.home).lat,undefined);assert.equal(v.payload(h.home).city,undefined);assert.equal(h.locationCalls(),1);
});
for(const boundary of ['child','family','account','permission','privacy'])test('GPS cannot be reused after '+boundary+' changes and returns',async()=>{
 const h=setup(),v=require('../services/outfit-view');await h.home.loadWeather();
 if(boundary==='child'){h.selection.selectChild('other');h.selection.selectChild('c');}
 if(boundary==='family'){h.selection.selectFamily('other');h.selection.selectFamily('f');h.selection.selectChild('c');}
 if(boundary==='account'){h.rt.session.set({token:'other',user:{id:'other'}});h.rt.session.set({token:'again',user:{id:'u'}});h.selection.selectFamily('f');h.selection.selectChild('c');h.rt.session.capability('f','editor');}
 if(boundary==='permission'){h.rt.session.capability('f','viewer');h.rt.session.capability('f','editor');}
 if(boundary==='privacy'){h.rt.session.restrictPrivacy();h.selection.selectFamily('f');h.selection.selectChild('c');h.rt.session.capability('f','editor');}
 h.rt.outfitStore.open('f','c',DATE);assert.equal(v.payload(h.home).lat,undefined);assert.equal(v.payload(h.home).lon,undefined);
});
test('transferred GPS expires after its short memory lifetime',async t=>{
 let now=100000;t.mock.method(Date,'now',()=>now);const h=setup(),v=require('../services/outfit-view');await h.home.loadWeather();now+=11*60*1000;
 assert.equal(v.payload(h.home).lat,undefined);assert.equal(v.payload(h.home).lon,undefined);
});
test('fresh unknown weather still replaces known weather and requires caregiver acknowledgement',async()=>{
 const h=setup(),v=require('../services/outfit-view');await h.home.loadWeather();const review=h.next('outfit-review');await v.refreshContext(review);h.setProvider('unknown');await review.preflight();
 assert.equal(review.data.weather.status,'unknown');assert.equal(review.data.weatherUnknown,true);review.save();assert.ok(!h.calls.some(call=>call.url.endsWith('/plans')));
 await review.weatherAck();assert.equal(review.data.weatherAcknowledged,true);
 h.setProvider('known');await review.preflight();assert.equal(review.data.weatherAcknowledged,false);assert.equal(review.data.review,null);
});
