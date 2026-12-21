const by=id=>document.getElementById(id)
const esc=v=>String(v??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]))
const icon=(k,n=17,fill='none')=>'<svg width="'+n+'" height="'+n+'" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="'+fill+'">'+icons[k]+'</svg>'
document.querySelectorAll('[data-icon]').forEach(el=>el.innerHTML=icon(el.dataset.icon))
let rows=[],visible=[],token='',directories=[],picker=false,page=1,sort='date',sign=-1,view='全部报告',filter={},timer,loading=false
const chosen=new Set(),lookup=id=>rows.find(r=>r.id===id),modal=by('modal')
by('mode').value='unique'
const unique=()=>by('mode').value==='unique'
const copies=new Map()
function changeMode(){

 localStorage.setItem('hub-mode',by('mode').value)
 rebuildCatalog()
 page=1;draw()
}
let catalog=[]
let categories=[],category='*'
const categoryName=r=>categories.find(c=>c.id===r.category)?.name||'未分类'
// Match the saved file state before choosing the newest copy of each run.
const markedRows=key=>unique()?[...copies.values()].map(files=>files.find(f=>f[key])).filter(Boolean):rows.filter(r=>r[key])
const archiveRows=()=>markedRows('archived')
const currentRows=(v=view)=>v==='已归档'?archiveRows():v==='我的收藏'?markedRows('star'):catalog
function classify(r,files){
 const text=files.map(f=>[f.name,f.focus,f.source,f.local_path].join(' ')).join(' ').toLowerCase()
 const n=number(r.n)
 const out=(stage,reason)=>Object.assign(r,{stage,reason})
 r.dsv=/^(?:deepseek|ds)v41(?!\d)/i.test(r.model.replace(/[\s._-]/g,''))
 if(files.some(f=>f.profile)||/(?:^|[\s/_.-])(?:prof|profile|profiling|profiler|trace)(?:\d|[\s/_.-]|$)|性能采样/.test(text))return out('性能采样','发现性能采样标记')
 if(/warmup|warm[-_. ]|预热/.test(text))return out('预热','发现预热标记')
 if(/(?:^|[\s/_.-])(?:sample|smoke|trial|debug|demo|test|probe|dummy|sim|fake)(?:\d|[\s/_.-]|$)|冒烟|试跑|模拟/.test(text)||/模拟/.test(r.topology))return out('试跑','示例、采样或试跑标记')
 if(/(?:^|[\s/_.-])(?:grid|fine|confirm\d*|rate|sweep)(?:[\s/_.-]|$)|并发与到达率扫描|并发复测/.test(text))return out('参数扫描','扫描或候选参数复测')
 if(number(r.failed)>0||number(r.planned)>0&&number(r.planned)!==n)return out('未完成','请求有失败或成功数与计划不一致')
 if(!n||number(r.planned)!==n)return out('待确认','缺少成功数或计划请求数')
 if(![r.q,r.tt].every(v=>number(v)>0))return out('待确认','缺少吞吐或首 token 延迟')
 return out('已完成','成功数与计划数相符，未识别到预热或试跑标记')
}
function focusBar(){
 const root=by('focusBar')
 root.hidden=view!=='已归档'
 if(root.hidden)return
 const files=archiveRows()
 root.replaceChildren()
 for(const c of [{id:'*',name:'全部'},{id:'',name:'未分类'},...categories]){
  const b=document.createElement('button')
  b.className=c.id===category?'active':''
  b.innerHTML=esc(c.name)+' <small>'+(c.id==='*'?files.length:files.filter(f=>(f.category||'')===c.id).length)+'</small>'
  b.onclick=()=>{category=c.id;page=1;draw()}
  root.append(b)
 }
 root.insertAdjacentHTML('beforeend','<div class="grow"></div><button class="accent" onclick="categoryDialog()">＋ 新建分类</button>')
 if(category&&category!=='*')root.insertAdjacentHTML('beforeend','<button onclick="categoryDialog(true)">管理分类</button>')
}
async function submitCategory(change){
 const status=by('categoryError')
 try{
  const data=await post('/categories',JSON.stringify(change))
  if(change.ids?.length)for(const id of change.ids)chosen.delete(id)
  if(view==='已归档'){category=change.action==='remove'?'':data.category;page=1}
  update(data);modal.close()
  toast(change.ids?.length?'已将 '+change.ids.length+' 份报告归入「'+(categories.find(c=>c.id===data.category)?.name||'未分类')+'」':change.action==='remove'?'已删除分类，报告保留在未分类':'已保存分类')
 }catch(e){status.textContent=e.message}
}
function categoryDialog(editing=false){
 const current=categories.find(c=>c.id===category)
 show(editing?'管理分类':'新建分类','<form id="categoryForm"><label for="categoryName">分类名称</label><input id="categoryName" maxlength="40" required placeholder="例如 DSV4.1 · 单 P 基线"><p role="alert" id="categoryError"></p><div class="row actions">'+(editing?'<button type="button" id="removeCategory">删除分类</button>':'')+'<div class="grow"></div><button class="btn green">保存</button></div></form>')
 if(editing){
  by('categoryName').value=current.name
  by('removeCategory').onclick=()=>{if(confirm('删除「'+current.name+'」？该分类下的报告会移到未分类，原文件和备注均保留。'))submitCategory({action:'remove',category:current.id})}
 }
 by('categoryName').focus()
 by('categoryForm').onsubmit=e=>{e.preventDefault();submitCategory({action:editing?'rename':'create',category:editing?current.id:'',name:by('categoryName').value})}
}
function moveReports(ids){
 const files=ids.map(lookup),existing=files.every(r=>r.archived)
 show(existing?'移动分类':'归档到分类','<p>已选 '+ids.length+' 份报告，包含跨页选择。原始 HTML 保持不变。</p><form id="categoryForm"><label for="destination">目标分类</label><select id="destination"><option value="">未分类</option>'+categories.map(c=>'<option value="'+c.id+'">'+esc(c.name)+'</option>').join('')+'<option value="+">＋ 新建分类</option></select><input id="categoryName" maxlength="40" placeholder="输入新分类名称"><p role="alert" id="categoryError"></p><div class="row actions"><div class="grow"></div><button class="btn green">'+(existing?'确认移动':'确认归档')+'</button></div></form>')
 const dest=by('destination'),name=by('categoryName')
 dest.value=files.length===1&&files[0].category||(!categories.length?'+':'')
 dest.onchange=()=>{name.hidden=dest.value!=='+';name.required=!name.hidden;if(!name.hidden)name.focus()}
 dest.onchange()
 by('categoryForm').onsubmit=e=>{e.preventDefault();submitCategory(dest.value==='+'?{action:'create',name:name.value,ids}:{action:'assign',category:dest.value,ids})}
}
function rebuildCatalog(){
 catalog=unique()?[...copies.values()].map(files=>files[0]):rows
 const candidates=currentRows()
 const selectedByCode=new Map(candidates.map(r=>[r.code,r]))
 for(const id of [...chosen]){
  const r=lookup(id)
  const match=r&&(unique()?selectedByCode.get(r.code):r)
  if(!match||(view==='我的收藏'?!match.star:(view==='已归档')!==!!match.archived))chosen.delete(id)
  else if(match!==r){chosen.delete(id);chosen.add(match.id)}
 }
 by('model').innerHTML=options(currentRows().map(model),by('model').value,'全部模型')
}
async function copyCode(id){
 const code=lookup(id).code
 try{await navigator.clipboard.writeText(code);toast('已复制报告编码')}
 catch{prompt('报告编码',code)}
}
function versions(r){
 const files=copies.get(r.code)
 return `<div class="codebox"><button class="accent" onclick="copyCode('${r.id}')">复制编码</button><code>${esc(r.code)}</code></div>
 ${files.length>1?`<details class="versions"><summary>同一编码的 ${files.length} 份文件 · 查看版本</summary>
 ${files.map(f=>`<div><span>${f.id===r.id?'当前 · ':''}${f.archived?'已归档 · ':''}${(f.size/1024**2).toFixed(2)} MiB · ${new Date(f.mtime*1000).toLocaleString('zh-CN')}</span>
 <a href="/open/${f.id}" target="_blank" rel="noopener">打开 ↗</a> <a href="/download/${f.id}">下载</a><br>${esc(f.local_path)}</div>`).join('')}</details>`:''}`
}
const title=r=>r.title||r.name
function comparisonTitle(r){
 if(r.title)return r.title
 const match=r.name.match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})_.*_N(\d+)_.*_([a-f0-9]{8}|[a-f0-9]{12}|[a-f0-9]{32})\.html$/i)
 if(match){
  return r.testTime.slice(5).replace('-','/')+' · '+Number(match[7]).toLocaleString('en-US')+' 条 · '+match[8].slice(-8)
 }
 return r.name.replace(/\.html$/i,'')
}
const model=r=>r.model.replace(/_\d{8,}_.*/,'')
const number=v=>Number(String(v).replaceAll(',','').replace('%',''))
const fmt=v=>!v&&v!==0?'—':Number.isFinite(number(v))?number(v).toLocaleString('en-US',{maximumFractionDigits:3})+(String(v).includes('%')?'%':''):v==='-'?'—':esc(v)
const groups=['PD分离','单P','单D','示例与验证','专项分析','客户端及其他','普通部署']
const label=k=>({'单P':'单 P','单D':'单 D','PD分离':'PD 分离'}[k]||k)
const pill=r=>'<span class="pill c'+Math.min(groups.indexOf(r.group),4)+'">'+esc(label(r.group))+'</span>'
const scopes={any:'任一端',P:'P 端',D:'D 端'}
const axes=['DP','TP','PP','EP']
function strategies(r){
 return (r.strategy||'未采集').split(' | ').map(line=>{
  const match=line.match(/^([PD]) · (.+)$/)
  return match?{role:match[1],value:match[2]}:{role:'',value:line}
 })
}
function configsFor(r){
 return strategies(r).flatMap(({role,value})=>value.split(' / ').map(v=>({role,parts:v.split(' × ')})))
}
function matchesFilters(r){
 if(!Object.entries(filter).every(([k,v])=>k.includes('_')||String(r[k])===v))return false
 const configs=configsFor(r)
 return Object.keys(scopes).every(scope=>{
  const required=axes.map(a=>filter[scope+'_'+a]).filter(Boolean)
  return !required.length||configs.some(c=>(scope==='any'||scope===c.role)&&required.every(v=>c.parts.includes(v)))
 })
}
function parallelControls(){
 const configs=currentRows().filter(r=>inView(r,view)).flatMap(configsFor)
 const optionsFor=(scope,a)=>configs.filter(c=>scope==='any'||c.role===scope).flatMap(c=>c.parts).filter(t=>a==='EP'?t==='EP':new RegExp('^'+a+'[0-9]+$').test(t))
 const shown=axes.filter(a=>optionsFor('any',a).length||Object.keys(scopes).some(k=>filter[k+'_'+a]))
 if(!shown.length)return ''
 return '<div class="axis"><h3>并行策略</h3><div class="matrix" style="--axes:'+shown.length+'"><span></span>'+shown.map(a=>'<b>'+a+'</b>').join('')+Object.entries(scopes).map(([scope,name])=>{
  const cells=shown.map(a=>{
   const k=scope+'_'+a,values=optionsFor(scope,a)
   if(filter[k])values.push(filter[k])
   return '<select aria-label="'+name+' '+a+'" data-field="'+k+'" '+(!values.length?'disabled':'')+'>'+options(values,filter[k],values.length?'不限':'—').replace('>EP<',' value="EP">已开启<')+'</select>'
  }).join('')
  return '<span>'+name+'</span>'+cells
 }).join('')+'</div><small>同一行的条件需由同一端满足。P、D 两行可组合筛选。</small></div>'
}
function paramTag(v,scope,interactive){
 if(v==='未采集')return '<span class="unreported">未采集</span>'
 const part=v.match(/^(DP|TP|PP)\d+$|^(EP)$/)
 if(!interactive||!part)return '<span class="param">'+esc(v)+'</span>'
 const key=scope+'_'+(part[1]||part[2]),active=filter[key]===v
 return '<button class="param" data-axis="'+key+'" aria-pressed="'+active+'" title="'+(active?'取消筛选':'筛选')+' · '+scopes[scope]+' '+v+'">'+v+'</button>'
}
let openBadge=null,hideTimer
function closeStrategy(){
 clearTimeout(hideTimer)
 if(!openBadge)return
 openBadge.setAttribute('aria-expanded','false')
 openBadge.nextElementSibling.hidden=true
 openBadge=null
}
function showStrategy(button){
 clearTimeout(hideTimer)
 if(button===openBadge)return
 closeStrategy()
 openBadge=button
 const tip=button.nextElementSibling
 button.setAttribute('aria-expanded','true')
 tip.hidden=false
 const rect=button.getBoundingClientRect()
 const left=Math.min(innerWidth-tip.offsetWidth-10,rect.left+rect.width/2-tip.offsetWidth/2)
 tip.style.left=Math.max(10,left)+'px'
 const below=rect.bottom+5
 tip.style.top=(below+tip.offsetHeight<=innerHeight-10?below:Math.max(10,rect.top-tip.offsetHeight-5))+'px'
}
const reportList=by('list')
for(const event of ['pointerover','focusin','click'])reportList.addEventListener(event,e=>{
 const wrap=e.target.closest('.deployWrap')
 if(wrap)showStrategy(wrap.firstElementChild)
})
for(const event of ['pointerout','focusout'])reportList.addEventListener(event,e=>{
 const wrap=e.target.closest('.deployWrap')
 if(!wrap||wrap.contains(e.relatedTarget)||wrap.firstElementChild!==openBadge)return
 clearTimeout(hideTimer)
 hideTimer=setTimeout(closeStrategy,160)
})
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&openBadge){
  if(openBadge.parentElement.contains(document.activeElement))openBadge.focus()
  closeStrategy()
 }
})
document.addEventListener('pointerdown',e=>{if(!e.target.closest('.deployWrap'))closeStrategy()})
document.addEventListener('scroll',e=>{if(!openBadge?.nextElementSibling.contains(e.target))closeStrategy()},true)
window.addEventListener('resize',closeStrategy)
const selectedTags=new Set()
const parseTags=text=>new Set((text||'').split(/[,，、;；\n]+/).map(t=>t.trim()).filter(Boolean))
function reportTags(text){
 const tags=[...parseTags(text)]
 return tags.length?'<span class="reportTags">'+tags.map(t=>'<button type="button" data-tag="'+esc(t)+'" aria-pressed="'+selectedTags.has(t)+'">'+esc(t)+'</button>').join('')+'</span>':''
}
function filterTags(items){
 const counts=new Map(),selected=[...selectedTags],all=by('tagMatch').value==='all'
 const matches=items.filter(r=>{
  const tags=parseTags(r.tags)
  for(const tag of tags)counts.set(tag,(counts.get(tag)||0)+1)
  return !selected.length||(all?selected.every(t=>tags.has(t)):selected.some(t=>tags.has(t)))
 })
 for(const t of selected)if(!counts.has(t))counts.set(t,0)
 const options=[...counts].sort(([a,x],[b,y])=>y-x||a.localeCompare(b,'zh',{numeric:true}))
 const box=by('tagOptions'),focus=box.contains(document.activeElement)?document.activeElement.value:null
 by('tagLabel').textContent=selected.length?'标签 · '+selected.length:'标签'
 by('clearTags').disabled=!selected.length
 box.innerHTML=options.map(([t,n])=>'<label><input type="checkbox" value="'+esc(t)+'" '+(selectedTags.has(t)?'checked':'')+'><span>'+esc(t)+'</span><small>'+n+'</small></label>').join('')||'<p>当前范围内暂无标签</p>'
 if(focus)[...box.querySelectorAll('input')].find(el=>el.value===focus)?.focus({preventScroll:true})
 return matches
}
function tagChips(){
 if(!selectedTags.size)return ''
 const prefix=selectedTags.size===1?'标签':by('tagMatch').value==='all'?'全部匹配':'任一匹配'
 return '<span class="tagPrefix">'+prefix+'</span>'+[...selectedTags].map(t=>'<button class="accent" data-tag="'+esc(t)+'">'+esc(t)+icon('X',12)+'</button>').join('')
}
function toggleTag(t){
 if(selectedTags.has(t))selectedTags.delete(t)
 else selectedTags.add(t)
 page=1;draw()
}
for(const id of ['list','chips'])by(id).addEventListener('click',e=>{
 const button=e.target.closest('[data-tag]')
 if(button)toggleTag(button.dataset.tag)
})
by('tagOptions').onchange=e=>toggleTag(e.target.value)
by('tagMatch').onchange=()=>{page=1;draw()}
by('clearTags').onclick=()=>{selectedTags.clear();page=1;draw()}
function positionTagMenu(){
 const menu=by('tagMenu'),rect=by('tagButton').getBoundingClientRect()
 menu.style.left=Math.max(8,Math.min(rect.left,innerWidth-308))+'px'
 menu.style.top=Math.max(8,Math.min(rect.bottom+6,innerHeight-menu.offsetHeight-8))+'px'
}
by('tagMenu').addEventListener('toggle',e=>{if(e.newState==='open')positionTagMenu()})
window.addEventListener('resize',positionTagMenu)
by('list').addEventListener('click',e=>{
 const button=e.target.closest('[data-axis]')
 if(!button)return
 const k=button.dataset.axis,v=button.textContent
 if(filter[k]===v)delete filter[k]
 else filter[k]=v
 page=1;draw()
})
function deployment(r,interactive=false){
 const strategy=r.strategy||'未采集'
 const badge=r.group==='PD分离'&&/^\d+P\d+D$/.test(r.topology)?'<span class="pill c0">'+esc(r.topology)+'</span>':pill(r)
 const configs=strategies(r)
 const shared=!interactive&&configs.length===2&&configs[0].value===configs[1].value
 const lines=(shared?configs.slice(0,1):configs).map(({role,value})=>{
  const prefix=!shared&&role&&(configs.length>1||r.group==='PD分离')?'<b>'+role+'</b>':''
  const scope=shared||configs.length===1?'any':role
  const tags=value.split(' × ').map(v=>paramTag(v,scope,interactive)).join('')
  return '<span class="parallel">'+prefix+tags+'</span>'
 })
 if(interactive)return '<span class="deployWrap"><button class="deployment" aria-expanded="false" aria-label="'+esc(r.topology||label(r.group))+'，并行策略 '+esc(strategy)+'">'+badge+'</button><span class="strategyPop" hidden><strong>并行策略</strong><span class="strategies">'+lines.join('')+'</span></span>'
 return '<span class="deployment" title="'+esc(strategy)+'" aria-label="'+esc(strategy)+'">'+badge+'<span class="strategies">'+lines.join('')+'</span></span>'

}
const defaults=[['title','报告名称 / 模型'],['group','部署'],['cc','并发'],['rr','RR'],['q','QPS'],['tt','TTFT 均值'],['tp','TPOT P50'],['cache','前缀命中率'],['date','测试时间']]
const cacheRoles=['P','D','S'],tiers=['local','external']
const cacheFields=cacheRoles.flatMap(role=>tiers.map(tier=>[role+'_'+tier+'_rate',(role==='S'?'服务端':role)+' · '+(tier==='local'?'本地':'外部')+'前缀命中率']))
function initCache(r){
 for(const [key] of cacheFields){
  const k=key.slice(0,-4),hits=r[k+'hits'],queries=r[k+'queries']
  if(queries===0)r[key]='无查询'
  else if(queries>0&&Number.isFinite(hits)){
   const pct=100*hits/queries
   r[key]=pct>0&&pct<.001?'<0.001%':Number(pct.toFixed(3))+'%'
  }
 }
}
function cachePanel(r,full=false){
 const roles=cacheRoles.filter(s=>tiers.some(t=>r[s+'_'+t+'_queries']!=null||r[s+'_'+t+'_hits']!=null))
 if(!roles.length)return '<span class="missingCache">未采集</span>'
 return '<span class="cacheGrid">'+roles.map(role=>'<b>'+role+'</b>'+tiers.map(tier=>{
  const k=role+'_'+tier+'_'
  const counts=fmt(r[k+'hits'])+' / '+fmt(r[k+'queries'])
  const label=tier==='local'?'本地':'外部'
  return '<span title="'+label+'命中 / 查询 token 数　'+counts+'">'+esc(r[k+'rate']||'—')+(full?'<small>'+counts+'</small>':'')+'</span>'
 }).join('')).join('')+'</span>'
}

