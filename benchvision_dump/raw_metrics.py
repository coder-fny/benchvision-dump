"""Offline Prometheus series explorer for the HTML report."""

PANEL = """
<div class="explorer">
 <aside>
  <input type="search" id="rawSearch" placeholder="搜索指标，如 排队 / cache" aria-label="搜索指标">
  <div class="row"><small id="rawCount"></small><label><input type="checkbox" id="rawChanged"> 仅看有变化</label></div>
  <div id="rawList"></div>
 </aside>
 <div id="rawView">
  <div class="row"><strong id="rawTitle"></strong><button id="rawReset">重置筛选</button></div>
  <div id="rawFilters"></div>
  <div class="row"><small id="rawInfo"></small><div class="switch" id="rawMode">
   <button class="active" aria-pressed="true">原值</button><button aria-pressed="false">每秒速率</button>
  </div></div>
  <div id="rawLegend"></div>
  <div id="rawplot"></div>
  <div class="row"><small id="rawStatus" aria-live="polite"></small><div><button id="rawFirst">选前 8 条</button><button id="rawNone">清空选择</button></div></div>
  <div class="scroll"><table><thead><tr><th>对比序列</th><th>样本</th><th>首值</th><th>末值</th><th>差值</th><th>峰值</th></tr></thead><tbody id="rawRows"></tbody></table></div>
  <p>勾选序列进行对比，悬停查看采样值。表格保留原值，点击序列名称可查看完整标签。</p>
 </div>
 <p id="rawEmpty" hidden>没有匹配的指标。<button id="rawClear">清除筛选</button></p>
</div></div></section>"""

CSS = """<style>
.explorer{display:grid;grid-template-columns:clamp(230px,26%,300px) minmax(0,1fr);gap:20px;margin-top:14px}
.explorer aside{min-width:0;border-right:1px solid #dfe8eb;padding-right:15px;font-size:13px}
#rawMode[hidden]{display:none}
#rawSearch{width:100%;margin:0 0 8px}
.explorer input{accent-color:#008a73;vertical-align:middle}
#rawList{max-height:550px;overflow:auto;margin-top:8px}
#rawList button{width:100%;display:block;text-align:left;padding:9px 10px;overflow-wrap:anywhere;color:#25444e}
#rawList button.active{background:#e6f5f1;color:#006d5b;box-shadow:inset 3px 0 #008a73}
#rawList small{display:block;font:12px/1.5 monospace;margin-top:2px}
#rawTitle{overflow-wrap:anywhere}
#rawFilters{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;font-size:13px;margin:6px 0 12px;color:#526975;overflow-wrap:anywhere}
#rawFilters label{max-width:100%}
#rawFilters select{max-width:min(175px,100%);padding:5px;margin-left:5px;color:#183942}
#rawplot svg{min-width:0}
#rawView .scroll{max-height:248px}
#rawView th{position:sticky;top:0;background:#f3f7f8;z-index:1}
#rawView td{padding:6px 10px}
#rawLegend{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px}
#rawLegend button{background:#f1f5f6;color:#294652;padding:3px 8px;font-size:12px;overflow-wrap:anywhere}
#rawLegend button:hover{background:#e1eeeb}
#rawRows details{margin:0;padding:0;border:0;display:inline-block;vertical-align:middle;max-width:320px;white-space:normal;overflow-wrap:anywhere}
#rawRows summary{cursor:pointer;padding:0;margin:0;font-size:13px}
#rawRows input{margin-right:7px;cursor:pointer}
#rawLegend i,#rawRows i{display:inline-block;width:15px;height:3px;margin:0 7px 3px 0}
@media(max-width:850px){.explorer{grid-template-columns:minmax(0,1fr)}.explorer aside{padding:0;border:0}#rawList{max-height:155px}}
</style>"""

