"""Read client statistics from local report HTML without executing scripts."""
import json
import math
import mmap
import re


def quantile(sorted_values, fraction):
    index = (len(sorted_values) - 1) * fraction
    left = int(index)
    return sorted_values[left] + (index-left)*(sorted_values[math.ceil(index)]-sorted_values[left])


def valid(x):
    return type(x) in (int,float) and math.isfinite(x) and x >= 0


def distribution(out, keys, values, average=True):
    if not values or not all(map(valid,values)):
        return
    values.sort()
    for key, value in zip(keys, (sum(values)/len(values) if average else None,
                                 quantile(values,.5),quantile(values,.9))):
        if value is not None:
            out.setdefault(key,str(round(value,3)))


def client_stats(rows, seconds, out):
    good=[r for r in rows if isinstance(r,dict) and 'error' not in r]
    if not good:
        return
    for name,keys,scale in [('ttft_s',('tt','tt50','tt90'),1000),('tpot_ms',('tpAvg','tp','tp90'),1),
                            ('e2e_s',('e2e','e2e50','e2e90'),1000)]:
        subset=[r for r in good if name!='tpot_ms' or not valid(r.get('output')) or r['output']>1]
        if subset and all(valid(r.get(name)) for r in subset):
            distribution(out,keys,[r[name]*scale for r in subset])
    if not valid(seconds) or not 0<seconds<=604800 or not all(
            valid(r.get('end')) and r['end']<=seconds for r in good):
        return
    for key,field in [('q',None),('it','prompt'),('ot','output')]:
        if field and not all(valid(r.get(field)) for r in good):
            continue
        bins=[0]*math.ceil(seconds)
        for r in good:
            bins[min(len(bins)-1,int(r['end']))]+=r[field] if field else 1
        out.setdefault(key,str(round(sum(bins)/seconds,3)))
        bins[-1]/=seconds-len(bins)+1
        distribution(out,(key,key+'50',key+'90'),bins,False)


def read_stats(path,text):
    out={}
    for name,label,keys in [('ttft','TTFT',('tt','tt50','tt90')),('tpot','TPOT',('tpAvg','tp','tp90')),
                            ('e2el','端到端',('e2e','e2e50','e2e90'))]:
        card=re.search('<strong>'+label+r'[^<]*</strong>(.*?)</article>',text,re.S)
        for key,stat,caption in zip(keys,('mean','(?:p50|median)','p90'),('平均','P50','P90')):
            m=re.search(r'<td>'+stat+'_'+name+r'_ms</td><td>([\d,.]+)</td>',text)
            if not m and card:
                m=re.search(caption+r'</small><b>([\d,.]+)</b>',card[1])
            if m:
                out[key]=m[1].replace(',','')
    try:
        with path.open('rb') as stream,mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as buf:
            for marker in (b'id="report-data">[',b'const payload=['):
                i=buf.find(marker)
                if i!=-1:break
            else:return out
            start=i+len(marker)
            stop=re.compile(rb'\],\s*\{').search(buf,start,min(len(buf),start+64000000))
            if not stop:return out
            rows=json.loads(buf[start:stop.start()+1])
            if not isinstance(rows,list):return out
            m=re.compile(rb'"clientSeconds"\s*:\s*([\d.eE+-]+)').search(buf,stop.end())
            if not m:m=re.search(r'总用时 ([\d.]+) s',text)
            client_stats(rows,float(m[1]) if m else None,out)
    except (ValueError,TypeError,OverflowError,OSError,RecursionError):
        pass
    return out


def merge_stats(meta, stats):
    for key,value in stats.items():
        if key not in ('q','it','ot') or meta.get(key,'-') in ('','-',None):
            meta[key]=value
    if str(meta.get('ol')) in ('1','1.0') and all(
            str(meta.get(k,'-')) in ('-', '0','0.0','0.00','0.000','') for k in ('tpAvg','tp','tp90')):
        meta.update(tpAvg='-',tp='-',tp90='-')
