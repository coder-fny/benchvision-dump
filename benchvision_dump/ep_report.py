"""EP summaries from numeric events only. Never infer expert balance from DP."""
from collections import defaultdict
from html import escape
from math import isfinite


def valid(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def panel(samples, roles, start, table, distribution, role_heading):
    series, actions, notes = {}, defaultdict(list), set()
    for sample in samples:
        key = sample.get('target_id', '')
        role = roles.get(key) or {'P':'P','D':'D','prefill':'P','decode':'D'}.get(sample.get('role'),'S')
        status = sample.get('ep_status')
        if status == "complete" and not any(e.get("kind")=="eplb" for e in sample.get("events",[])):
            notes.add(key + ' 本轮无有效均衡度样本')
        if status in ('restarted', 'unavailable'):
            notes.add(key + (' 服务已重启，已舍弃跨轮数据' if status=='restarted' else ' 无法读取 EP 计数'))
        if sample.get('ep_lost'):
            notes.add(f"{key} 环形缓冲区丢失 {sample['ep_lost']} 条，统计仅覆盖保留的样本")
        for e in sample.get('events', []):
            kind = e.get('kind')
            stamp = e.get('timestamp_unix', sample.get('timestamp_unix'))
            if not valid(stamp) or stamp < start:
                continue
            t = round(stamp-start, 4)
            if kind == 'eplb':
                vals = [e.get(k) for k in ('balancedness','avg_tokens','max_tokens','step')]
                if not all(map(valid, vals)) or vals[0] > 1 or not vals[2]:
                    continue
                group = (role, key, e.get('model_id'))
                points = series.setdefault(group, [])
                points.append([t,round(vals[0]*100,5),*vals[1:]])
            elif kind in ('rebalance','rearranged','skipped'):
                actions[role, key].append((t,e))

    if not series and not actions:
        msg = '；'.join(sorted(notes)) or '本轮没有有效的 EPLB 日志样本'
        return ('<section id="ep"><h2>EP 负载均衡分析</h2><p>'+escape(msg)+
                '。请检查服务端采集插件及 log_balancedness 设置。DP 请求量无法推算专家负载。</p></section>'), []
    h = '<section id="ep">'+role_heading('ep','EP 负载均衡分析','both')
    traces = []
    for (role,key,model), points in series.items():
        points.sort(key=lambda p:p[0])
        label = key + (' · '+str(model)[:8] if sum(k==key for _,k,_ in series)>1 else '')
        traces.append(dict(role=role, label=label, points=points))
    traces.sort(key=lambda g: ("PDS".index(g["role"]), g["label"]))
    if traces:
        h += ('<label>指标　<select id="epMetric"><option value="1">负载均衡度 %</option>'
              '<option value="2">平均负载 tokens</option><option value="3">最大负载 tokens</option></select></label>'
              '<div id="epLegend" class="legend"></div><div id="epPlot"></div>'
              '<p>每个采样步的均衡度为平均负载 ÷ 最大负载，越接近 100% 越均衡。按日志样本等权统计，悬停查看时间和 Step。横轴为采集时间，连线仅指示趋势。</p>')
    for role in "PDS":
        if not any(r == role for r,_,_ in series) and not any(r == role for r,_ in actions):
            continue
        h += f'<div data-node="{role}">'
        rows = [[g['label'],len(g['points']),*distribution([p[1] for p in g['points']])[:4]]
                for g in traces if g['role']==role]
        if rows:
            h += table(['节点 / 模型','样本','平均 %','最低 %','P50 %','P90 %'], rows)
        for (side,key), items in actions.items():
            if side != role:
                continue
            done = [e for _,e in items if e['kind']=='rearranged']
            skip = sum(e['kind']=='skipped' for _,e in items)
            h += '<h3>'+escape(key)+' · 重平衡日志</h3>'
            h += table(['完成日志条数','跳过日志条数','热点对比条数'],[[len(done),skip,len(items)-len(done)-skip]])
            changes = [[t,e.get('current_mean'),e.get('current_max'),e.get('updated_mean'),e.get('updated_max')]
                       for t,e in items if e['kind']=='rebalance']
            if changes:
                h += table(['时间 s','调整前 mean','调整前 max','调整后 mean','调整后 max'],changes)
        h += '</div>'
    if notes:
        h += '<p>'+escape('；'.join(sorted(notes)))+'</p>'
    return h+'</div></section>', traces


JS = """
function drawEP(role){
 if(!$('epPlot'))return
 const rows=ctx.ep.filter(g=>role==='both'||g.role===role)
 const metric=+$('epMetric').value
 const colors=rows.map((g,i)=>rows.length===1&&g.role==='D'?palette[1]:palette[i%palette.length])
 $('epLegend').replaceChildren(...rows.map((g,i)=>{
  const label=document.createElement('span')
  label.style.color=colors[i];label.textContent='━ '+g.label;return label
 }))
 const groups=rows.map(g=>g.points.map(p=>[p[0],p[metric],p[0].toFixed(3)+' s · Step '+p[4]]))
 plot('epPlot',groups,rows.map(g=>g.label),colors,role==='both')
}
if($('epPlot')){
 const redraw=()=>drawEP(document.querySelector('[data-group="ep"] [aria-selected=true]')?.dataset.role||'both')
 $('epMetric').onchange=redraw
 watchWidth($('epPlot'),redraw)
}
"""
