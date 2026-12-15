function createWardrobe(api,session){
 const base=f=>'/families/'+encodeURIComponent(f);
 const json=(method,data)=>({method,data,editScope:true});
 const unknown=(message='保存结果尚待核实，请查询原操作。')=>Object.assign(new Error(message),{code:'RESULT_UNKNOWN'});
 const bulkSlot='wardrobe-pending';
 function clearAction(f,slot,operationId,receipt,resultSlot=slot+':result'){
  // The user can resolve a hidden request and submit again before the old POST returns.
  if(receipt && (receipt.status!=='completed' || (receipt.operation_id && receipt.operation_id!==operationId)))throw unknown();
  if(session.read(f,slot)?.operation_id!==operationId)return;
  if(receipt)session.write(f,resultSlot,receipt);
  session.remove(f,slot);
  session.completeMutation(f,slot);
  return true;
 }
 function savedBulk(f,id){
  if(!id || session.read(f,bulkSlot))return;
  const saved=session.read(f,'wardrobe-result');
  if(saved?.status==='completed' && saved.operation_id===id)return saved;
 }
 function finishBulk(f,id,result){
  // Another request may have settled this operation while this page was hidden.
  const saved=savedBulk(f,id);
  if(saved)return saved;
  if(!result)throw unknown();
  const receipt={operation_id:id,...result};
  if(clearAction(f,bulkSlot,id,receipt,'wardrobe-result'))return receipt;
  throw Object.assign(new Error('批量操作已变化'),{code:'STALE'});
 }
 async function readBulk(f,expectedId,resolve){
  const pending=session.read(f,bulkSlot);
  if(!pending){
   const saved=savedBulk(f,expectedId);
   if(saved)return saved;
   throw new Error('没有待核实操作');
  }
  if(expectedId && expectedId!==pending.operation_id)throw unknown();
  const path=base(f)+'/wardrobe-operations/'+encodeURIComponent(pending.operation_id);
  let result;
  try{result=await api.request(resolve?path+'/resolve':path,resolve?json('POST',pending):json('GET'));}
  catch(e){
   if(e.code==='NETWORK' || e.status>=500){
    const saved=savedBulk(f,pending.operation_id);
    if(saved)return saved;
   }
   throw e;
  }
  return finishBulk(f,pending.operation_id,result);
 }
 async function readAction(f,slot,operationId){
  const result=await api.request(base(f)+'/wardrobe-operations/'+encodeURIComponent(operationId),json('GET'));
  clearAction(f,slot,operationId,result);
  return result;
 }
 function actionGarment(result){
  const item=(result.results||[])[0];
  if(item && item.status==='success')return item.garment;
  throw Object.assign(new Error(item && item.error && item.error.message || '操作已核实未执行，请重新核对后操作'),{code:item && item.error && item.error.code || 'NOT_EXECUTED'});
 }
 return {
  list(f,filters={}){const query=Object.entries(filters).filter(([,v])=>v!==null && v!==undefined && v!=='').map(([k,v])=>encodeURIComponent(k)+'='+encodeURIComponent(v)).join('&');return api.request(base(f)+'/garments'+(query?'?'+query:''));},
  get(f,id){return api.request(base(f)+'/garments/'+encodeURIComponent(id));},
  update(f,id,payload){return api.request(base(f)+'/garments/'+encodeURIComponent(id),json('PUT',payload));},
  owners(f,id,payload){return api.request(base(f)+'/garments/'+encodeURIComponent(id)+'/owners',json('PUT',payload));},
  transfer(f,id,payload){return api.request(base(f)+'/garments/'+encodeURIComponent(id)+'/transfer',json('POST',payload));},
  async action(f,id,action,payload){
   const slot='wardrobe-action:'+action+':'+id,pending=session.read(f,slot);
   if(pending){
    const {operation_id,...original}=pending;
    // Only an identical retry can use this receipt. Leave changed inputs for explicit recovery.
    if(JSON.stringify(original)!==JSON.stringify(payload))throw unknown();
    return actionGarment(await readAction(f,slot,operation_id));
   }
   const operation_id=session.mutationKey(f,slot,payload),body={...payload,operation_id};
   session.write(f,slot,body);
   let garment;
   try{
    garment=await api.request(base(f)+'/garments/'+encodeURIComponent(id)+'/'+action,{...json('POST',body),idempotencyKey:operation_id});
   }catch(e){
    if(['NETWORK','STALE'].includes(e.code) || e.status>=500)throw unknown();
    if(['OPERATION_NOT_EXECUTED','NOT_EXECUTED'].includes(e.code))return actionGarment(await readAction(f,slot,operation_id));
    clearAction(f,slot,operation_id);
    throw e;
   }
   clearAction(f,slot,operation_id,{operation_id,status:'completed',results:[{id,status:'success',kind:'existing',garment,error:null}]});
   return garment;
  },
  async queryAction(f,id,action){
   const slot='wardrobe-action:'+action+':'+id,pending=session.read(f,slot);
   if(!pending)return session.read(f,slot+':result') || {status:'not_pending',results:[]};
   return readAction(f,slot,pending.operation_id);
  },
  async resolveAction(f,id,action){
   const slot='wardrobe-action:'+action+':'+id,pending=session.read(f,slot);
   if(!pending)throw new Error('没有待核实操作');
   const result=await api.request(base(f)+'/garments/'+encodeURIComponent(id)+'/'+action+'/resolve',json('POST',pending));
   clearAction(f,slot,pending.operation_id,result);
   return result;
  },
  async bulk(f,action,items,state){
   const pending=session.read(f,bulkSlot);
   if(pending)return readBulk(f,pending.operation_id,false);
   const body={action,items,...(state?{state}:{})};
   const operation_id=session.mutationKey(f,bulkSlot,body);
   const payload={operation_id,...body};
   session.write(f,bulkSlot,payload);
   let result;
   try{result=await api.request(base(f)+'/garments/bulk',json('POST',payload));}
   catch(e){
    if(['NETWORK','STALE'].includes(e.code) || e.status>=500)throw unknown('提交结果尚待核实，请查询原操作。');
    clearAction(f,bulkSlot,operation_id);
    throw e;
   }
   return finishBulk(f,operation_id,result);
  },
  resolveBulk(f,expectedId){return readBulk(f,expectedId,true);},
  queryBulk(f,expectedId){return readBulk(f,expectedId,false);}
 };
}
module.exports={createWardrobe};