const statsGroups=[
 ['QPS',['q','q50','q90']],['输入 TPS',['it','it50','it90']],['输出 TPS',['ot','ot50','ot90']],
 ['TTFT',['tt','tt50','tt90']],['TPOT',['tpAvg','tp','tp90']],['ITL',['itl','itl50','itl90','itl95','itl99']],['端到端',['e2e','e2e50','e2e90']]
]
const latencyKeys=statsGroups.slice(3).flatMap(([,keys])=>keys)
const statistics=statsGroups.flatMap(([name,keys])=>keys.map((k,i)=>[k,name+' '+['平均','P50','P90','P95','P99'][i]+(latencyKeys.includes(k)?' ↓':' ↑')]))
const fields=[['il','输入长度'],['ol','输出长度'],['cc','并发'],['rr','RR'],['n','成功请求'],...statistics,...cacheFields,['al','投机接收长度']]
const defaultKeys=defaults.map(([k])=>k)
const sections=[
 ['报告信息',['title','group','date','stage','focus']],
 ['请求负载',['il','ol','cc','rr','planned','n','failed']],
 ['吞吐和延迟',statistics.map(([k])=>k)],
 ['缓存和投机解码',['cache','al']]
]
const columnLabels=Object.fromEntries([...defaults,...fields.map(([k,v])=>[k,v.replace(/ [↑↓]$/,'')]),
 ['stage','测试类型'],['focus','测试关注点'],['planned','计划请求'],['failed','失败请求']])
