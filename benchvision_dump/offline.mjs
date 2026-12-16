import {formatReport} from './report-layout.mjs';
import {appendEplb} from './eplb.mjs';
import {readFile, writeFile, rename} from 'node:fs/promises';
import {join} from 'node:path';

const flags = new Set(`model served-model-name dtype quantization max-model-len
tensor-parallel-size data-parallel-size pipeline-parallel-size prefill-context-parallel-size
decode-context-parallel-size enable-expert-parallel enable-prefix-caching no-enable-prefix-caching
gpu-memory-utilization block-size kv-cache-dtype kv-cache-memory-bytes max-num-seqs
max-num-batched-tokens enforce-eager enable-chunked-prefill no-enable-chunked-prefill
async-scheduling no-async-scheduling distributed-executor-backend enable-mfu-metrics
enable-pcp-indexer-sharding pcp-indexer-sharding-min-seq-len`.split(/\s+/));
const aliases = {'-tp':'tensor-parallel-size','-dp':'data-parallel-size','-pp':'pipeline-parallel-size',
  '-pcp':'prefill-context-parallel-size','-dcp':'decode-context-parallel-size','-ep':'enable-expert-parallel','-q':'quantization'};
const nested = new Set(['kv_connector','kv_role','method','num_speculative_tokens','cudagraph_mode',
  'mode','level','enable_pcp_indexer_sharding','pcp_indexer_sharding_min_seq_len','indexer_kv_dtype',
  'enable_flashcomm1','enable_shared_expert_dp','enable_fused_moe','enable_indexer_v2_unsharded']);
function parseArgs(argv) {
  const result = {};
  if (argv?.[0] !== 'serve') return result;
  if (argv[1] && !argv[1].startsWith('-')) result.model = argv[1];
  for (let i=1; i<argv.length; i++) {
    const [key, inline] = argv[i].split(/=(.*)/s);
    const name = Object.hasOwn(aliases,key) ? aliases[key] : key.replace(/^--/,'').replaceAll('_','-');
    if (!key.startsWith('-')) continue;
    const val = inline ?? (argv[i+1] && !argv[i+1].startsWith('-') ? argv[++i] : true);
    if (flags.has(name)) result[name] = val;
    if (['kv-transfer-config','speculative-config','additional-config','compilation-config','-O'].includes(name)) {
      try {
        const obj = JSON.parse(val);
        for (const [k,v] of Object.entries(obj)) {
          if (nested.has(k) && ['string','number','boolean'].includes(typeof v)) result[name+'.'+k]=v;
        }
      } catch { result[name]='无法解析'; }
    }
  }
  return result;
}

