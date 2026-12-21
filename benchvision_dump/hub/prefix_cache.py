"""Read per-role token counters without loading embedded time series."""
import html
import json
import re


def counters(text):
    nodes={}
    for attrs,body in re.findall(r'<article([^>]*)>(.*?)</article>',text,re.S):
        name=re.search(r'<h[23]>([^<]+)',body)
        if not name or '观测指标' not in body:continue
        role=re.search(r'data-node="([PDS])"',attrs)
        role=role[1] if role else name[1][:1]
        if role not in ('P','D','S'):continue
        delta={k:int(v.replace(',','')) for k,v in re.findall(
            r'<td>((?:local|external)_(?:hits|queries))</td><td>([0-9,]+)</td>',body)}
        nodes[name[1]]=(role,delta)
    if not nodes:
        m=re.search(r'<summary>采集覆盖与开销</summary><pre>(.*?)</pre>',text,re.S)
        if m:
            try:
                summary=json.loads(html.unescape(m[1]))['summary']
                for key,item in summary.items():
                    if re.fullmatch('[PDS][0-9]*',key):nodes[key]=(key[0],item['delta'])
            except (KeyError,ValueError,TypeError,AttributeError):return {}
    out={}
    for role in ('P','D','S'):
        group=[d for r,d in nodes.values() if r==role]
        if not group:continue
        for tier in ('local','external'):
            for metric in ('queries','hits'):
                vals=[d.get(tier+'_'+metric) for d in group if isinstance(d,dict)]
                if len(vals)==len(group) and all(isinstance(v,(float,int)) and v>=0 for v in vals):
                    out[role+'_'+tier+'_'+metric]=sum(vals)
    return out
