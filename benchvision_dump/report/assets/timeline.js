// Inlined once per offline report. All coordinates come from the original scheduled slots.
const root = document.getElementById('bv-timeline');
const get = id => root.querySelector('#bt-' + id);
const frames = JSON.parse(document.getElementById('pd-data').textContent);
const last = frames.length - 1;
if (last < 0) return;
const ok = Number.isFinite;
const time = i => frames[i].t * 60;
const gap = i => i > 0 && time(i)-time(i-1) > options.interval * .0015;
const roles = ['P','D'].filter(role => Object.keys(frames[0][role]).length);
const engines = roles.flatMap(role => Object.entries(frames[0][role]).map(([id,e]) =>
  ({role, id, target:e.source_target, key:role+'/'+id})));
const targets = [...new Set(engines.map(e => e.target))];
const labelRole = role => options.single ? '单实例' : role;
const point = (i,e) => frames[i][e.role][e.id];
const idle = i => engines.every(e => {
  const p = point(i,e);
  return p.num_requests_running===0 && p.num_requests_waiting===0;
});
let firstActive=0, lastActive=last;
while(firstActive<=last && idle(firstActive)) firstActive++;
while(lastActive>=0 && idle(lastActive)) lastActive--;
const activity = firstActive>lastActive ? [0,last] : [Math.max(0,firstActive-2),Math.min(last,lastActive+2)];
const delta = (i,e,key) => {
  if(!i || !point(i,e).counter_rates_allowed || gap(i)) return null;
  const a=point(i-1,e)[key], b=point(i,e)[key];
  return ok(a) && ok(b) && b>=a ? b-a : null;
};
const specs = {
  running:['运行请求','请求数','#2666cf','num_requests_running'],
  waiting:['等待请求','请求数','#da7118','num_requests_waiting'],
  kv:['KV Cache','%','#008775','kv_cache_usage_perc'],
  capacity:['等待 · capacity','请求数','#aa4682','num_requests_waiting_by_reason:capacity'],
  deferred:['等待 · deferred','请求数','#7859ce','num_requests_waiting_by_reason:deferred'],
  qps:['完成速率 QPS','req/s','#8056c2'],
  completed:['累计完成','请求数','#187a9e'],
  queries:['外部 KV 累计查询','tokens','#216fac','external_prefix_cache_queries_total'],
  hits:['外部 KV 累计命中','tokens','#ae5a27','external_prefix_cache_hits_total'],
  queryRate:['外部 KV 查询速率','token/s','#007e9c','external_prefix_cache_queries_total'],
  hitRate:['外部 KV 命中速率','token/s','#cd566c','external_prefix_cache_hits_total'],
  al:[options.bonus?'接受长度 AL（含目标 token）':'接受长度 AL（draft）','token/轮','#b34467'],
  current_mean:['EPLB · 当前层均值','×','#744ab9'],
  current_max:['EPLB · 当前最差层','×','#ac476d'],
  update_mean:['EPLB · 方案估算均值','×','#10859f'],
  update_max:['EPLB · 方案估算最差层','×','#996323'],
  balancedness:['EPLB · 均衡度','%','#a54187']
};
const expertKeys = ['current_mean','current_max','update_mean','update_max','balancedness'];
const experts = options.experts.map(s => {
  const slots = new Map(s.points.map(p=>[p.slot,p]));
  return {...s, slots};
});
const accepted = 'spec_decode_num_accepted_tokens_total', drafts = 'spec_decode_num_drafts_total';
const has = key => {
  if(expertKeys.includes(key)) return experts.some(s=>s.points.some(p=>ok(p[key])));
  if(key==='qps') return Object.keys(options.rates).length>0;
  if(key==='completed') return engines.some(e=>ok(point(0,e).request_success_total));
  return frames.some((f,i)=>engines.some(e=>{
    if(key==='al') return e.role==='D' && delta(i,e,drafts)>0 && ok(delta(i,e,accepted));
    const field=specs[key][3];
    return ok(key.endsWith('Rate') ? delta(i,e,field) : point(i,e)[field]);
  }));
};
const available = new Set(Object.keys(specs).filter(has));
const presets = {
  '请求负载':['running','waiting','kv'],
  '吞吐分析':['running','waiting',available.has('qps')?'qps':'completed'],
  '排队分析':['waiting','capacity','deferred'],
  'PD 负载对比':['running','waiting'],
  '专家负载分析':['running','kv',...expertKeys.slice(0,2),'balancedness']
};
const filters = {metrics:new Set(),instances:new Set(targets),engines:new Set(engines.map(e=>e.key))};
const hidden = new Set();
let preset='', picker='', lines=[], visible=[], panels=[], index=0, locked=false;
let [lo,hi]=activity;
let left=0, right=0;
const el = (tag,text,cls) => {
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  if(cls) node.className=cls;
  return node;
};
const svgEl=(parent,tag,attrs,text)=>{
  const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [k,v] of Object.entries(attrs)) node.setAttribute(k,v);
  if(text!==undefined) node.textContent=text;
  parent.append(node);
  return node;
};
const sum = (members,read) => {
  let total=0;
  for(const e of members){
    const value=read(e);
    if(!ok(value)) return null;
    total+=value;
  }
  return total;
};
function values(key,members){
  let count=0;
  return frames.map((f,i)=>{
    if(key==='completed'){
      if(count===null) return null;
      const change=sum(members,e=>{
        const prev=point(Math.max(0,i-1),e).request_success_total, cur=point(i,e).request_success_total;
        return ok(prev)&&ok(cur)&&cur>=prev ? cur-prev : null;
      });
      count=change===null ? null : count+change;
      return count;
    }
    if(key==='qps') return sum(members,e=>options.rates[e.role]?.[e.id]?.[i]);
    if(key==='al'){
      const n=sum(members,e=>delta(i,e,accepted)), d=sum(members,e=>delta(i,e,drafts));
      return ok(n)&&d>0 ? n/d+Number(options.bonus) : null;
    }
    const field=specs[key][3];
    if(key.endsWith('Rate')){
      const change=sum(members,e=>delta(i,e,field));
      return ok(change) ? change/(time(i)-time(i-1)) : null;
    }
    const result=sum(members,e=>point(i,e)[field]);
    return key==='kv' && ok(result) ? 100*result/members.length : result;
  });
}
const inRole = e => get('role').value==='all' || get('role').value===e.role;
const inInstance = e => inRole(e) && filters.instances.has(e.target);
const selected = () => engines.filter(e=>inInstance(e) && filters.engines.has(e.key));
function buildLines(){
  lines=[];
  const members=selected(),level=get('level').value,groups=new Map();
  for(const e of members){
    const group=level==='engine'? e.key : level==='instance'? e.role+'/'+e.target : e.role;
    if(!groups.has(group)) groups.set(group,[]);
    groups.get(group).push(e);
  }
  function add(key,group,data,ordinal,role){
    if(!data.some(ok)) return;
    const [title,unit,base]=specs[key];
    const alt={running:'#cb4168',waiting:'#8c58cd',kv:'#518824',qps:'#007d91',completed:'#754ab3',
      capacity:'#18658b',deferred:'#926417',queries:'#8e50a4',hits:'#417a50'};
    const color=ordinal===0 ? base : ordinal===1 && alt[key] ? alt[key] :
      'hsl('+((ordinal*137+Object.keys(specs).indexOf(key)*47+204)%360)+' 63% 43%)';
    const name=(group?group+' · ':'')+title;
    lines.push({key,unit,name,data,color,uid:JSON.stringify([key,group,ordinal]),dash:role==='D'&&roles.length>1});
  }
  for(const key of filters.metrics){
    let ordinal=0;
    if(expertKeys.includes(key)){
      for(const s of experts){
        if(!members.some(e=>e.role===s.role&&e.target===s.target)) continue;
        const labels=s.labels.map(([k,v])=>k+'='+v).join(' ');
        const data=frames.map((f,i)=>{
          const v=s.slots.get(i)?.[key];
          return ok(v) ? v*(key==='balancedness'?100:1) : null;
        });
        add(key,[s.target,labels].filter(Boolean).join(' '),data,ordinal++,s.role);
      }
      continue;
    }
    for(const [group,items] of groups){
      const role=items[0].role;
      if(key==='al'&&role!=='D') continue;
      const name=level==='role' ? (options.single?'':labelRole(role)) : group;
      add(key,name,values(key,items),ordinal++,role);
    }
  }
}
function unavailableReason(key){
  if(available.has(key)) return specs[key][1];
  if(expertKeys.includes(key)) return '无对齐采样';
  if(key==='qps') return '无已核验的 10 秒计数窗口';
  if(key==='al') return '无有效 draft 增量';
  if(key.endsWith('Rate')) return '无已核验的计数增量';
  return '本轮未采集';
}
function pickPreset(name){
  preset=name;
  filters.metrics=new Set(presets[name].filter(k=>available.has(k)));
  if(name==='PD 负载对比'){
    get('role').value='all';
    get('level').value='role';
    filters.instances=new Set(targets);
    filters.engines=new Set(engines.map(e=>e.key));
  }
  closePicker();
  refresh();
}
if(roles.length>1) get('role').add(new Option('全部','all'));
for(const r of roles) get('role').add(new Option(labelRole(r),r));
get('role').disabled=roles.length===1;
for(const [name,keys] of Object.entries(presets)){
  const b=el('button',name);
  if(name==='PD 负载对比'&&roles.length<2) continue;
  if(name==='专家负载分析'&&!expertKeys.some(k=>available.has(k))) continue;
  b.onclick=()=>pickPreset(name);
  get('presets').append(b);
}
const choices=()=>{
  if(picker==='metrics') return Object.entries(specs).map(([key,[name,unit]])=>
    [key,name,unavailableReason(key),!available.has(key)]);
  if(picker==='instances') return targets.filter(t=>engines.some(e=>inRole(e)&&e.target===t)).map(t=>[t,t]);
  return engines.filter(inInstance).map(e=>[e.key,e.key]);
};
function closePicker(){
  if(picker) get(picker).setAttribute('aria-expanded','false');
  get('picker').hidden=true;
  picker='';
}
function renderChoices(){
  const query=get('search').value.trim().toLowerCase();
  const list=get('options');
  list.replaceChildren();
  for(const [key,name,unit,unavailable] of choices()){
    if(!(name+' '+key).toLowerCase().includes(query)) continue;
    const label=el('label'), box=el('input');
    box.type='checkbox';box.value=key;
    box.checked=filters[picker].has(key);
    box.disabled=Boolean(unavailable);
    box.onchange=()=>{
      if(box.checked) filters[picker].add(key);
      else filters[picker].delete(key);
      if(picker==='metrics') preset='';
      refresh();
    };
    label.append(box,el('span',name));
    if(unit) label.append(el('small',unit));
    list.append(label);
  }
  if(!list.childElementCount) list.append(el('small','没有匹配项，请检查角色、实例或搜索词。'));
}
for(const key of Object.keys(filters)){
  get(key).onclick=()=>{
    const current=picker;
    closePicker();
    if(current===key) return;
    picker=key;
    get(key).setAttribute('aria-expanded','true');
    get('picker').hidden=false;
    get('search').value='';
    get('search').placeholder='搜索'+({metrics:'指标',instances:'实例',engines:'Engine'})[key];
    renderChoices();
    get('search').focus({preventScroll:true});
  };
}
get('search').oninput=renderChoices;
get('done').onclick=closePicker;
for(const action of ['all','none']){
  get(action).onclick=()=>{
    for(const box of get('options').querySelectorAll('input:enabled')){
      box.checked=action==='all';
      if(box.checked) filters[picker].add(box.value);
      else filters[picker].delete(box.value);
    }
    if(picker==='metrics') preset='';
    refresh();
  };
}
for(const name of ['role','level']) get(name).onchange=()=>{closePicker();refresh();};

