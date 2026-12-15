// Keep slots free for interactive requests and stop scheduling off-screen photos.
async function forEachPhoto(items, current, visit) {
  let next = 0;
  async function worker() {
    while (next < items.length && current()) {
      const index = next++;
      await visit(items[index], index);
    }
  }
  await Promise.all(Array.from({ length: Math.min(items.length, 4) }, worker));
}
// One thumbnail can represent multiple garments from a single intake photo.
async function loadPieces(page, field, current, media, generation) {
  const draft=page.data[field];
  const paths=new Map();
  for(const [key,items] of [['main_items',draft.main_items],['backup.items',draft.backup && draft.backup.items]]){
    (items || []).forEach((item,index)=>{
      if(!item.asset_id)return;
      const list=paths.get(item.asset_id)||[];
      list.push(field+'.'+key+'['+index+']');
      paths.set(item.asset_id,list);
    });
  }
  await forEachPhoto([...paths.keys()],current,async asset=>{
    const patch={};
    try{
      const image=await media.image(page.familyId,asset,{thumbnail:true});
      if(!current())return;
      for(const key of paths.get(asset)){patch[key+'.image']=image;patch[key+'.imageError']=false;}
    }catch(e){
      if(page.handleAccessError(e,generation)||!current())return;
      patch.imageMessage='部分照片加载失败，可点开查看原图。';
      for(const key of paths.get(asset)){patch[key+'.image']='';patch[key+'.imageError']=true;}
    }
    page.setData(patch);
  });
}
module.exports = { forEachPhoto, loadPieces };
