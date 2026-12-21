"""Keep large offline reports out of the JS compiler and DOM layout."""
import json
from html import escape


from .compact import client_blocks, pack, series_block


def record(name, obj):
    header = '<details><summary>'+escape(name)+'</summary>'
    content = client_blocks(obj) if name == "客户端原始结果" else None
    if content is None:
        body = json.dumps(obj, ensure_ascii=False, indent=2)
        if len(body) < 512 * 1024:
            return header + '<pre>'+escape(body)+'</pre></details>'
        content = '<script type="application/octet-stream">'+pack(body.encode())+'</script>'
    return (header + '<p>原始数据已无损压缩，下载后解压即可查看完整 JSON。</p>'
            '<button class="download-json">下载完整 JSON.gz</button>'+content+'</details>')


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
                data = series_block([group[k] for k in keys])
                blocks.append(f'<script type="application/octet-stream" id="series-{block}">'+data+'</script>')
        payload = [*payload[:3], index, *payload[4:]]
    body = json.dumps(payload, allow_nan=False).replace("<", r"\u003c")
    if len(body) > 1024 * 1024:
        blocks.append('<script type="application/json" id="report-data">'+body+'</script>')
        body = "JSON.parse(document.getElementById('report-data').textContent)"
    return (''.join(blocks)+'<script>const balance='+json.dumps(balance, allow_nan=False).replace("<", r"\u003c")
            +';const payload='+body+';'+js+'</script>')


JS = r"""
function expandSeries(data){
 if(Array.isArray(data))return data
 const {axes:clocks,values,refs}=data
 return refs.map(([ti,vi])=>clocks[ti].map((t,i)=>[t,values[vi][i]]))
}
function inflateBlock(el){
 return new Response(binaryBlock(el).stream().pipeThrough(new DecompressionStream('gzip')))
}
async function restoreClient(){
 const base=await inflateBlock(document.getElementById('client-base')).text()
 const compressor=new CompressionStream('gzip'),writer=compressor.writable.getWriter()
 const output=new Response(compressor.readable).blob()
 const enc=new TextEncoder()
 await writer.write(enc.encode(base.slice(0,-1)+(base==='{}'?'':',')+'"itls":['))
 let first=true
 for(const el of document.querySelectorAll('.itl-part')){
  const buf=await inflateBlock(el).arrayBuffer(),len=new DataView(buf).getUint32(0,true)
  const header=new DataView(buf),planes=new Uint8Array(buf,4*(len+1))
  const n=planes.length/8,decoded=new Uint8Array(planes.length)
  for(let k=0;k<8;k++)for(let i=0;i<n;i++)decoded[8*i+k]=planes[k*n+i]
  const view=new DataView(decoded.buffer)
  let pos=0,items=[]
  for(let r=0;r<len;r++){
   const size=header.getUint32(4*(r+1),true)
   const row=[]
   for(let i=0;i<size;i++){
    const x=view.getFloat64(pos++*8,true)
    row.push(Object.is(x,-0)?'-0.0':String(x))
   }
   items.push('['+row.join(',')+']')
  }
  if(pos!==n)throw Error('Invalid ITL block')
  await writer.write(enc.encode((first?'':',')+items.join(',')))
  first=false
 }
 await writer.write(enc.encode(']}'))
 await writer.close()
 return await output
}
function binaryBlock(el){
 const bytes=atob(el.textContent),data=new Uint8Array(bytes.length)
 for(let i=0;i<data.length;i++)data[i]=bytes.charCodeAt(i)
 return new Blob([data],{type:'application/gzip'})
}
for(const button of document.querySelectorAll('.download-json')){
 button.onclick=async()=>{
  const a=document.createElement('a')
  a.download=button.parentElement.querySelector('summary').textContent+'.json.gz'
  const label=button.textContent
  button.disabled=true
  try{
   const el=button.nextElementSibling
   if(el.id==='client-base')button.textContent='正在还原完整 JSON…'
   a.href=URL.createObjectURL(el.id==='client-base'?await restoreClient():binaryBlock(el))
  }catch(e){alert('还原失败，请检查文件完整性并使用新版浏览器。');return}
  finally{button.textContent=label;button.disabled=false}
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),30000)
 }
}
"""