const fmt=(v,unit='')=>{
  if(!ok(v)) return '—';
  const text=v!==0 && Math.abs(v)<.001 ? v.toPrecision(3) : v.toLocaleString('en-US',{maximumFractionDigits:3});
  if(unit==='请求数') return text+' 个';
  return text+(unit?(['%','×'].includes(unit)?'':' ')+unit:'');
};
const elapsed=seconds=>{
  const ms=Math.round(seconds*1000);
  if(ms<60000) return ms/1000+'s';
  return Math.floor(ms/60000)+':'+String(Math.floor(ms/1000)%60).padStart(2,'0')+
    (ms%1000?'.'+String(ms%1000).padStart(3,'0'):'');
};
const clock=i=>frames[i].time.slice(11,23);
const clamp=(v,a,b)=>Math.min(b,Math.max(a,v));
const x=i=>left+(time(i)-time(lo))/(time(hi)-time(lo))*(right-left);
function nearest(px){
  let a=lo,b=hi;
  while(b-a>1){
    const mid=(a+b)>>1;
    if(x(mid)<px) a=mid;
    else b=mid;
  }
  return px-x(a)<x(b)-px?a:b;
}
function marker(line){
  const m=el('i',undefined,'bt-mark'+(line.dash?' bt-dash':''));
  m.style.setProperty('--color',line.color);
  return m;
}
function axisMax(lines,unit){
  let peak=0;
  for(const line of lines) for(let i=lo;i<=hi;i++) if(ok(line.data[i])) peak=Math.max(peak,line.data[i]);
  if(!peak) return unit==='请求数'?4:1;
  if(unit==='%' && peak>80 && peak<=100) return 100;
  const base=10**Math.floor(Math.log10(peak/4));
  const step=[1,1.25,1.5,2,2.5,3,4,5,6,8,10].find(v=>4*v*base>=peak) || 10;
  return 4*(unit==='请求数'||unit==='tokens'?Math.ceil(step*base):step*base);
}
function axisLabel(n){
  if(n>=1e6) return +(n/1e6).toPrecision(4)+'M';
  if(n>=1e4) return +(n/1e3).toPrecision(4)+'k';
  return String(+n.toPrecision(5));
}
function drawLane(group,w,linked,bottom){
  const units=[...new Set(group.map(s=>s.unit))];
  const big=root.matches(':fullscreen,.bt-wide');
  const top=34,base=top+(linked?(big?190:135):(big?Math.max(260,innerHeight-492):w<580?194:258));
  const height=base+(bottom?34:16);
  const svg=svgEl(get('plots'),'svg',{viewBox:'0 0 '+w+' '+height,role:'img','aria-label':group.map(l=>l.name).join('、')});
  const scale=new Map();
  const border='var(--border)';
  const text=(x,y,t,anchor='start',fill='currentColor')=>svgEl(svg,'text',{x,y,fill,'text-anchor':anchor},t);
  for(let i=0;i<=4;i++){
    const y=base-(base-top)*i/4;
    svgEl(svg,'line',{x1:left,y1:y,x2:right,y2:y,stroke:border,'stroke-dasharray':i?'4 4':'none'});
  }
  units.forEach((unit,side)=>{
    const series=group.filter(s=>s.unit===unit);
    const max=axisMax(series,unit);
    const heading=linked?specs[group[0].key][0]+' · '+unit:
      unit==='%'&&series.every(s=>s.key==='kv')?'KV Cache (%)':unit;
    const color=series.length===1?series[0].color:'currentColor';
    text(side?right:left,16,heading,side?'end':'start',color).setAttribute('font-weight','600');
    for(let i=0;i<=4;i++){
      const v=max*i/4, y=base-(base-top)*i/4;
      const tick=text(side?right+8:left-8,y+4,axisLabel(v),side?'start':'end',color);
      if(tick.textContent.length>6) tick.setAttribute('font-size','10');
    }
    scale.set(unit,v=>base-v/max*(base-top));
  });
  const ticks=Math.min(hi-lo+1,Math.max(2,Math.floor((right-left)/104)+1));
  let prevTick=-Infinity;
  for(let k=0;k<ticks;k++){
    const slot=nearest(left+(right-left)*k/(ticks-1));
    const t=time(slot), pos=x(slot);
    if(k!==ticks-1 && (pos-prevTick<65 || (right-pos<65 && k>0))) continue;
    prevTick=pos;
    svgEl(svg,'line',{x1:pos,x2:pos,y1:top,y2:base,stroke:border,opacity:.48});
    if(bottom) text(pos,base+23,elapsed(t),k===0?'start':k===ticks-1?'end':'middle');
  }
  const dots=[];
  for(const line of group){
    const y=scale.get(line.unit);
    let d='',prev=false,points='';
    for(let i=lo;i<=hi;i++){
      const v=line.data[i];
      if(!ok(v)){prev=false;continue;}
      const a=x(i).toFixed(2),b=y(v).toFixed(2);
      const connected=prev&&!gap(i);
      d+=(connected?'L':'M')+a+','+b;
      if((hi-lo<35 && group.length<=6)||(!connected && (i===hi||gap(i+1)||!ok(line.data[i+1]))))
        points+='M'+a+','+b+'h.01';
      prev=true;
    }
    const attrs={stroke:line.color,fill:'none','stroke-linejoin':'round','stroke-linecap':'round'};
    svgEl(svg,'path',{...attrs,d,'stroke-width':group.length>10?1.35:2.2,'stroke-dasharray':line.dash?'6 5':'none'});
    if(points) svgEl(svg,'path',{...attrs,d:points,'stroke-width':4});
    dots.push({line,y,node:svgEl(svg,'circle',{r:4,fill:line.color,stroke:'var(--background)','stroke-width':1.6})});
  }
  const cursor=svgEl(svg,'line',{stroke:'currentColor',y1:top,y2:base,'stroke-dasharray':'3 3'});
  panels.push({dots,cursor});
}
const tip=el('div',undefined,'bt-tip');
const mini=get('mini'), plot=get('plots');
function sampleRows(){
  if(!get('samples').open) return;
  const members=selected();
  get('stamp').textContent=frames[index].time+' · '+(index+1)+' / '+frames.length+
    (members.length ? '' : ' · 请选择实例和 Engine');
  const rows=members.map(e=>{
    const tr=el('tr'), r=point(index,e);
    tr.append(el('td',labelRole(e.role)+' / '+e.id));
    for(const key of ['running','waiting','capacity','deferred','kv','queries','hits']){
      const v=r?.[specs[key][3]];
      tr.append(el('td',key==='kv'&&ok(v)?fmt(v*100,'%'):fmt(v)));
    }
    return tr;
  });
  get('rows').replaceChildren(...rows);
}
get('samples').ontoggle=sampleRows;
function inspect(i,hoverY){
  index=clamp(i,lo,hi);
  sampleRows();
  const pos=x(index);
  for(const {dots,cursor} of panels){
    cursor.setAttribute('x1',pos);cursor.setAttribute('x2',pos);
    for(const {node,line,y} of dots){
      const v=line.data[index];
      node.style.display=ok(v)?'':'none';
      if(ok(v)){ node.setAttribute('cx',pos);node.setAttribute('cy',y(v)); }
    }
  }
  get('clock').textContent=clock(index);
  get('clock').title=frames[index].time;
  get('index').textContent=(index+1)+' / '+frames.length+'　+'+elapsed(time(index));
  get('prev').disabled=index===lo;get('next').disabled=index===hi;
  get('lock').textContent=locked?'解锁':'锁定';
  get('lock').setAttribute('aria-pressed',String(locked));
  for(const s of visible) s.value.textContent=fmt(s.data[index],s.unit);
  tip.hidden=hoverY===undefined || !visible.length;
  if(!tip.hidden){
    tip.replaceChildren(el('b',clock(index)+(locked?' · 已锁定':'')));
    for(const s of visible.slice(0,8)){
      const row=el('div');
      row.append(marker(s),el('span',s.name),el('b',s.value.textContent));
      tip.append(row);
    }
    if(visible.length>8) tip.append(el('small','下方可查看全部 '+visible.length+' 条曲线'));
    tip.style.left=clamp(pos+tip.offsetWidth+20>plot.clientWidth?pos-tip.offsetWidth-12:pos+12,0,plot.clientWidth-tip.offsetWidth)+'px';
    tip.style.top=clamp(hoverY-34,0,plot.clientHeight-tip.offsetHeight)+'px';
  }
}
function drawMini(){
  const w=mini.clientWidth, h=mini.clientHeight, ratio=window.devicePixelRatio||1;
  mini.width=w*ratio;mini.height=h*ratio;
  const ctx=mini.getContext('2d');ctx.scale(ratio,ratio);
  if(!visible.length) return;
  const s=visible.find(l=>l.data.some(v=>v>0)) || visible[0], max=s.data.reduce((peak,v)=>ok(v)?Math.max(peak,v):peak,0)||1;
  mini.title='全程概览 · '+s.name;
  ctx.beginPath();ctx.strokeStyle=s.color;ctx.lineWidth=1.6;
  let prev=false;
  s.data.forEach((v,i)=>{
    if(!ok(v)){prev=false;return;}
    const px=5+i/last*(w-10),py=h-5-v/max*(h-11);
    if(!prev||gap(i)) ctx.moveTo(px,py);else ctx.lineTo(px,py);
    prev=true;
  });
  ctx.stroke();
}
function paint(){
  const w=plot.clientWidth;
  if(w<100) return;
  panels=[];
  plot.replaceChildren();
  const units=new Set(visible.map(l=>l.unit));
  const linked=get('mode').value==='linked'||units.size>2;
  const lanes=new Map();
  for(const line of visible){
    const key=linked?line.key:'all';
    if(!lanes.has(key)) lanes.set(key,[]);
    lanes.get(key).push(line);
  }
  left=w<500?51:68;
  right=w-(!linked&&units.size===2?left:16);
  let n=0;
  for(const lane of lanes.values()) drawLane(lane,w,linked,++n===lanes.size);
  if(!lanes.size) plot.append(el('div',lines.length?'全部曲线已隐藏，请点击图例恢复。':'请检查指标、角色、实例与 Engine 选择。', 'bt-empty'));
  plot.append(tip);
  const notes=[];
  if(units.size>2 && get('mode').value==='overlay') notes.push('超过两种单位，当前自动使用多图联动。');
  if(preset==='吞吐分析'&&!available.has('qps')) notes.push(available.has('completed')?
    '无有效 QPS 窗口，显示相对采集首点的累计完成数。':'未取得可用的完成计数或 QPS。');
  if(preset==='排队分析'&&['capacity','deferred'].some(k=>!available.has(k))) notes.push('本轮缺少部分等待原因指标。');
  const missing=[...filters.metrics].filter(k=>!lines.some(l=>l.key===k));
  if(missing.length) notes.push('当前选择无数据 · '+missing.map(k=>specs[k][0]).join('、'));
  if(visible.some(l=>!l.data.slice(lo,hi+1).some(ok))) notes.push('部分曲线在此窗口内没有有效采样。');
  get('notice').textContent=notes.join(' ');
  get('notice').hidden=!notes.length;
  get('summary').textContent=targets.length+' 个实例 · '+engines.length+' 个 Engine · '+visible.length+' 条曲线';
  get('range').textContent=elapsed(time(lo))+' – '+elapsed(time(hi))+'　·　'+(hi-lo+1)+' / '+frames.length+' 个采样点';
  get('left').value=lo;get('right').value=hi;
  get('shade').style.left=lo/last*100+'%';
  get('shade').style.right=(1-hi/last)*100+'%';
  inspect(index);
}
get('mode').onchange=paint;
function showLines(){
  visible=lines.filter(l=>!hidden.has(l.uid));
  const host=get('values');
  host.replaceChildren();
  for(const line of visible){
    const card=el('div'),name=el('span');
    name.append(marker(line),el('span',line.name));
    line.value=el('strong');
    card.append(name,line.value);host.append(card);
  }
  drawMini();
  paint();
}
function refresh(){
  hidden.clear();
  buildLines();
  const filtered=selected();
  get('instances').textContent='实例 '+new Set(filtered.map(e=>e.target)).size+'/'+targets.length+' ▾';
  get('engines').textContent='Engine '+filtered.length+'/'+engines.length+' ▾';
  get('metrics').textContent='＋ 选择指标 ('+filters.metrics.size+')';
  for(const b of get('presets').children) b.setAttribute('aria-pressed',String(b.textContent===preset));
  const legend=get('legend');
  legend.replaceChildren();
  for(const line of lines){
    const button=el('button');
    button.append(marker(line),el('span',line.name));
    button.setAttribute('aria-pressed','true');
    button.onclick=()=>{
      if(hidden.has(line.uid)) hidden.delete(line.uid);
      else hidden.add(line.uid);
      button.setAttribute('aria-pressed',String(!hidden.has(line.uid)));
      showLines();
    };
    legend.append(button);
  }
  const note=['横轴为距采集首点的时间，断线表示缺测。'];
  if(roles.length===2) note.push('P 侧实线，D 侧虚线，分别统计。');
  if(get('level').value!=='engine') note.push('所选 Engine 的请求数求和，KV 占用取算术平均。');
  if(filters.metrics.has('completed')) note.push('累计完成相对采集首点计算。');
  if(filters.metrics.has('qps')) note.push('QPS 按实际抓取间隔计算，滚动窗口约 10 秒。');
  if(filters.metrics.has('al')) note.push('AL 取 D 侧接受增量与 draft 轮数增量之比'+(options.bonus?'，含目标 token。':'。'));
  if([...filters.metrics].some(k=>expertKeys.includes(k))) note.push('EPLB 保留实例粒度，仅包含已对齐采样槽的指标。');
  get('note').textContent=note.join(' ');
  showLines();
}

