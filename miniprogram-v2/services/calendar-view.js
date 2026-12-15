const {styles}=require('./forms');
function monthRange(month){if(!/^\d{4}-(0[1-9]|1[0-2])$/.test(month || ''))throw new Error('请选择有效月份');const [y,m]=month.split('-').map(Number),last=new Date(Date.UTC(y,m,0)).getUTCDate();return {start_date:month+'-01',end_date:month+'-'+last};}
function monthGrid(month,plans=[],today=''){
 const range=monthRange(month),start=new Date(range.start_date+'T12:00:00Z');
 const days=Number(range.end_date.slice(-2)),cells=[],totals=new Map();
 for(const plan of plans){
   const counts=totals.get(plan.target_date) || {count:0,cancelled:0};
   if(plan.status==='cancelled')counts.cancelled++;else counts.count++;
   totals.set(plan.target_date,counts);
 }
 for(let i=0;i<start.getUTCDay();i++)cells.push({key:'before-'+i,date:'',day:''});
 for(let day=1;day<=days;day++){
   const date=month+'-'+String(day).padStart(2,'0');
   cells.push({key:date,date,day,...(totals.get(date)||{count:0,cancelled:0}),today:today===date});
 }
 while(cells.length%7)cells.push({key:'after-'+cells.length,date:'',day:''});
 return cells;
}
function planView(plan,children=[]){const child=children.find(c=>String(c.id)===String(plan.child_id));return {...plan,childName:child && child.nickname || '宝贝',statusLabel:plan.status==='cancelled'?'已撤销':'已选方案',mainSummary:(plan.main_items || []).map(i=>i.name || '衣物').join('、'),backupLabel:plan.backup && plan.backup.mode!=='none'?'带备用':'无备用'};}
const reasons=[{key:'skip',label:'暂不说明'},{key:'aesthetic',label:'款式与风格'},{key:'comfort',label:'穿着舒适'},{key:'washing',label:'衣物待洗'},{key:'missing',label:'暂时找不到'},{key:'too_small',label:'衣物偏小'}];
function inferredView(profile={}){return (profile.inferred_tags || []).map(tag=>({...tag,label:(styles.find(s=>s.key===tag.style)||{}).label || tag.style,canAccept:!['negative','dislike','avoid'].includes(tag.direction) && !(tag.weight<0) && !(profile.styles || []).includes(tag.style),directionLabel:tag.direction==='negative' || tag.direction==='dislike' || tag.direction==='avoid' || tag.weight<0?'可能不喜欢':'可能喜欢',evidence:(tag.evidence || []).map(e=>({...e,signalLabel:e.signal==='selection'?'选定方案':e.signal==='like'?'喜欢':'不喜欢',reasonLabel:e.reason==='selection'?'较弱依据':(reasons.find(r=>r.key===e.reason)||{}).label || e.reason,dateLabel:(e.created_at || '').slice(0,10)}))}));}
function reuseChanges(source,result){const current=new Map((result.context && result.context.garments || []).map(g=>[String(g.garment_id || g.id),g]));const rows=[...(source.main_items || []),...(source.backup && source.backup.items || [])];const seen=new Set();return rows.filter(i=>!seen.has(String(i.garment_id || i.id)) && seen.add(String(i.garment_id || i.id))).map(i=>{const g=current.get(String(i.garment_id || i.id));return {id:String(i.garment_id || i.id),name:i.name || '衣物',sourceVersion:i.version || i.expected_version,currentVersion:g && (g.version || g.expected_version),changed:!!g && (g.version || g.expected_version)!==(i.version || i.expected_version),unavailable:!g || g.eligible===false,currentName:g && g.name || '',message:!g?'已不在孩子当前衣橱':g.eligible===false?g.eligibility_reason || '当前不能使用':g.name || '当前资料'};}).filter(i=>i.changed || i.unavailable);}
module.exports={monthRange,monthGrid,planView,reasons,inferredView,reuseChanges};