const allKeys=sections.flatMap(([,keys])=>keys)
const orderKeys=[...defaultKeys,...allKeys.filter(k=>!defaultKeys.includes(k))]
const prefKey='hub-visible-columns-v1'
let keysShown=defaultKeys.slice(),conditions={}
try{
 const saved=JSON.parse(localStorage.getItem(prefKey))
 if(Array.isArray(saved)&&saved.includes('title'))keysShown=['title',...new Set(saved.filter(k=>k!=='title'&&allKeys.includes(k)))]
}catch{}
function configureColumns(){
 show('显示列','<p>勾选要展示的列。报告名称固定显示，其他列可用箭头调整顺序。</p><div id="columnEditor"></div><div class="row actions"><button id="defaultColumns">恢复默认</button><div class="grow"></div><button class="btn" id="selectColumns">全选</button><button class="btn green" id="saveColumns">应用</button></div>')
 let draft=keysShown.slice()
 const render=()=>{
  by('columnEditor').innerHTML='<div class="columnList">'+draft.map((k,i)=>'<div class="row"><label><input type="checkbox" checked data-col="'+k+'" '+(!i?'disabled':'')+'>'+columnLabels[k]+'</label><div class="grow"></div>'+(i?'<button data-up="'+i+'" '+(i===1?'disabled':'')+' aria-label="左移'+columnLabels[k]+'">←</button><button data-down="'+i+'" '+(i===draft.length-1?'disabled':'')+' aria-label="右移'+columnLabels[k]+'">→</button>':'<small>固定</small>')+'</div>').join('')+'</div>'+sections.map(([name,keys])=>{
   if(name==='吞吐和延迟'){
    const check=k=>'<label><input type="checkbox" data-col="'+k+'" aria-label="'+columnLabels[k]+'" '+(draft.includes(k)?'checked':'')+'></label>'
    return '<h3>吞吐和延迟</h3><div class="statGrid"><span>指标</span><b>平均</b><b>P50</b><b>P90</b><b>P95</b><b>P99</b>'+statsGroups.map(([label,ids])=>'<span>'+label+(latencyKeys.includes(ids[0])?' · ms':'')+'</span>'+ids.map(check).join('')+(ids.length===3?'<i>—</i><i>—</i>':'')).join('')+'</div><small>吞吐平均值取整轮结果，P50 / P90 按客户端每秒完成量统计。ITL 为客户端流式输出间隔。缺少数据时显示 —。</small>'
   }
   const available=keys.filter(k=>!draft.includes(k))
   return available.length?'<h3>'+name+'</h3><div class="optionalCols">'+available.map(k=>'<label><input type="checkbox" data-col="'+k+'">'+columnLabels[k]+'</label>').join('')+'</div>':''
  }).join('')
  by('saveColumns').textContent='应用 · '+draft.length+' 列'
 }
 by('columnEditor').onchange=e=>{
  const k=e.target.dataset.col,box=by('columnEditor'),anchor=box.querySelector('.statGrid')
  const top=anchor.getBoundingClientRect().top,fromGrid=e.target.closest('.statGrid')
  draft=e.target.checked?[...draft,k]:draft.filter(x=>x!==k)
  render()
  if(fromGrid)box.scrollTop+=box.querySelector('.statGrid').getBoundingClientRect().top-top
 }
 by('columnEditor').onclick=e=>{
  const {up,down}=e.target.dataset
  if(!up&&!down)return
  const i=+(up||down),j=i+(up?-1:1)
  ;[draft[i],draft[j]]=[draft[j],draft[i]]
  render()
 }
 by('defaultColumns').onclick=()=>{draft=defaultKeys.slice();render()}
 by('selectColumns').onclick=()=>{draft=orderKeys.slice();render()}
 by('saveColumns').onclick=()=>{
  keysShown=draft;localStorage.setItem(prefKey,JSON.stringify(draft))
  if(!draft.includes(sort)){sort='date';sign=-1}
  modal.close();draw()
 }
 render()
}
const descriptive=['title','group','date','stage','focus']
function scalar(r,k){
 if(k.endsWith('_rate')){
  const prefix=k.slice(0,-4),n=r[prefix+'queries'],h=r[prefix+'hits']
  return n>0&&Number.isFinite(h)?100*h/n:NaN
 }
 const v=r[k]
 return v==='∞'?Infinity:v==null||v===''?NaN:number(v)
}
function passesColumns(r){
 return Object.entries(conditions).every(([k,c])=>{
  if(k==='title')return [title(r),r.name,r.model].some(s=>s.toLowerCase().includes(c.text.toLowerCase()))
  if(k==='date')return !!r.date&&r.date!=='-'&&(!c.low||r.date>=c.low)&&(!c.high||r.date<=c.high)
  const v=scalar(r,c.metric||k)
  if(c.mode==='missing')return Number.isNaN(v)
  if(c.mode==='infinite')return v===Infinity
  return !Number.isNaN(v)&&(!c.low||v>=+c.low)&&(!c.high||v<=+c.high)
 })
}
function fieldsFor(k){
 if(k==='group')return ['group','topology','strategy',...Object.keys(scopes).flatMap(s=>axes.map(a=>s+'_'+a))]
 return k==='title'?['family']:[k]
}
function headerCell(k){
 const active=conditions[k]||fieldsFor(k).some(f=>filter[f])||k==='title'&&by('model').value
 const name=columnLabels[k],sorter=k==='cache'?'<span>'+name+'</span>':'<button class="sortLabel" onclick="order(\''+k+'\')" title="点击排序">'+name+(sort===k?(sign>0?' ↑':' ↓'):'')+'</button>'
 return '<th class="col-'+k+'"><div class="headCell">'+sorter+'<button data-filter="'+k+'" class="filterIcon '+(active?'filtered':'')+'" aria-label="筛选'+name+'" title="筛选'+name+'"><svg width="14" height="14" viewBox="0 0 20 20" stroke="currentColor" fill="none" stroke-linejoin="round" stroke-width="1.6"><path d="M2 4h16l-6.2 7v4.5l-3.6 1.6V11z"/></svg></button></div>'+(k==='cache'?'<span class="cacheGrid"><i></i><span>本地</span><span>外部</span></span>':'')+'</th>'
}
function columnCell(r,k){
 const value=k==='group'?deployment(r,true):k==='cache'?cachePanel(r):k==='date'?timeCell(r):fmt(r[k])
 return '<td class="col-'+k+(k==='q'?' num':'')+'">'+value+'</td>'
}
function headerFilter(k,button){
 const c=conditions[k]||(filter[k]&&!['stage','focus','group'].includes(k)?{low:String(filter[k]).replaceAll(',',''),high:String(filter[k]).replaceAll(',',''),mode:filter[k]==='∞'?'infinite':'equal'}:{}),pool=currentRows().filter(r=>inView(r,view))
 const select=(key,name,items=pool.map(r=>r[key]))=>'<label>'+name+'</label><select data-field="'+key+'">'+options(items.map(v=>String(v??'')),filter[key],'不限')+'</select>'
 const interval=type=>'<div class="limits"><label>起始<input id="low" type="'+type+'" step="any" value="'+esc(c.low)+'" placeholder="不限"></label><label>截至<input id="high" type="'+type+'" step="any" value="'+esc(c.high)+'" placeholder="不限"></label></div>'
 let body=''
 if(k==='title')body='<label>名称或模型包含</label><input id="contains" value="'+esc(c.text)+'" placeholder="输入关键词">'+select('family','模型系列')+'<label>模型</label><select id="modelChoice">'+by('model').innerHTML+'</select>'
 else if(k==='group')body=select('group','部署类型')+select('topology','部署形态')+parallelControls()+select('strategy','完整策略组合')
 else if(k==='date')body=interval('date')
 else if(descriptive.includes(k))body=select(k,columnLabels[k])
 else{
  const unit=k==='cache'?'（%）':latencyKeys.includes(k)?'（ms）':''
  const metric=k==='cache'?'<label>统计来源</label><select id="cacheMetric">'+cacheFields.map(([id,name])=>'<option value="'+id+'">'+name+'</option>').join('')+'</select>':''
  body=metric+'<label>筛选方式'+unit+'</label><select id="matchMode"><option value="range">范围（含边界）</option><option value="equal">等于</option>'+(k==='rr'?'<option value="infinite">无限速 ∞</option>':'')+'<option value="missing">无有效数据</option></select>'+interval('number')
 }
 show('筛选 · '+columnLabels[k],'<form id="columnForm">'+body+'<p id="filterError" role="alert"></p><div class="row actions"><button type="button" id="clearOne">清除此列</button><div class="grow"></div><button class="btn green">应用</button></div></form>')
 modal.className='filterDialog'+(k==='group'?' strategyFilter':'')
 const form=by('columnForm'),mode=by('matchMode')
 if(k==='title')by('modelChoice').value=by('model').value
 if(k==='cache')by('cacheMetric').value=c.metric||cacheFields.find(([id])=>pool.some(r=>Number.isFinite(scalar(r,id))))?.[0]||cacheFields[0][0]
 if(mode){
  mode.value=c.mode||'range'
  mode.onchange=()=>{
   const range=mode.value==='range',equal=mode.value==='equal'
   by('low').parentNode.firstChild.nodeValue=equal?'数值':'最小值'
   by('high').parentNode.firstChild.nodeValue='最大值'
   by('high').parentNode.hidden=!range
   by('high').disabled=!range
   by('low').parentNode.hidden=!range&&!equal
   by('low').disabled=!range&&!equal
   by('low').required=equal
  }
  mode.onchange()
 }
 const rect=button.getBoundingClientRect()
 modal.style.left=Math.max(8,Math.min(innerWidth-modal.offsetWidth-12,rect.right-modal.offsetWidth))+'px'
 modal.style.top=Math.max(8,Math.min(innerHeight-modal.offsetHeight-12,rect.bottom+6))+'px'
 function clear(){
  delete conditions[k]
  for(const f of fieldsFor(k))delete filter[f]
  if(k==='title')by('model').value=''
 }
 const finish=()=>{modal.close();page=1;draw()}
 by('clearOne').onclick=()=>{clear();finish()}
 form.onsubmit=e=>{
  e.preventDefault()
  const low=by('low')?.value||'',high=mode?.value==='equal'?low:by('high')?.value||''
  const span=!mode||mode.value==='range'||mode.value==='equal'
  if(span&&low&&high&&(k==='date'?low>high:+low>+high)){by('filterError').textContent='起始值不能大于结束值';return}
  clear()
  if(k==='title'){
   by('model').value=by('modelChoice').value
   const text=by('contains').value.trim()
   if(text)conditions[k]={text}
  }
  for(const el of form.querySelectorAll('[data-field]'))if(el.value)filter[el.dataset.field]=el.value
  if(!span||low||high)conditions[k]={low,high,mode:mode?.value,metric:by('cacheMetric')?.value}
  finish()
 }
}
by('head').onclick=e=>{const b=e.target.closest('[data-filter]');if(b)headerFilter(b.dataset.filter,b)}
function conditionChips(){
 return Object.entries(conditions).map(([k,c])=>{
  const value=c.text||({missing:'无有效数据',infinite:'∞',equal:c.low}[c.mode]||(c.low||'不限')+' – '+(c.high||'不限'))
  return '<button class="accent" onclick="delete conditions.'+k+';page=1;draw()">'+columnLabels[c.metric||k]+' '+esc(value)+icon('X',12)+'</button>'
 }).join('')
}