export async function enhance({runDir,config,coverage,client,frames,path}) {
  async function optional(file,fallback) {
    try { return JSON.parse(await readFile(join(runDir,'capture',file),'utf8')); }
    catch(e) { if(e.code==='ENOENT') return fallback; throw e; }
  }
  const [html,panel,style,ids,result,preflight] = await Promise.all([
    readFile(path,'utf8'), readFile(new URL('panel.html',import.meta.url),'utf8'),
    readFile(new URL('report-style.html',import.meta.url),'utf8'),
    optional('identity_before.json',[]), optional('capture-result.json',{}), optional('preflight.json',{})
  ]);
  for (const item of [...ids,result,coverage,preflight]) {
    if (item.run_id && item.run_id!==config.run_id) throw Error('Cross-run evidence rejected');
  }
  const bvd = JSON.parse(await readFile(join(runDir,'benchvision.json'),'utf8'));
  if (bvd.id !== config.run_id) throw Error('BenchVision run mismatch');
  const groups = [['BenchVision · 本轮记录', {
    '运行 ID':bvd.id, '压测状态':bvd.status, '拓扑':bvd.topology,
    '归档条件':bvd.eligible?'满足':'未满足，保留本地报告', '服务检查':bvd.validity
  }]];
  function versions(profile) {
    const packages = Object.fromEntries(Object.entries(profile?.pip_list||{}).filter(
      ([key])=>/^(vllm|vllm[-_]ascend|torch|torch[-_]npu|triton|numpy)$/i.test(key)));
    return {'设备':profile?.cards?.length?profile.cards:'未采集','CANN':profile?.cann_version??'未采集',
      '驱动':profile?.driver_versions??'未采集', ...packages};
  }
  groups.push(['BenchVision · 客户端环境',versions(bvd.environment)]);
  for (const [i,m] of bvd.instances.entries()) {
    const argv=m.launch_argv||[];
    const args=argv.includes('serve')?argv.slice(argv.indexOf('serve')):['serve',...argv.slice(Math.max(0,argv.findIndex(x=>x.startsWith('--'))))];
    const env=Object.fromEntries(Object.entries(m.env_snapshot||{}).filter(([k])=>
      /^(ASCEND_(RT_)?VISIBLE_DEVICES|HCCL_BUFFSIZE|OMP_NUM_THREADS|VLLM_USE_V1|VLLM_ASCEND_ENABLE_(FLASHCOMM1|NZ|MLAPO|PREFETCH_MLP))$/.test(k)));
    const fields={...versions(m.runtime_environment),...parseArgs(args),...env};
    for(const k of ['run_id','model','tensor_parallel_size','pipeline_parallel_size','data_parallel_size',
                    'kv_connector','vllm_commit','vllm_version']) if(m[k]!=null)fields[k]=m[k];
    groups.push(['BenchVision · '+(m.role||'服务端')+' #'+(i+1),fields]);
  }
  const workload = {...bvd.workload};
  for (const k of ['model_id','date','backend','num_prompts','max_concurrency','request_rate','burstiness','duration']) {
    if (client[k]!=null) workload[k]=client[k];
  }
  groups.push(['压测配置',workload]);
  for (const t of config.targets) {
    const id = t.target_id;
    const obs = ids.find(x=>x.target_id===id)?.identity?.runtime?.startup_observation;
    const params = parseArgs(obs?.argv_tail);
    const quality = coverage.targets?.find(x=>x.target_id===id);
    const n = frames.filter(f=>f.fetch_windows[id]?.status==='observed').length;
    const gaps = (preflight.checks||[]).filter(x=>x.target_id===id && !x.status.startsWith('available'))
      .map(x=>x.feature+' · '+x.status);
    const env = Object.fromEntries(Object.entries(obs?.environment||{}).filter(([k])=>
      /^(ASCEND_(RT_)?VISIBLE_DEVICES|HCCL_BUFFSIZE|OMP_NUM_THREADS|PYTHONUNBUFFERED|VLLM_LOGGING_LEVEL|VLLM_USE_V1|VLLM_ASCEND_ENABLE_(FLASHCOMM1|NZ|MLAPO|PREFETCH_MLP))$/.test(k)));
    groups.push([t.role+' / '+id,{
      '实例':t.instance_id, 'Engine':t.engine_ids.join(', '),
      '启动参数来源':obs?.argv_tail?.length?'压测前进程快照':'未采集',
      ...params, '环境变量':Object.keys(env).length?env:'未采集',
      '有效抓取 / 已记录时间槽':n+' / '+frames.length+' · '+(100*n/frames.length).toFixed(1)+'%',
      '进程连续性':quality?.continuity?.status??'未核验',
      '抓取或解析失败':quality?.fetch_or_parse_failures??'未知',
      '计数器重置':quality?.counter_resets??'未知',
      '预检缺项':preflight.checks?(gaps.join('，')||'无'):'未提供'
    }]);
  }
  const data=JSON.stringify({groups,status:result.status??'未核验',interval:config.interval_ms??1000})
    .replaceAll('<','\\u003c');
  if (!html.includes('</header>') || !html.includes('id="pd-data"')) throw Error('Unexpected template');
  const page = formatReport(html.replaceAll(runDir,'本轮本地采集目录'), style)
    .replace('</header>',()=>'</header>'+panel.replace('OFFLINE_DATA',()=>data))
    .replace('<head>',`<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">`);
  const report=await appendEplb(page,runDir,config,frames);
  await writeFile(path+'.tmp',report);
  await rename(path+'.tmp',path);
}

const runDir=process.argv[2];
const load=async file=>JSON.parse(await readFile(join(runDir,file),'utf8'));
const [config,coverage,summary,frames]=await Promise.all([
  load('collector-input.json'),load('capture/analysis/coverage.json'),
  load('report/summary.json'),load('report/data.json')
]);
await enhance({runDir,config,coverage,client:summary.client_summary,frames,
               path:join(runDir,'report/report.html')});
