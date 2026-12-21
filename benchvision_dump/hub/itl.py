"""Extract client inter-chunk latency (milliseconds) from offline reports."""
import base64
import gzip
import html
import io
import json
import math
import mmap
import re
import zlib

KEYS=('itl','itl50','itl90','itl95','itl99')
MARK=b'<summary>'+ '客户端原始结果'.encode() + b'</summary>'
LIMIT=192*1024*1024


def valid(v):
    return type(v) in (int,float) and math.isfinite(v) and v>=0


def client_record(buf):
    start=buf.find(MARK)
    if start<0:return {}
    start+=len(MARK)
    if buf[start:start+5]==b'<pre>':
        end=buf.find(b'</pre>',start,start+LIMIT)
        if end<0:return {}
        data=html.unescape(buf[start+5:end].decode())
    else:
        from ..compact import BASE, read_client
        compact = buf.find(BASE.encode(), start, start+1024)
        if compact >= 0:
            return read_client(buf, compact, LIMIT)
        marker=b'<script type="application/octet-stream">'
        start=buf.find(marker,start,start+1024)
        if start<0:return {}
        start+=len(marker)
        end=buf.find(b'</script>',start,start+LIMIT)
        if end<0:return {}
        with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(buf[start:end],validate=True))) as f:
            data=f.read(LIMIT+1)
        if len(data)>LIMIT:return {}
    obj=json.loads(data)
    return obj if isinstance(obj,dict) else {}


def stats(metrics):
    out={}
    for key,names in zip(KEYS,[('mean',),('p50','median'),('p90',),('p95',),('p99',)]):
        for name in names:
            for suffix,scale in [('ms',1),('s',1000)]:
                v=metrics.get(name+'_itl_'+suffix)
                if valid(v):
                    out[key]=v*scale
                    break
            if key in out:break
    raw=metrics.get('itls')
    if len(out)<len(KEYS) and isinstance(raw,list):
        values=[x for row in raw for x in (row if isinstance(row,list) else [row]) if valid(x)]
        if values:
            values.sort()
            out.setdefault('itl',math.fsum(values)*1000/len(values))
            for key,q in zip(KEYS[1:],(.5,.9,.95,.99)):
                i=(len(values)-1)*q
                lo=int(i)
                out.setdefault(key,1000*(values[lo]+(values[math.ceil(i)]-values[lo])*(i-lo)))
    if not any(out.values()) and not (isinstance(raw,list) and any(raw)):return {}
    return {k:str(round(v,3)) for k,v in out.items()}


def read_itl(path):
    try:
        with path.open('rb') as f,mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as buf:
            match=re.search(rb'<meta name="benchvision-itl-ms" content="([0-9eE.,+\-]{1,256})">',buf[:131072])
            if match:
                return {k:str(round(float(v),3)) for k,v in zip(KEYS,match[1].split(b',')) if v and valid(float(v))}
            return stats(client_record(buf))
    except (ValueError,TypeError,OverflowError,RecursionError,OSError,EOFError,zlib.error):
        return {}
