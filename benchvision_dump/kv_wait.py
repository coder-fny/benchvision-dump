"""Offline Decode queue views over the report's existing Prometheus series."""

PANEL = """
<div id="kvWait" hidden>
<div class="row"><h3>Decode 等待队列</h3>
<div style="display:flex;flex-wrap:wrap;gap:8px">
<select id="waitRank" aria-label="Decode 并行实例"></select>
<select id="waitMode" aria-label="等待拆分口径"></select></div></div>
<p id="waitLegend" style="display:flex;flex-wrap:wrap;gap:18px"></p>
<div id="waitPlot">正在读取等待采样…</div>
<p id="waitSummary"></p>
<p>单位为请求数。KV 阶段与调度原因分别描述同一队列，不能相加。等待完成通知包含传输中的请求，不能据此推算网络耗时。缺测不补零。</p>
</div>
"""

JS = r"""
function waitIndex(source){
 const entries=[],ranks=new Set()
 for(const [key,ref] of Object.entries(source)){
  const [node,label]=key.split(' / ')
  const metric=label?.split('{')[0].replace(/^vllm:/,'')
  if(!['num_requests_waiting','num_requests_waiting_by_reason','num_requests_kv_fetch_by_stage','num_requests_running'].includes(metric))continue
  const tags=Object.fromEntries(Array.from(label.matchAll(/(\w+)="((?:\\.|[^"\\])*)"/g),m=>[m[1],m[2]]))
  const rank=node+' / DP '+(tags.engine??tags.dp_rank??'')
  ranks.add(rank)
  if(metric==='num_requests_running')continue
  const mode=metric==='num_requests_waiting'?'total':metric==='num_requests_waiting_by_reason'?'reason':'stage'
  const field=mode==='total'?'waiting':tags[mode]
  if(field)entries.push({node,rank,mode,field,ref})
 }
 return {entries,ranks:[...ranks].sort(new Intl.Collator('en',{numeric:true}).compare)}
}

// Engines on one endpoint share exact scrape timestamps. Different endpoints
// may have slight jitter, so match samples once within half a period.
function waitRows(entries,ranks,period){
 const times=new Map()
 for(const {rank,node,field,values} of entries){
  if(!times.has(node))times.set(node,new Map())
  const rows=times.get(node)
  for(const [t,v] of values){
   if(!rows.has(t))rows.set(t,new Map())
   const row=rows.get(t),key=rank+'|'+field
   row.set(key,row.has(key)?null:v)
  }
 }
 const fields=[...new Set(entries.map(e=>e.field))]
 const queues=[...times].map(([node,rows])=>[...rows].sort((a,b)=>a[0]-b[0]).map(([t,row])=>({t,row})))
 const result=[],offsets=queues.map(()=>0)
 while(true){
  const next=queues.map((q,i)=>q[offsets[i]])
  const t=Math.min(...next.map(p=>p?.t??Infinity))
  if(!Number.isFinite(t))break
  const row=new Map()
  next.forEach((p,i)=>{
   if(p&&p.t-t<=period/2){
    for(const [k,v] of p.row)row.set(k,v)
    offsets[i]++
   }
  })
  const values=Object.create(null)
  for(const field of fields){
   const vs=ranks.map(rank=>row.get(rank+'|'+field))
   values[field]=vs.every(Number.isFinite)?vs.reduce((a,b)=>a+b,0):null
  }
  result.push([t,values])
 }
 return result
}

function initWait(){
 const {entries,ranks}=waitIndex(raw.D||{})
 const modes={stage:'按 KV 阶段',reason:'按调度原因'}
 const mode=$('waitMode'),select=$('waitRank')
 for(const [key,label] of Object.entries(modes)){
  if(entries.some(e=>e.mode===key))mode.add(new Option(label,key))
 }
 if(!mode.length)return false
 $('kvWait').hidden=false
 select.add(new Option('所有 DP 汇总 · '+ranks.length,''))
 for(const rank of ranks)select.add(new Option(rank,rank))
 const labels={waiting:'Waiting 总数',waiting_to_start:'等待发起 KV',in_progress:'已发起，等待完成通知',
  completed_waiting:'完成待调度',capacity:'capacity · 容量限制',deferred:'deferred · 暂缓调度'}
 const colors=['#173d54','#ce7819','#008a73','#7858b5','#ab4861','#3679bd']
 const period=ctx.interval||1
 function draw(){
  const chosen=entries.filter(e=>(e.mode==='total'||e.mode===mode.value)&&(!select.value||e.rank===select.value))
  const fields=[...new Set(chosen.map(e=>e.field))]
  const order=Object.keys(labels)
  fields.sort((a,b)=>(order.includes(a)?order.indexOf(a):99)-(order.includes(b)?order.indexOf(b):99))
  const rows=waitRows(chosen,select.value?[select.value]:ranks,period)
  const groups=fields.map(field=>{
   const g=[]
   for(const [t,values] of rows){
    const prev=g.at(-1)?.[0]
    if(t-prev>period*2.5)g.push([(t+prev)/2,null,'采样缺口',prev,t])
    g.push([t,values[field]])
   }
   return g
  })
  const names=fields.map(k=>Object.hasOwn(labels,k)?labels[k]:k)
  $('waitLegend').replaceChildren(...names.map((label,i)=>{
   const span=document.createElement('span')
   span.style.color=colors[i%colors.length]
   span.textContent='━ '+label
   return span
  }))
  plot('waitPlot',groups,names,colors)
  function summarize(){
   const visible=rows.filter(([t])=>!timeRange||t>=timeRange[0]&&t<=timeRange[1])
   const complete=visible.filter(([,v])=>fields.every(f=>Number.isFinite(v[f])))
   const parts=fields.filter(f=>f!=='waiting')
   const mismatch=complete.filter(([,v])=>v.waiting!==parts.reduce((sum,k)=>sum+v[k],0))
   const means=fields.map((f,i)=>names[i]+' '+(complete.reduce((s,[,v])=>s+v[f],0)/complete.length).toFixed(2))
   $('waitSummary').textContent='当前窗口 · 有效采样 '+complete.length+' / '+visible.length+
    (complete.length?'　均值　'+means.join('　'):'')+
    (fields.includes('waiting')&&parts.length&&mismatch.length?'　分项与总数不一致 '+mismatch.length+' 个点，保留原值。':'')
  }
  summarize()
  if(timeViews.has('waitPlot'))timeViews.get('waitPlot').redraw=draw
 }
 async function load(){
  try{
   const blocks=new Map()
   for(const e of entries){
    if(Array.isArray(e.ref)){e.values=e.ref;continue}
    const {block,pos}=e.ref
    if(!blocks.has(block)){
     const stream=binaryBlock($('series-'+block)).stream().pipeThrough(new DecompressionStream('gzip'))
     blocks.set(block,expandSeries(await new Response(stream).json()))
    }
    e.values=blocks.get(block)[pos]
   }
  }catch{
   $('waitPlot').textContent='无法解压等待指标，请使用支持 DecompressionStream 的新版浏览器。'
   return
  }
  select.onchange=mode.onchange=draw
  draw()
  watchWidth($('waitPlot'),draw)
 }
 if(window.IntersectionObserver){
  const observer=new IntersectionObserver(items=>{
   if(items.some(e=>e.isIntersecting)){observer.disconnect();load()}
  },{rootMargin:'300px'})
  observer.observe($('kvWait'))
 }else load()
 return true
}
"""