JS = r"""
const exploreRaw=(()=>{
 const aliases={
  num_requests_running:'运行中请求',num_requests_waiting:'排队请求',num_requests_waiting_by_reason:'排队原因',
  kv_cache_usage_perc:'KV 缓存使用率',gpu_cache_usage_perc:'显存缓存使用率',request_success_total:'成功请求',
  prompt_tokens_total:'输入 Token',generation_tokens_total:'输出 Token',num_preemptions_total:'抢占次数',
  prefix_cache_hits_total:'前缀缓存命中',prefix_cache_queries_total:'前缀缓存查询',
  admission_rejections_total:'拒绝请求',spec_decode_num_accepted_tokens_total:'投机解码接收 Token'
 }
 const priorities=Object.keys(aliases)
 const short=name=>name.replace(/^vllm:/,'')
 const rank=name=>priorities.includes(short(name))?priorities.indexOf(short(name)):100
 const order=new Intl.Collator('en',{numeric:true}).compare
 const memo=new Map()
 let role,metric='',series=[],selected=new Set(),rate=false,filters=new Map()
 function index(r){
  if(memo.has(r))return memo.get(r)
  const result=new Map()
  const sides=r==='both'?['P','D']:[r]
  for(const side of sides)for(const [key,values] of Object.entries(raw[side])){
   const [node,label=key]=key.split(/ \/ (.*)/s)
   const name=label.split('{')[0], tags=new Map([['节点',node]])
   for(const [,k,v] of label.matchAll(/(\w+)="((?:\\.|[^"\\])*)"/g))tags.set(k,v)
   if(!result.has(name))result.set(name,[])
   result.get(name).push({side,key,tags,values,varies:values.varies})
  }
  memo.set(r,result)
  return result
 }
 function changed(s){return s.varies??=s.values.some(p=>p[1]!==s.values[0][1])}
 function list(){
  const terms=$('rawSearch').value.trim().toLowerCase().split(/\s+/)
  const choices=[]
  for(const [name,items] of index(role)){
   const text=(name+' '+(aliases[short(name)]||'')).toLowerCase()
   const matches=items.filter(s=>(!$('rawChanged').checked||changed(s))&&terms.every(t=>text.includes(t)||s.key.toLowerCase().includes(t)))
   if(matches.length)choices.push([name,matches])
  }
  choices.sort(([a],[b])=>rank(a)-rank(b)||order(a,b))
  $('rawCount').textContent=choices.length+' 个指标'
  $('rawView').hidden=!choices.length
  $('rawEmpty').hidden=!!choices.length
  $('rawList').replaceChildren()
  if(!choices.length){generation++;series=[];selected.clear();hideTip();return}
  function choose(name,items){
   if(metric!==name){filters.clear();rate=false}
   metric=name
   for(const b of $('rawList').children)b.setAttribute('aria-pressed',b.classList.toggle('active',b.dataset.name===name))
   $('rawTitle').textContent=name
   const dims=new Map()
   for(const s of items)for(const [k,v] of s.tags){
    if(!dims.has(k))dims.set(k,new Set())
    dims.get(k).add(v)
   }
   $('rawFilters').replaceChildren()
   for(const [k,v] of filters)if(!dims.get(k)?.has(v))filters.delete(k)
   if(!items.some(s=>[...filters].every(([k,v])=>s.tags.get(k)===v)))filters.clear()
   for(const [k,values] of dims){
    const label=document.createElement('label')
    label.textContent=k==='engine'?'引擎':k==='model_name'?'模型':k
    if(values.size===1&&items.every(s=>s.tags.has(k)))label.append(' · '+[...values][0])
    else{
     const select=document.createElement('select')
     select.add(new Option('全部',''))
     for(const v of [...values].sort(order))select.add(new Option(v||'(空)',v))
     if(filters.has(k))select.value=filters.get(k)
     select.onchange=()=>{if(select.selectedIndex)filters.set(k,select.value);else filters.delete(k);apply()}
     label.append(select)
    }
    $('rawFilters').append(label)
   }
   function apply(){
    series=items.filter(s=>[...filters].every(([k,v])=>s.tags.get(k)===v)).sort((a,b)=>order(a.key,b.key))
    const varying=[...dims.keys()].filter(k=>k!=='节点'&&series.some(s=>s.tags.get(k)!==series[0].tags.get(k)))
    for(const s of series)s.title=[role==='both'&&!s.tags.get('节点').startsWith(s.side)?s.side+' / '+s.tags.get('节点'):s.tags.get('节点'),...varying.map(k=>(k==='engine'?'引擎 ':k+'=')+(s.tags.get(k)??'—'))].join(' · ')
    first()
   }
   apply()
  }
  for(const [name,items] of choices){
   const b=document.createElement('button'),caption=document.createElement('small')
   b.dataset.name=name
   b.textContent=aliases[short(name)]||short(name)
   caption.textContent=(aliases[short(name)]?short(name)+' · ':'')+items.length+' 条'
   b.append(caption);b.onclick=()=>choose(name,items);$('rawList').append(b)
  }
  choose(...(choices.find(([name])=>name===metric)||choices[0]))
  const host=$('rawList'),active=host.querySelector('.active')
  host.scrollTop=active.getBoundingClientRect().top-host.getBoundingClientRect().top+host.scrollTop
 }
 let generation=0
 const cache=new Map()
 async function unpack(id){
  if(!cache.has(id)){
   if(cache.size>=4)cache.delete(cache.keys().next().value)
   const input=binaryBlock($('series-'+id)).stream().pipeThrough(new DecompressionStream('gzip'))
   cache.set(id,new Response(input).json().then(expandSeries))
  }
  return cache.get(id)
 }
 async function first(){
  const ticket=++generation
  const current=series
  if(current.some(s=>!Array.isArray(s.values))){
   series=[]
   selected.clear()
   $('rawRows').replaceChildren()
   $('rawLegend').replaceChildren()
   $('rawplot').textContent='正在读取采样…'
   try{
    const loaded=new Map()
    for(const id of new Set(current.map(s=>s.values.block))){
     loaded.set(id,await unpack(id))
     if(ticket!==generation)return
    }
    series=current.map(s=>({...s,values:loaded.get(s.values.block)[s.values.pos]}))
   }catch{
    if(ticket===generation)$('rawplot').textContent='无法读取压缩采样，请使用支持 DecompressionStream 的新版浏览器。'
    return
   }
  }
  const initial=role==='both'?['P','D'].flatMap(r=>series.filter(s=>s.side===r).slice(0,4)):[]
  selected=new Set([...new Set([...initial,...series])].slice(0,8))
  $('rawRows').replaceChildren()
  $('rawView').querySelector('.scroll').scrollTop=0
  series.forEach(s=>{
   const tr=$('rawRows').insertRow(),cell=tr.insertCell(),box=document.createElement('input')
   box.type='checkbox';box.setAttribute('aria-label',s.title)
   box.onchange=()=>{if(box.checked)selected.add(s);else selected.delete(s);draw()}
   const detail=document.createElement('details'),summary=document.createElement('summary')
   summary.textContent=s.title
   detail.append(summary,document.createTextNode(s.key))
   cell.append(box,document.createElement('i'),detail)
   const a=s.values,start=a[0][1],end=a.at(-1)[1]
   for(const v of [a.length,start,end,end-start,a.reduce((m,p)=>Math.max(m,p[1]),-Infinity)]){
    const td=tr.insertCell();td.textContent=v.toLocaleString('en-US',{maximumSignificantDigits:7});td.title=String(v)
   }
  })
  draw()
 }
 function draw(){
  const lines=[...selected]
  const counter=/_(total|count|sum|bucket)$/.test(metric)
  $('rawMode').hidden=!counter
  for(const [i,b] of [...$('rawMode').children].entries())b.setAttribute('aria-pressed',b.classList.toggle('active',rate===!!i))
  $('rawInfo').textContent=rate?'每秒增量 · 跳过回退或重复时间点':counter?'计数器 · 累计读数':'原始采样值'
  $('rawStatus').textContent='已选 '+lines.length+' / '+series.length+' 条 · 最多对比 8 条'
  $('rawFirst').textContent=series.length>8?'默认选择':'全选'
  $('rawLegend').replaceChildren(...lines.map((s,i)=>{
   const b=document.createElement('button'),swatch=document.createElement('i')
   swatch.style.background=palette[i]
   b.append(swatch,s.title+'  ×')
   b.title='移除 '+s.key
   b.onclick=()=>{selected.delete(s);draw()}
   return b
  }))
  for(const [i,tr] of [...$('rawRows').rows].entries()){
   const j=lines.indexOf(series[i]),box=tr.querySelector('input')
   box.checked=j>=0;box.disabled=j<0&&lines.length>=8
   tr.querySelector('i').style.background=palette[j]||'#dfe8eb'
  }
  if(!lines.length){hideTip();$('rawplot').textContent=series.length?'请在下表勾选序列':'没有符合筛选条件的序列';return}
  const groups=lines.map(({values:a})=>markGaps(rate?a.slice(1).map(([t,v],i)=>{
   const [prev,base]=a[i]
   return [t,t>prev&&v>=base&&(!step||t-prev<=step*1.5)?(v-base)/(t-prev):null]
  }):a,step))
  plot('rawplot',groups,lines.map(s=>s.title),palette)
 }
 $('rawSearch').oninput=$('rawChanged').onchange=list
 $('rawClear').onclick=$('rawReset').onclick=()=>{
  $('rawSearch').value='';$('rawChanged').checked=false;filters.clear();rate=false;list()
 }
 $('rawNone').onclick=()=>{selected.clear();draw()}
 $('rawFirst').onclick=()=>{if(series.length)first()}
 ;[...$('rawMode').children].forEach((b,i)=>b.onclick=()=>{rate=!!i;draw()})
 watchWidth($('rawplot'),()=>{if(series.length)draw()})
 return r=>{role=r;filters.clear();list()}
})()
"""
