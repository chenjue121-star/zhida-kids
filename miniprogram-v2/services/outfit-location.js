const {captureOutfitAccess}=require('./c-page');
const TTL=10*60*1000;
function createOutfitLocation(session,context){
 let point=null,revision=0;
 const mode=()=>{const value=session.read('_','location');return value && value.mode==='manual'?JSON.stringify(['manual',value.city]):'auto';};
 function clear(){point=null;revision+=1;}
 function capture(family,child){
  const current=captureOutfitAccess({session,context},family),ticket=context.capture(),choice=mode(),version=revision,started=Date.now();
  return ()=>current() && revision===version && mode()===choice && Date.now()>=started && Date.now()-started<TTL &&
   ticket.current && String(ticket.current.familyId)===String(family) && String(ticket.current.childId)===String(child) &&
   ['admin','editor','viewer'].includes(session.capability(family).role);
 }
 function read(family,child){
  const selected=session.read('_','location');
  if(selected && selected.mode==='manual'){if(point)clear();return selected.city?{city:selected.city}:{};}
  if(point && !point.valid())clear();
  if(point && (String(point.family)!==String(family) || String(point.child)!==String(child)))return {};
  return point?{lat:point.lat,lon:point.lon}:{};
 }
 return {
  clear,
  remember(family,child,value){
   clear();if(mode()!=='auto' || !value || !Number.isFinite(value.lat) || !Number.isFinite(value.lon) || Math.abs(value.lat)>90 || Math.abs(value.lon)>180)return false;
   const valid=capture(family,child);if(!valid())return false;
   point={family,child,lat:value.lat,lon:value.lon,valid};return true;
  },
  read
 };
}
module.exports={createOutfitLocation};
