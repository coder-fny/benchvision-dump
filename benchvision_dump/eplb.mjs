import {createReadStream} from 'node:fs';
import {readFile,writeFile} from 'node:fs/promises';
import {createInterface} from 'node:readline';
import {join} from 'node:path';

// Observer retains all metric families in normalized/metrics.jsonl. Join on
// actual fetch starts, excluding boundary snapshots and failed scrapes.
export async function collectEplb(dir,config,frames){
  const readLogs=async()=>{
    try{return JSON.parse(await readFile(join(dir,'eplb-log.json'),'utf8'))}
    catch(e){if(e.code!=='ENOENT')throw e;return {events:[],warnings:[]}}
  };
  const logs=await readLogs();
  if(logs.run_id && logs.run_id!==config.run_id)throw Error('EPLB log run mismatch');
  const warnings=new Set(logs.warnings), groups=new Map();
  function add(info,point){
    const key=JSON.stringify(info);
    if(!groups.has(key))groups.set(key,{...info,points:[]});
    groups.get(key).points.push(point);
  }
  const targets=new Map(config.targets.map(t=>[t.target_id,t.role]));
  for(const {target,file,model,...point} of logs.events){
    if(!targets.has(target))throw Error('EPLB target mismatch');
    add({target,role:targets.get(target),source:'log',file,model},point)
  }
  const slots=new Map();
  frames.forEach((frame,i)=>{
    for(const [id,w] of Object.entries(frame.fetch_windows||{})){
      if(w.status==='observed'&&w.fetch_start) slots.set(id+'|'+w.fetch_start,i);
    }
  });
  const prefix='eplb:expert_hotness:';
  const path=join(dir,'capture/normalized/metrics.jsonl');
  const input=createReadStream(path);
  try{
    const samples=new Map();
    for await(const line of createInterface({input,crlfDelay:Infinity})){
      if(!line.includes(prefix))continue;
      const r=JSON.parse(line), target=r.target_id;
      if(r.run_id!==config.run_id || !targets.has(target))throw Error('EPLB metric run or target mismatch');
      const i=slots.get(target+'|'+r.fetch_start);
      if(i===undefined||!r.name.startsWith(prefix))continue;
      const suffix=r.name.slice(prefix.length);
      const {phase,layer,...labels}=r.labels||{};
      let field=suffix;
      if(suffix==='imbalance'){
        if(!['current','update'].includes(phase)||!/^\d+$/.test(layer))continue;
        field=phase+'_'+layer;
      }else if(!['current_mean','current_max','update_mean','update_max'].includes(suffix))continue;
      if(!Number.isFinite(r.value)||r.value<1){warnings.add(target+' 已排除无效峰均比');continue}
      const labelsKey=JSON.stringify(Object.entries(labels).sort());
      const group={target,role:targets.get(target),source:'metrics',labels:JSON.parse(labelsKey)};
      const key=JSON.stringify([target,i,labelsKey]);
      if(!samples.has(key))samples.set(key,{group,point:{slot:i,time:r.fetch_start,layers:{}}});
      const {point}=samples.get(key);
      const obj=suffix==='imbalance'?(point.layers[layer]??={}):point;
      const k=suffix==='imbalance'?phase:field;
      if(Object.hasOwn(obj,k)){obj[k]=null;warnings.add(target+' 重复指标已排除')}
      else obj[k]=r.value
    }
    for(const {group,point} of samples.values()){
      for(const phase of ['current','update']){
        const ratios=Object.values(point.layers).map(v=>v[phase]).filter(Number.isFinite);
        if(ratios.length){
          point[phase+'_max']??=ratios.reduce((a,b)=>Math.max(a,b));
          point[phase+'_mean']??=ratios.reduce((a,b)=>a+b,0)/ratios.length;
        }
      }
      if(Number.isFinite(point.current_mean)||Number.isFinite(point.current_max))add(group,point)
    }
  }catch(e){
    if(e.code!=='ENOENT')throw e;
    warnings.add('缺少归一化指标文件')
  }finally{input.destroy()}
  const data={run_id:config.run_id,warnings:[...warnings],series:[...groups.values()]};
  await writeFile(join(dir,'report/eplb.json'),JSON.stringify(data));
  return data
}

// Insert a single section without changing any of Observer's existing charts.
export async function appendEplb(page,dir,config,frames){
  const data=await collectEplb(dir,config,frames);
  if(!data.series.length && !data.warnings.length && !config.eplb_logs?.length)return page;
  const [panel,script]=await Promise.all(['eplb-panel.html','eplb-view.mjs'].map(
    file=>readFile(new URL(file,import.meta.url),'utf8')));
  const payload=JSON.stringify(data).replaceAll('<','\\u003c');
  const section=panel+'<script>\n(()=>{\n'+script.replace('export function','function')+
    '\nshowEplb(document.getElementById("eplb"),'+payload+','+(config.scenario_kind==='single')+');\n})();\n</script>';
  const anchor='<section class="server-metric-section" id="server-estimates">';
  return page.replace(page.includes(anchor)?anchor:'</main>',match=>section+match);
}