function setWindow(a,b,type){
  lo=clamp(a,0,last-1);hi=clamp(b,lo+1,last);
  get('window').value=type;
  paint();
}
get('window').onchange=()=>{
  const type=get('window').value;
  const [a,b]=type==='activity'?activity:[0,last];
  setWindow(a,b,type);
};
for(const id of ['left','right']){
  const input=get(id);input.min=0;input.max=last;
  input.oninput=()=>id==='left'?setWindow(Math.min(+input.value,hi-1),hi,'custom'):
    setWindow(lo,Math.max(+input.value,lo+1),'custom');
}
const shade=get('shade');
shade.onpointerdown=e=>{
  const start=e.clientX,a=lo,span=hi-lo;
  shade.setPointerCapture(e.pointerId);
  shade.onpointermove=event=>{
    const next=clamp(a+Math.round((event.clientX-start)/mini.clientWidth*last),0,last-span);
    setWindow(next,next+span,'custom');
  };
  shade.onlostpointercapture=()=>{shade.onpointermove=null;};
};
const pointer=e=>nearest(e.clientX-plot.getBoundingClientRect().left);
const tipY=e=>e.clientY-plot.getBoundingClientRect().top;
plot.onpointermove=e=>{
  if(!locked && e.pointerType!=='touch') inspect(pointer(e),tipY(e));
};
plot.onpointerleave=()=>{tip.hidden=true;};
plot.onclick=e=>{
  if(!visible.length) return;
  const i=pointer(e);
  locked=!locked||i!==index;
  inspect(i,tipY(e));
};
const step=n=>{locked=true;inspect(index+n);};
get('prev').onclick=()=>step(-1);
get('next').onclick=()=>step(1);
get('lock').onclick=()=>{locked=!locked;inspect(index);};
plot.onkeydown=e=>{
  if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();step(e.key==='ArrowRight'?1:-1);}
  if(e.key==='Enter') get('lock').click();
};
const full=get('full');
function resize(){if(last>0){drawMini();paint();}}
function syncFull(){
  const expanded=document.fullscreenElement===root||root.classList.contains('bt-wide');
  full.textContent=expanded?'退出全屏':'⛶　全屏';
  requestAnimationFrame(resize);
}
full.onclick=async()=>{
  if(document.fullscreenElement===root) await document.exitFullscreen();
  else if(root.classList.contains('bt-wide')) root.classList.remove('bt-wide');
  else {
    try { await root.requestFullscreen(); }
    catch { root.classList.add('bt-wide'); }
  }
  syncFull();
};
document.addEventListener('fullscreenchange',syncFull);
document.addEventListener('keydown',e=>{
  if(e.key!=='Escape') return;
  if(picker) closePicker();
  else if(root.classList.contains('bt-wide')){root.classList.remove('bt-wide');syncFull();}
  else if(locked){locked=false;inspect(index);}
});
function reset(){
  get('mode').value='overlay';get('level').value='role';get('role').selectedIndex=0;
  filters.instances=new Set(targets);filters.engines=new Set(engines.map(e=>e.key));
  get('window').value='activity';
  [lo,hi]=activity;
  locked=false;
  index=Math.round((lo+hi)/2);
  pickPreset('请求负载');
}
root.hidden=false;
if(last===0){
  for(const child of root.querySelector('.bt-body').children) child.hidden=child!==get('samples');
  get('summary').textContent='仅有一个采样点';
  get('samples').open=true;
  sampleRows();
  return;
}
get('reset').onclick=reset;
reset();
if(window.ResizeObserver) new ResizeObserver(resize).observe(mini);
else window.addEventListener('resize',resize);