function toast(msg){clearTimeout(timer);by('toast').textContent=msg;by('toast').className='on';timer=setTimeout(()=>by('toast').className='',3600)}
function options(items,current,all){return '<option value="">'+all+'</option>'+[...new Set(items)].filter(k=>k&&k!=='-').sort((a,b)=>a.localeCompare(b,'zh',{numeric:true})).map(k=>'<option '+(current===k?'selected':'')+'>'+esc(k)+'</option>').join('')}
const localStamp=ms=>new Date(ms).toLocaleString('sv-SE',{hour12:false})
by('zone').value=localStorage.getItem('hub-zone')||'auto'
by('zone').onchange=()=>{
 localStorage.setItem('hub-zone',by('zone').value)
 for(const files of copies.values())for(const r of files)setTimes(r,files[0].sourceZone)
 delete filter.date;page=1;draw()
}
function setTimes(r,sourceZone){
 const m=[r.code,r.run,r.name].map(s=>String(s).match(/^(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)_/)).find(Boolean)
 if(r.reportDay===undefined)r.reportDay=r.date==='1970-01-01'?'':r.date
 r.testTime=r.date=r.reportDay
 r.zoneNote='报告日期'
 if(!m)return
 const raw=m.slice(1,4).join('-')+' '+m.slice(4).join(':')
 const epoch=Date.parse(raw.replace(' ','T')+'Z')
 if(!Number.isFinite(epoch))return
 const mode=by('zone').value
 const fromUTC=localStamp(epoch)
 const delta=r.mtime*1000-epoch
 // A local capture can precede the UTC interpretation. A copied file may be much newer.
 r.sourceZone=sourceZone||(delta < -60000||r.reportDay===raw.slice(0,10)&&r.reportDay!==fromUTC.slice(0,10)?'local':'utc')
 const zone=mode==='auto'?r.sourceZone:mode
 r.testTime=zone==='utc'?fromUTC:raw
 r.date=r.testTime.slice(0,10)
 r.zoneNote=raw+' · '+(mode==='auto'?'推定':'指定')+(zone==='utc'?' UTC':' 本机时区')
}
function timeCell(r){
 const stamp=r.testTime
 const hint='原始时间 '+r.zoneNote+' · 本机测试时间 '+(r.testTime||'未记录')
 return '<span class="timeCell" title="'+esc(hint)+'">'+esc(stamp?.slice(0,10)||'—')+'<small>'+esc(stamp?.slice(11)||'—')+'</small></span>'
}
function update(d){
 rows=d.rows;categories=d.categories||[];if(category&&category!=='*'&&!categories.some(c=>c.id===category))category='*'
 copies.clear()
 for(const r of rows){
  initCache(r)
  if(!copies.has(r.code))copies.set(r.code,[])
  copies.get(r.code).push(r)
 }
 for(const files of copies.values()){
  files.sort((a,b)=>b.mtime-a.mtime||a.id.localeCompare(b.id))
  const earliest=files[files.length-1]
  setTimes(earliest)
  for(const r of files){r.files=files.length;setTimes(r,earliest.sourceZone)}
  for(const r of files){
   classify(r,files)
   r.family=r.dsv?'DSV4.1':model(r)
  }
 }
 rebuildCatalog()
 token=d.token;directories=d.directories;picker=d.picker
 by('sync').textContent='已同步 '+new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})
 draw()
}
async function refresh(say=false){
 if(loading)return
 loading=true
 try{
 const d=await (await fetch('/api')).json()
 update(d)
 if(say)toast('扫描完成，共 '+rows.length+' 份报告')
 }catch(e){by('sync').textContent='连接失败 · 重试';toast('本地服务未连接')}finally{loading=false}
}
async function post(url,body,headers={}){
 const res=await fetch(url,{method:'POST',body,headers:{'X-Hub':token,...headers}})
 if(!res.ok)throw Error((await res.json()).error||'操作失败')
 return res.json()
}
async function save(id,change){
 try{await post('/save',JSON.stringify({id,...change}));Object.assign(lookup(id),change);modal.close();rebuildCatalog();draw();return true}catch(e){alert(e.message)}
}
function go(v){if((view==='已归档')!==(v==='已归档'))chosen.clear();view=v;category='*';by('mode').value=localStorage.getItem('hub-mode')==='all'?'all':'unique';rebuildCatalog();document.body.classList.remove('open');reset()}
function reset(){selectedTags.clear();by('tagMatch').value='any';filter={};conditions={};by('model').value=by('q').value='';page=1;draw()}
const inView=(r,v)=>v==='我的收藏'?!!r.star:v==='已归档'?r.archived&&(category==='*'||category===(r.category||'')):!r.archived&&(v==='全部报告'||v==='含 EP 图表'&&r.ep||v===r.group)
function nav(v,k){
 const n=v==='已归档'?archiveRows().length:currentRows(v).filter(r=>inView(r,v)).length
 return '<button class="'+(view===v?'active':'')+'" onclick="go(\''+v+'\')">'+icon(k)+label(v)+'<small>'+n+'</small></button>'
}
function draw(){
 closeStrategy()


 by('nav').innerHTML='<p>报告库</p>'+nav('全部报告','Library')+nav('我的收藏','Star')+nav('已归档','Archive')+'<p>分类浏览</p>'+groups.map((g,i)=>catalog.some(r=>r.group===g)?nav(g,['Layers3','Server','Cpu','FlaskConical','Activity','FileText','Server'][i]):'').join('')+'<p>快捷视图</p>'+nav('含 EP 图表','ChartNoAxesCombined')
 by('usage').textContent=rows.length+' 个文件 · '+(rows.reduce((s,r)=>s+r.size,0)/1024**3).toFixed(2)+' GiB'
 by('title').textContent=by('crumb').textContent=label(view)
 focusBar()
 const terms=by('q').value.toLowerCase().split(/\s+/).filter(Boolean)
 visible=currentRows().filter(r=>inView(r,view)&&(!by('model').value||model(r)===by('model').value)&&matchesFilters(r)&&passesColumns(r)&&terms.every(t=>[r.name,r.run,r.code,r.strategy,r.topology,r.local_path,r.model,r.focus,r.tags,r.title,r.source,r.note,r.condition,r.archived?categoryName(r):''].join(' ').toLowerCase().includes(t)))
 visible=filterTags(visible)
 const names=new Map()
 for(const r of visible)names.set(title(r),(names.get(title(r))||0)+1)
 const len=visible.length
 by('mode').options[0].textContent='去重 · 仅最新'
 by('mode').title='同一运行编码只显示修改时间最新的文件，缺少标准编码时按文件内容去重。原文件保留。'

 by('count').textContent=len+' 份'
 by('overview').innerHTML=[['报告总数',len,'Library','#007e67','#e4f6f1'],['单 P',visible.filter(r=>r.group==='单P').length,'Server','#516dc0','#eef2ff'],['PD 分离',visible.filter(r=>r.group==='PD分离').length,'Layers3','#7a56b4','#f3eefe'],['已收藏',visible.filter(r=>r.star).length,'Star','#d38c1a','#fff5df']].map(([k,n,i,c,b])=>'<div class="metric" style="--ink:'+c+';--bg:'+b+'"><label>'+k+'</label><span>'+icon(i,19)+'</span><strong>'+n+'<small>份</small></strong><div class="bar"><i style="width:'+100*n/(len||1)+'%"></i></div></div>').join('')
 by('chips').innerHTML=tagChips()+conditionChips()+(by('model').value?'<button class="accent" id="clearModel">'+esc(by('model').value)+icon('X',12)+'</button>':'')+Object.entries(filter).map(([k,v])=>'<button class="accent" onclick="delete filter.'+k+';page=1;draw()">'+(k.includes('_')?scopes[k.split('_')[0]]:[...fields,['group','部署类型'],['stage','测试类型'],['family','模型系列'],['topology','部署形态'],['strategy','并行策略'],['date','日期'],['focus','测试关注点']].find(c=>c[0]===k)[1])+' '+esc(v)+icon('X',12)+'</button>').join('')+(selectedTags.size||Object.keys(conditions).length||Object.keys(filter).length||terms.length||by('model').value?'<button onclick="reset()">清空条件</button>':'')
 if(by('clearModel'))by('clearModel').onclick=()=>{by('model').value='';page=1;draw()}
 const val=r=>sort==='title'?title(r):sort==='date'?r.testTime:r[sort]
 visible.sort((a,b)=>{
 let x=val(a),y=val(b)
 if(!descriptive.includes(sort)){x=scalar(a,sort);y=scalar(b,sort);if(isNaN(x)||isNaN(y))return Number(isNaN(x))-Number(isNaN(y));return x===y?0:sign*(x-y)}
 if(!x||!y)return Number(!!y)-Number(!!x)
 return sign*x.localeCompare(y,'zh',{numeric:true})||(sort==='date'?sign*(a.mtime-b.mtime):title(a).localeCompare(title(b),'zh',{numeric:true}))
 })
 const size=+by('size').value,total=Math.max(1,Math.ceil(len/size))
 page=Math.max(1,Math.min(page,total));const offset=(page-1)*size
 by('head').innerHTML='<tr><th><input type="checkbox" id="selectPage" aria-label="选择本页" title="选择本页"></th>'+keysShown.map(headerCell).join('')+'<th>操作</th></tr>'
 by('list').innerHTML=visible.slice(offset,offset+size).map(r=>{
 const id=r.id,sel=chosen.has(id)
 return '<tr class="'+(sel?'selected':'')+'"><td><input type="checkbox" aria-label="选择报告" '+(sel?'checked':'')+' onchange="choose(\''+id+'\')"></td><td><button class="name" title="'+esc(r.name)+'" onclick="edit(\''+id+'\')">'+esc(title(r))+'</button><span class="sub">'+(!unique()&&r.files>1?'<button class="copies" onclick="edit(\''+id+'\')">'+r.files+' 份文件</button>':'')+(r.archived?'<button class="archiveTag" data-archive="'+id+'">'+esc(categoryName(r))+'</button>':'')+esc(model(r))+(unique()&&names.get(title(r))>1?' · '+esc(r.code.slice(-8)):'')+'</span>'+reportTags(r.tags)+'</td>'+keysShown.slice(1).map(k=>columnCell(r,k)).join('')+'<td><div class="op"><button title="收藏" class="'+(r.star?'gold':'')+'" onclick="save(\''+id+'\',{star:'+!r.star+'})">'+icon('Star',16,r.star?'currentColor':'none')+'</button><a title="打开完整报告" target="_blank" rel="noopener" href="/open/'+id+'">'+icon('ArrowUpRight',18)+'</a><button title="详情与管理" onclick="edit(\''+id+'\')">'+icon('MoreHorizontal')+'</button></div></td></tr>'
 }).join('')||'<tr><td class="empty" colspan="'+(keysShown.length+2)+'">暂无匹配的报告　<button class="accent" onclick="go(\'全部报告\')">查看全部</button></td></tr>'
 const slice=visible.slice(offset,offset+size),selected=slice.filter(r=>chosen.has(r.id))
 by('selectPage').checked=!!slice.length&&selected.length===slice.length
 by('selectPage').indeterminate=!!selected.length&&selected.length<slice.length
 by('selectPage').onchange=e=>{for(const r of slice)e.target.checked?chosen.add(r.id):chosen.delete(r.id);draw()}
 by('list').querySelectorAll('[data-archive]').forEach(b=>b.onclick=()=>moveReports([b.dataset.archive]))
 by('range').textContent=(len?offset+1:0)+' – '+Math.min(len,page*size)+' / '+len+' 份 · 延迟单位 ms'
 let pages='<button onclick="jump(-1)" '+(page===1?'disabled':'')+'>'+icon('ChevronLeft',15)+'</button>'
 for(let i=1;i<=total;i++)if(i===1||i===total||Math.abs(i-page)<=1)pages+='<button class="'+(i===page?'active':'')+'" onclick="jump('+(i-page)+')">'+i+'</button>';else if(i===page-2||i===page+2)pages+='…'
 by('pager').innerHTML=pages+'<button onclick="jump(1)" '+(page===total?'disabled':'')+'>'+icon('ChevronRight',15)+'</button>'
 if(chosen.size)by('chips').insertAdjacentHTML('beforeend','<button class="accent" onclick="chosen.clear();draw()">清空已选 '+chosen.size+icon('X',12)+'</button>')
 if(chosen.size)by('chips').insertAdjacentHTML('beforeend','<button class="btn green" onclick="moveReports([...chosen])">'+icon('Archive')+([...chosen].every(id=>lookup(id).archived)?'移动分类':'归档到分类')+'</button>')
 by('compare').innerHTML=icon('GitCompareArrows')+'对比报告'+(chosen.size?' ('+chosen.size+')':'')
 by('compare').className='btn '+(chosen.size?'accent':'')
}
function order(key){sign=key===sort?-sign:-1;sort=key;page=1;draw()}
function jump(n){page+=n;draw();window.scrollTo(0,0)}
function choose(id){if(chosen.has(id))chosen.delete(id);else if(unique()&&[...chosen].some(i=>lookup(i).code===lookup(id).code))toast('已选择同一编码的报告');else chosen.add(id);draw()}
function show(t,s,wide=false){
 modal.removeAttribute('style');modal.className=wide?'wide':''
 modal.innerHTML='<div class="row"><h2>'+esc(t)+'</h2><div class="grow"></div><button aria-label="关闭" onclick="modal.close()">'+icon('X')+'</button></div>'+s
 modal.showModal()
}
function edit(id){
 const r=lookup(id)
 show('报告详情', '<p>'+deployment(r)+'　'+'测试 '+esc(r.testTime||'—')+'　'+(r.size/1024**2).toFixed(2)+' MiB</p><p>'+esc(r.name)+'</p>'+versions(r)+'<h3>Prefix Cache · 前缀命中率</h3><div class="cacheDetail"><span class="cacheGrid"><i></i><b>本地</b><b>外部</b></span>'+cachePanel(r,true)+'</div><p>命中 / 查询 token 数按各层分别统计，命中率不可相加。外部命中可能包含 PD 传输，不能单独证明 KV Pool 命中。</p><p>'+esc(r.stage)+' · '+esc(r.reason)+'</p><div class="notice">'+esc(r.condition||r.model)+'<br>输入 / 输出长度　'+fmt(r.il)+' / '+fmt(r.ol)+' tokens</div><label>显示名称</label><input id="alias" placeholder="'+esc(title(r))+'" value="'+esc(r.title)+'"><label>标签</label><input id="tags" placeholder="如 基线、量化、EPLB" value="'+esc(r.tags)+'"><label>备注</label><textarea id="note" rows="3" placeholder="记录本次改动和结论">'+esc(r.note)+'</textarea><p>'+esc(r.local_path)+'</p><div class="row actions"><button onclick="save(\''+id+'\',{archived:'+!r.archived+'})">'+icon('Archive')+(r.archived?'恢复':'归档')+'</button><a href="/download/'+id+'">'+icon('ArrowDownToLine')+'下载</a><div class="grow"></div><a class="btn" href="/open/'+id+'" target="_blank" rel="noopener">打开报告 '+icon('ArrowUpRight')+'</a><button class="btn green" onclick="save(\''+id+'\',{title:by(\'alias\').value,tags:by(\'tags\').value,note:by(\'note\').value})">保存</button></div>')
 const archive=modal.querySelector('.actions button')
 if(!r.archived){
  archive.textContent='归档到分类'
  archive.onclick=()=>moveReports([id])
 }else{
  const move=document.createElement('button')
  move.textContent='移动分类'
  move.onclick=()=>moveReports([id])
  archive.after(move)
 }
}
function filters(){
 const keys=[['group','部署类型'],['stage','测试类型'],['family','模型系列'],['topology','部署形态'],['strategy','完整策略组合'],['n','成功请求'],['cc','并发'],['rr','Request Rate'],['il','平均输入长度'],['ol','平均输出长度'],['date','测试日期'],['focus','测试关注点']]
 show('筛选报告',parallelControls()+'<div class="grid">'+keys.map(([k,v])=>'<div><label>'+v+'</label><select data-field="'+k+'">'+options(currentRows().filter(r=>inView(r,view)).map(r=>r[k]),filter[k],'全部')+'</select></div>').join('')+'</div><div class="row actions"><button onclick="reset();modal.close()">重置</button><div class="grow"></div><button class="btn green" onclick="apply()">应用筛选</button></div>')
}
function apply(){modal.querySelectorAll('[data-field]').forEach(el=>{if(el.value){filter[el.dataset.field]=el.value;delete conditions[el.dataset.field]}else delete filter[el.dataset.field]});modal.close();page=1;draw()}
async function loadReplay(items){
 const host=by('replayCompare')
 const letters='ABCD'
 const names=items.map((r,i)=>letters[i]+' · '+comparisonTitle(r))
 const base=number(items[0].q)
 const deltas=items.map((r,i)=>{
  const q=number(r.q),pct=(q/base-1)*100
  return '<div><b>'+esc(names[i])+'</b><br>QPS '+fmt(r.q)+'　'+(!i?'基准':base>0&&Number.isFinite(pct)?'<strong class="'+(pct>=0?'up':'down')+'">'+(pct>0?'+':'')+pct.toFixed(2)+'%</strong>':'—')+'</div>'
 }).join('')
 const changed=[['model','模型'],['topology','部署形态'],...fields.slice(0,5)].filter(([k])=>new Set(items.map(r=>k==='model'?model(r):Number.isFinite(number(r[k]))?number(r[k]):r[k])).size>1)
 host.innerHTML='<div class="delta">'+deltas+'</div>'+(changed.length?'<p class="caution">注意　'+changed.map(x=>x[1]).join('、')+' 不同，比较吞吐时请考虑这些差异。</p>':'')+'<div id="diffBody">正在读取复现配置…</div>'
 const body=host.querySelector('#diffBody')
 try{
  const data=await post('/replay-diff',JSON.stringify(items.map(r=>r.id)))
  if(!host.isConnected)return
  const rows=data.rows
  const diffs=rows.filter(x=>x.diff)
  const notes=data.errors.map((e,i)=>e?'<p class="caution">'+esc(names[i])+' · '+esc(e)+'</p>':'').join('')
  const groups=[...new Set(rows.map(x=>x.group))]
  const priority=g=>/启动参数|服务部署|模型与推理|压测负载/.test(g)?0:/完整命令|命令来源|脚本快照/.test(g)?2:1
  groups.sort((a,b)=>priority(a)-priority(b))
  body.innerHTML=notes+'<div class="row diffTools"><h3>复现配置</h3><b>'+diffs.length+' 项差异 / '+rows.length+' 项</b><div class="grow"></div><input type="search" placeholder="搜索配置名或值" aria-label="搜索复现配置"><select aria-label="显示配置"><option>只看差异</option><option>全部配置</option></select></div><p>按勾选顺序与 A 对比。橙色标出不同值，未记录或脱敏的内容无法核实。配置差异仅供定位，不能单独证明性能变化的原因。</p><div class="diffGroups"></div>'
  const area=body.querySelector('.diffGroups'),query=body.querySelector('input'),mode=body.querySelector('select')
  function cell(row,i){
   const v=row.values[i],diff=i&&v!==row.values[0]
   if(v===null&&!row.patches?.[i])return '<td class="missing">未记录</td>'
   const patch=row.patches?.[i]
   let content=v===null?'未记录':v===''?'（空字符串）':esc(v)
   if(patch){
    content='<pre>'+patch.split('\n').slice(2).map(line=>'<span class="'+(line.startsWith('+')?'added':line.startsWith('-')?'removed':'')+'">'+esc(line)+'</span>').join('\n')+'</pre>'+(v===null?'未记录':'<details><summary>完整内容</summary><pre>'+esc(v)+'</pre></details>')
   }else if(row.patches||v?.length>220||v?.includes('\n')){
    content='<details><summary>查看全文 · '+(v?.length||0)+' 字符</summary><pre>'+content+'</pre></details>'
   }
   return '<td class="'+(diff?'different':'')+'">'+content+'</td>'
  }
  function render(){
   const key=query.value.trim().toLowerCase()
   const filtered=(mode.selectedIndex?rows:diffs).filter(r=>!key||[r.group,r.key,...r.values].join(' ').toLowerCase().includes(key))
   area.innerHTML=groups.map(group=>{
    const list=filtered.filter(x=>x.group===group)
    if(!list.length)return ''
    return '<details class="diffSet" '+(key||list.length<=15&&priority(group)<2?'open':'')+'><summary>'+esc(group)+' <small>'+list.length+' 项</small></summary><div class="scroll"></div></details>'
   }).join('')||'<p>'+(key?'没有匹配的配置':rows.length?'已记录的配置未发现差异。':'没有可比较的复现配置。')+'</p>'
   const shown=groups.filter(g=>filtered.some(r=>r.group===g))
   area.querySelectorAll('.diffSet').forEach((el,j)=>{
    function fill(){
     const dest=el.querySelector('.scroll')
     if(!el.open||dest.childElementCount)return
     const list=filtered.filter(x=>x.group===shown[j])
     dest.innerHTML='<table><thead><tr><th>配置项</th>'+names.map(n=>'<th>'+esc(n)+'</th>').join('')+'</tr></thead><tbody>'+list.map(r=>'<tr><td>'+esc(r.key)+'</td>'+items.map((_,i)=>cell(r,i)).join('')+'</tr>').join('')+'</tbody></table>'
    }
    el.ontoggle=fill;fill()
   })
  }
  query.oninput=mode.onchange=render
  render()
 }catch(e){body.textContent='复现配置读取失败 · '+e.message}
}

