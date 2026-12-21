"""Read only the reproduction panel, never execute report scripts or commands."""
import difflib
import html
import json
import re
import shlex
from collections import Counter


def panel(path):
    with path.open('rb') as f:
        buf=bytearray()
        start=-1
        while len(buf)<16*1024*1024:
            chunk=f.read(128*1024)
            if not chunk:break
            buf.extend(chunk)
            if start<0:
                m=re.search(rb'<section\b[^>]*\bid="replay"[^>]*>',buf)
                if m:start=m.end()
                elif b'<footer>' in buf:break
            if start>=0:
                end=buf.find(b'</section>',start)
                if end>=0:return buf[start:end].decode('utf8','replace')
    raise ValueError('未找到完整复现配置，或配置超出 16 MiB 读取范围')


def clean(t):
    return html.unescape(re.sub('<[^>]+>','',t))


def extract(source):
    fields={}
    used=Counter()
    def put(group,key,val):
        used[group,key]+=1
        i=used[group,key]
        fields[group,key if i==1 else f'{key} [{i}]']=val

    def flatten(group,key,v):
        if isinstance(v,dict) and v:
            for sub,x in v.items():flatten(group,(key+'.' if key else '')+sub,x)
        elif isinstance(v,list) and v:
            for j,x in enumerate(v):flatten(group,f'{key}[{j}]',x)
        else:put(group,key or '值',json.dumps(v,ensure_ascii=False))

    def value(group,key,v):
        if v.lstrip().startswith(('{','[')):
            try:
                flatten(group,key,json.loads(v))
                return
            except ValueError:pass
        put(group,key,v)

    for title,dl in re.findall(r'<h3>([^<]*)</h3>\s*<dl>(.*?)</dl>',source,re.S):
        for k,v in re.findall(r'<dt>(.*?)</dt><dd>(.*?)</dd>',dl,re.S):
            value(clean(title),clean(k),clean(v))
    for title,body in re.findall(r'<summary>([^<]+)</summary>\s*<pre>(.*?)</pre>',source,re.S):
        title=clean(title)
        if title in ('软硬件与依赖','客户端配置','运行环境与精确参数'):
            value(title,'',clean(body))
        else:put('脚本快照',title,clean(body))
    for title,note,table in re.findall(r'<h3>([^<]*)</h3><small>(.*?)</small>\s*(?:<div class="scroll">)?(<table.*?</table>|<p>.*?</p>)',source,re.S):
        role=clean(title).split(' · ')[-1]
        group=role+' · 环境基线'
        put(group,'来源',clean(title))
        put(group,'说明',clean(note))
        cols=re.findall('<th>(.*?)</th>',table)
        for row in re.findall('<tr>(.*?)</tr>',table,re.S):
            cells=re.findall('<td>(.*?)</td>',row,re.S)
            if cells:
                for col,v in zip(cols[1:],cells[1:]):put(group,clean(cells[0])+' · '+clean(col),clean(v))
        if not cols:put(group,'状态',clean(table))
    counts=Counter()
    for block in source.split('<div class="recorded-command">')[1:]:
        m=re.match(r'.*?<h3>([^<]*)</h3>.*?<small>(.*?)</small><pre>(.*?)</pre>',block,re.S)
        if not m:continue
        title=clean(m[1])
        role=title.split(' · PID ')[0]
        role={'prefill':'P','decode':'D'}.get(role.lower(),role)
        counts[role]+=1
        if counts[role]>1:role+=' #'+str(counts[role])
        cmd=clean(m[3])
        put('命令来源',role,title+' · '+clean(m[2]))
        put('完整命令',role,cmd)
        group=role+' · 启动参数' if role=='服务端' or re.fullmatch(r'[PD]\d*',role) else role+' · 参数'
        try:args=shlex.split(cmd.replace('\\\n',' '),comments=True)
        except ValueError:continue
        i=0
        while i<len(args):
            if args[i]=='cd' and args[i:i+2]==['cd','--'] and i+2<len(args):
                put(group,'工作目录',args[i+2])
                i+=3
                if args[i:i+3]==['||','exit','1']:i+=3
            elif args[i] in ('export','unset') and i+1<len(args):
                k,_,v=args[i+1].partition('=')
                value(role+' · 环境变量',k,v if args[i]=='export' else '(unset)')
                i+=2
            else:break
        key='入口'
        vals=[]
        for token in args[i:]+['--end']:
            if re.match(r'^--?[a-zA-Z]',token):
                if vals or key!='入口':value(group,key,shlex.join(vals) if len(vals)>1 else vals[0] if vals else '（开关）')
                key,sep,arg=token.partition('=')
                vals=[arg] if sep else []
            else:vals.append(token)
    if not fields:raise ValueError('无法识别此版本的复现配置')
    return fields


def compare(paths):
    docs=[]
    errors=[]
    for path in paths:
        try:
            docs.append(extract(panel(path)))
            errors.append('')
        except (ValueError,OSError,RecursionError) as e:
            docs.append({})
            errors.append(str(e))
    rows=[]
    for group,key in dict.fromkeys(k for d in docs for k in d):
        values=[d.get((group,key)) for d in docs]
        diff=len(set(values))>1
        row=dict(group=group,key=key,values=values,diff=diff)
        if diff and group in ('脚本快照','完整命令'):
            row['patches']=['']
            for v in values[1:]:
                base=values[0] or ''
                if v==values[0] or max(len(base),len(v or ''))>250000:
                    row['patches'].append('')
                else:
                    row['patches'].append('\n'.join(difflib.unified_diff(base.splitlines(),(v or '').splitlines(),n=2,lineterm='')))
        rows.append(row)
    return dict(rows=rows,errors=errors)
