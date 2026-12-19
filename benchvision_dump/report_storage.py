"""Keep large offline reports out of the JS compiler and DOM layout."""
import base64
import gzip
import json
from html import escape


def pack(data):
    return base64.b64encode(gzip.compress(data, compresslevel=2, mtime=0)).decode("ascii")


def record(name, obj):
    body = json.dumps(obj, ensure_ascii=False, indent=2)
    if len(body) < 512 * 1024:
        content = '<pre>'+escape(body)+'</pre>'
    else:
        content = ('<p>原始 JSON 较大，已压缩保存。下载后解压即可查看全部数据。</p>'
                   '<button class="download-json">下载完整 JSON.gz</button>'
                   '<script type="application/octet-stream">'+pack(body.encode())+'</script>')
    return '<details><summary>'+escape(name)+'</summary>'+content+'</details>'


def scripts(balance, payload, js):
    raw = payload[3]
    blocks = []
    if sum(len(a) for group in raw.values() for a in group.values()) > 100000:
        # Group by metric, so comparing engines only inflates the selected metric.
        index = {}
        for role, group in raw.items():
            index[role] = {}
            by_name = {}
            for key, values in group.items():
                by_name.setdefault(key.partition(" / ")[2].partition("{")[0], []).append(key)
            for keys in by_name.values():
                block = len(blocks)
                for i, key in enumerate(keys):
                    a = group[key]
                    index[role][key] = dict(block=block, pos=i, varies=any(p[1] != a[0][1] for p in a))
                data = json.dumps([group[k] for k in keys], separators=(",", ":"), allow_nan=False)
                blocks.append(f'<script type="application/octet-stream" id="series-{block}">'+pack(data.encode())+'</script>')
        payload = [*payload[:3], index, *payload[4:]]
    body = json.dumps(payload, allow_nan=False).replace("<", r"\u003c")
    if len(body) > 1024 * 1024:
        blocks.append('<script type="application/json" id="report-data">'+body+'</script>')
        body = "JSON.parse(document.getElementById('report-data').textContent)"
    return (''.join(blocks)+'<script>const balance='+json.dumps(balance, allow_nan=False).replace("<", r"\u003c")
            +';const payload='+body+';'+js+'</script>')


JS = r"""
function binaryBlock(el){
 const bytes=atob(el.textContent),data=new Uint8Array(bytes.length)
 for(let i=0;i<data.length;i++)data[i]=bytes.charCodeAt(i)
 return new Blob([data],{type:'application/gzip'})
}
for(const button of document.querySelectorAll('.download-json')){
 button.onclick=()=>{
  const a=document.createElement('a')
  a.download=button.parentElement.querySelector('summary').textContent+'.json.gz'
  a.href=URL.createObjectURL(binaryBlock(button.nextElementSibling))
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),30000)
 }
}
"""