function compare(){
 const items=[...chosen].map(lookup).filter(Boolean)
 if(items.length<2||items.length>4){toast('请勾选 2 至 4 份报告进行对比');return}
 show('报告对比','<div class="row tabs"><button id="perfTab" class="accent">性能指标</button><button id="reproTab">复现配置差异</button></div><div id="replayCompare" hidden></div><div id="perfCompare"><p>长度单位为 tokens，延迟单位为 ms。ITL 统计连续流式输出之间的间隔，一次输出可能包含多个 token。吞吐平均值取整轮结果，P50 和 P90 按客户端每秒完成量统计。本地与外部命中率各自按本层查询量计算。绿色标出各项最优值，请结合模型、部署和请求长度判断可比性。</p><div class="scroll"><table><tr><th>报告</th>'+items.map(r=>'<th><a target="_blank" rel="noopener" style="white-space:normal" href="/open/'+r.id+'">'+esc(comparisonTitle(r))+icon('ArrowUpRight',14)+'</a><br>'+deployment(r)+'</th>').join('')+'</tr>'+[['model','模型'],...fields].filter(([k])=>!k.endsWith('_rate')||items.some(r=>r[k]!=null)).map(([k,v])=>{
 const values=items.map(r=>number(r[k])).filter(Number.isFinite)
 const max=Math.max(...values),best=v.endsWith('↓')?Math.min(...values):max
 const score=/[↑↓]/.test(v)
 return '<tr><td>'+v+'</td>'+items.map(r=>'<td class="'+(score&&values.length>1&&number(r[k])===best?'best':'')+'">'+fmt(r[k])+(score&&max>0&&isFinite(number(r[k]))?'<div class="meter" style="width:'+number(r[k])*100/max+'%"></div>':'')+'</td>').join('')+'</tr>'
 }).join('')+'</table></div></div><div class="row actions"><button onclick="chosen.clear();draw();modal.close()">清空选择</button><div class="grow"></div><button class="btn green" onclick="exportRows(true)">导出对比 CSV</button></div>',true)
 modal.classList.add('comparison')
 function switchTab(repro){
  by('perfCompare').hidden=repro
  by('replayCompare').hidden=!repro
  by('perfTab').classList.toggle('accent',!repro)
  by('reproTab').classList.toggle('accent',repro)
 }
 by('perfTab').onclick=()=>switchTab(false)
 by('reproTab').onclick=()=>switchTab(true)
 loadReplay(items)
}
function entry(d={enabled:true,path:''}){
 const el=document.createElement('div')
 el.className='dir'
 el.innerHTML='<div class="row"><input class="path" aria-label="同步路径" placeholder="/路径/报告目录 或 ~/reports" value="'+esc(d.path)+'">'+(picker?'<button title="选择文件夹" onclick="pick(this)">'+icon('FolderOpen')+'</button>':'')+'<button class="remove" title="移除目录" onclick="this.parentElement.parentElement.remove()">'+icon('X')+'</button></div><div class="row options"><label><input type="checkbox" class="enabled" '+(d.enabled?'checked':'')+'>启用同步</label><label><input type="checkbox" class="recursive" '+(d.recursive?'checked':'')+'>包含子目录</label><span class="grow"></span><small></small></div>'
 const status=el.querySelector('small')
 status.textContent=!d.enabled?'已停用':d.error||(d.path?d.count+' 份报告':'待添加')
 if(d.error)status.className='warn'
 el.oninput=()=>{status.className='';status.textContent='待保存'}
 by('dirs').append(el)
 if(!d.path)el.querySelector('.path').focus()
}
function folders(){
 document.body.classList.remove('open')
 const fixed=directories.find(d=>d.fixed)
 show('自动同步目录','<p>页面可见时每 60 秒扫描一次。保存后立即同步，停用或移除目录会隐藏相关报告，保留原文件和备注。</p><div id="dirs"></div><button class="accent" onclick="entry()">'+icon('Plus')+'添加目录</button><div class="notice">手动导入区 · 固定保留<br>'+esc(fixed?.path)+'</div><p id="dirError" class="warn" role="alert"></p><div class="row actions"><div class="grow"></div><button onclick="modal.close()">取消</button><button class="btn green" id="saveDirs" onclick="saveDirs()">保存并同步</button></div>')
 modal.classList.add('settings')
 directories.filter(d=>!d.fixed).forEach(entry)
}
const dirValues=()=>directories.filter(d=>!d.fixed).map(({path,enabled,recursive})=>({path,enabled,recursive}))
async function pick(button){
 const field=button.closest('.dir').querySelector('.path')
 button.disabled=true
 try{const result=await post('/pick','');if(result.path){field.value=result.path;field.dispatchEvent(new Event('input',{bubbles:true}))}}
 catch(e){by('dirError').textContent=e.message}finally{button.disabled=false}
}
async function saveDirs(){
 const items=[...by('dirs').children].map(el=>({path:el.querySelector('.path').value.trim(),enabled:el.querySelector('.enabled').checked,recursive:el.querySelector('.recursive').checked}))
 const btn=by('saveDirs')
 btn.disabled=true;btn.textContent='同步中…';by('dirError').textContent=''
 try{
 const data=await post('/directories',JSON.stringify({items,previous:dirValues()}))
 update(data);modal.close();go('全部报告');toast('同步目录已保存，共 '+rows.length+' 份报告')
 }catch(e){by('dirError').textContent=e.message}finally{btn.disabled=false;btn.textContent='保存并同步'}
}
function help(){
 show('使用说明','<p>我的收藏包含已归档报告，去重时展示同一编码中最新的已收藏文件。点击报告名称编辑备注和标签。点击标签可快速筛选，工具栏的「标签」支持任一或全部匹配。点击 ↗ 打开完整报告。勾选 2 至 4 份可跨页对比。勾选报告后点击「归档到分类」，或在「已归档」中点击分类标签移动报告。归档保留原文件。</p><p>默认按运行编码去重，缺少标准编码的报告按 SHA-256 去重。每个编码只展示文件修改时间最新的版本，再按筛选条件展示。点击报告名称查看各版本，切换到「全部文件」可分别管理收藏、备注和归档。</p><button class="accent" onclick="modal.close();folders()">设置同步目录</button>')
}
function exportRows(selected=false){
 const keys=[['name','原文件'],['title','显示名称'],['archiveCategory','归档分类'],['group','类别'],['strategy','并行策略'],['model','模型'],['testTime','测试时间'],['stage','测试类型'],['reason','识别依据'],['code','报告编码'],['files','同编码文件数'],['run','运行标识'],...fields,['tags','标签'],['note','备注'],['source','来源']]
 const list=selected?[...chosen].map(lookup):visible
 const quote=v=>'"'+String(v??'').replace(/^[=+@-](?=.)/,"'$&").replaceAll('"','""')+'"'
 const csv=[keys.map(x=>x[1]),...list.map(r=>keys.map(([k])=>k==='archiveCategory'?(r.archived?categoryName(r):''):r[k]))].map(a=>a.map(quote).join(',')).join('\r\n')
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));a.download='BenchVision-'+(selected?'对比':view)+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000)
}
by('files').onchange=async e=>{
 let ok=0,dup=0,fail=0
 const input=e.target
 for(const file of input.files){
 try{toast('正在导入 '+file.name);const result=await post('/upload',file,{'X-Name':encodeURIComponent(file.name)});if(result.duplicate)dup++;else ok++}
 catch(err){fail++;console.warn(err)}}
 input.value='';await refresh();go('全部报告');toast('新增 '+ok+' 份，重复 '+dup+' 份，失败 '+fail+' 份')
}
by('q').oninput=by('model').onchange=by('size').onchange=()=>{page=1;draw()}
document.addEventListener('keydown',e=>{if(e.key==='/'&&!modal.open&&document.activeElement!==by('q')){e.preventDefault();by('q').focus()}})
modal.onclick=e=>{if(e.target===modal){const r=modal.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)modal.close()}}
refresh();setInterval(()=>{if(!document.hidden&&!modal.open)refresh()},60000)
