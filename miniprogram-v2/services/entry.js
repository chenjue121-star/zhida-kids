const {needsConsent}=require('./privacy');

// Selecting a family changes the context epoch. Check the page and session
// before committing the selection, then route in the same synchronous step.
async function resolveEntry({session,api,context,privacy}, {current=()=>true,open}={}) {
  const finish=(target,commit)=>{
    if(!current())return;
    if(commit)commit();
    if(open)open(target);
    return target;
  };
  if(session.token() && privacy) {
    const status=await privacy.status();
    if(!current())return;
    if(needsConsent(status))return finish('privacy');
  }
  if(session.pending())return finish(session.token()?'invitation':'login');
  if(!session.token())return finish('onboarding');
  const me=await api.request('/me');
  if(!current())return;
  if(!me || !Array.isArray(me.families))throw new Error('暂时无法确认家庭资料，请重试。');
  const families=me.families;
  if(!families.length)return finish('onboarding',()=>session.write('_','families',[]));
  const selectedId=session.read('_','family');
  const preferred=families.find(item=>item.id===selectedId);
  let family=preferred || families[0];
  const childrenFor=f=>api.request('/families/'+encodeURIComponent(f.id)+'/children');
  let children=await childrenFor(family);
  if(!preferred && !children.length) {
    for(const candidate of families.slice(1)) {
      if(!current())return;
      const list=await childrenFor(candidate);
      if(list.length){family=candidate;children=list;break;}
    }
  }
  return finish('home',()=>{
    session.write('_','families',families);
    session.write('_','family',family.id);
    session.write(family.id,'children',children);
    const previous=session.read(family.id,'child');
    const child=children.find(item=>item.id===previous) || children[0];
    if(child)session.write(family.id,'child',child.id);
    else if(session.remove)session.remove(family.id,'child');
    context.select({familyId:family.id,childId:child?child.id:null});
  });
}
module.exports={resolveEntry};
