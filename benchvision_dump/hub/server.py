"""Local, single-user BenchVision HTML catalog. Python 3.9+."""
import errno
from http.client import HTTPConnection, HTTPException
import csv, hashlib, html, json, os, re, secrets, shutil, sqlite3, tempfile, threading
from pathlib import Path
from .prefix_cache import counters
from .itl import read_itl
from .performance import read_stats, merge_stats
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, unquote, quote
import subprocess, sys
from .. import config
from ..run_id_button import BUTTON as RUN_ID_BUTTON

HOME=Path(__file__).resolve().parent
LOCK=threading.RLock()


def initialize(data_dir, port):
    """Open the catalog only after the CLI has bound its local port."""
    global DATA, IMPORTS, HOST, TOKEN, db, active, status
    root=config.home_dir().resolve()
    DATA=Path(data_dir).expanduser().resolve() if data_dir else root/'hub'
    DATA.mkdir(mode=0o700,parents=True,exist_ok=True)
    IMPORTS=DATA/'imports'
    IMPORTS.mkdir(mode=0o700,exist_ok=True)
    HOST=f'127.0.0.1:{port}'
    TOKEN=secrets.token_hex(24)
    roots=[root/'reports']
    roots[0].mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(DATA/'hub.sqlite',check_same_thread=False)
    db.execute('create table if not exists reports(id text primary key, path text unique, stamp text, meta text, notes text default "{}")')
    active=set()
    status=[]
    with db:
        db.execute("create table if not exists settings (key text primary key, value text)")
        db.execute('create table if not exists categories(id text primary key, name text unique not null)')
        defaults=[dict(path=str(p),enabled=True,recursive=False) for p in roots if p!=IMPORTS]
        db.execute("insert or ignore into settings values('roots',?)",(json.dumps(defaults),))

def settings():
    return json.loads(db.execute("select value from settings where key='roots'").fetchone()[0])

def configure(items):
    if not isinstance(items,list) or len(items)>50:raise ValueError("最多可设置 50 个同步目录")
    seen={str(IMPORTS)}
    old={x['path']:x for x in settings()}
    clean=[]
    for i,x in enumerate(items,1):
        raw=x['path'].strip()
        if not raw or raw[0] not in '/~':raise ValueError(f"第 {i} 行请填写绝对路径或 ~/ 开头的路径")
        try:
            path=Path(raw).expanduser().resolve()
        except (RuntimeError,OSError):
            raise ValueError(f"第 {i} 行路径无效")
        key=str(path)
        if key in seen:raise ValueError(f"第 {i} 行目录已存在")
        if path==Path('/'):raise ValueError("请选择具体的报告目录")
        if key not in old or (x['enabled'] and not old[key]['enabled']):
            if not path.is_dir() or not os.access(path,os.R_OK|os.X_OK):
                raise ValueError(f"第 {i} 行目录不存在或不可读")
        seen.add(key)
        clean.append(dict(path=key,enabled=bool(x['enabled']),recursive=bool(x['recursive'])))
    db.execute("update settings set value=? where key='roots'",(json.dumps(clean),))

def pick_folder():
    if sys.platform!='darwin':raise ValueError("请直接填写目录路径")
    result=subprocess.run(['osascript','-e','POSIX path of (choose folder with prompt "选择 BenchVision 报告目录")'],
                          capture_output=True,text=True,timeout=120)
    if result.returncode and '-128' not in result.stderr:raise ValueError("无法打开目录选择器，请直接填写路径")
    return result.stdout.strip()


def inspect(p,info):
    with p.open('rb') as f:
        text=f.read(256*1024).decode('utf-8','ignore')
    def get(pattern):
        m=re.search(pattern,text,re.S)
        return html.unescape(m[1]).strip() if m else ''
    head=get(r'<h1[^>]*>([^<]+)')
    kind=head.partition(' · ')[0]
    group={'单 P':'单P','单 D':'单D','PD 分离':'PD分离','普通部署':'普通部署'}.get(kind,'客户端及其他')
    if '合成示例' in text:group='示例与验证'
    meta=dict(name=info.get('报告') or re.sub('^[0-9a-f]{64}--','',p.name),
              group=group,model=(info.get('模型与部署') or head).partition(' · ')[2] or head or '-',
              run=info.get('运行标识') or get(r'class="over">([^<]+)').split('/')[-1].strip(),
              date=get(r'class="over">(\d{4}\.\d{2}\.\d{2})').replace('.','-'),
              size=p.stat().st_size,source=str(p.parent))
    for key,title,label in [('cc','并发','并发上限'),('rr','RR','目标 Request Rate'),('q','QPS','吞吐 · QPS'),
                            ('n','成功数','成功请求'),('it','输入 TPS','输入 TPS'),('ot','输出 TPS','输出 TPS')]:
        meta[key]=(info.get(title) or get(label+r'(?:</small><strong>|<b>)([^<]+)') or '-').replace(' req/s','').replace('不限速 (inf)','∞')
    for key,metric,stat in [('tt','TTFT','平均'),('tp','TPOT','P50'),('tp90','TPOT','P90')]:
        meta[key]=get('<strong>'+metric+r'[^<]*</strong>(?:(?!</article>).)*?'+stat+r'</small><b>([^<]+)') or '-'
    for k,t in [('il','输入'),('ol','输出')]:
        if meta.get(k,'-')=='-':
            meta[k]=get(t+r' tokens</td><td>([\d,.]+)') or '-'
    meta['topology']=get(r'<small>部署形态</small><strong>([^<]+)') or get(r'<h1[^>]*>[^<]*<span class="label">([^<]+)')
    strategies=[]
    for role, label in [('P','P · Prefill'),('D','D · Decode'),('','并行策略')]:
        value=get(r'<small>'+label+r'</small><strong>([^<]+)')
        if value:
            compact=value.replace('EP 已开启','EP').replace('未采集并行参数','未采集')
            strategies.append((role+' · ' if role else '')+compact)
    meta['strategy']=' | '.join(strategies) or '未采集'
    meta['planned']=get(r'<dt>请求总数</dt><dd>([\d,]+)') or get(r'&quot;num_prompts&quot;:\s*([0-9]+)')
    meta['failed']=get(r'<td>failed</td><td>([\d,]+)')
    meta['profile']=bool(re.search(r'--profile(?=\s|<|&quot;|$)|&quot;profile&quot;:\s*true',text))
    meta.update(counters(text))
    meta.update(read_itl(p))
    merge_stats(meta,read_stats(p,text))
    meta['ep']='id="epPlot"' in text
    run=get(r'<meta name="benchvision-run-id" content="([^"]+)">') or get(r'class="over">[^<]*?SINGLE RUN[^<]*?/([^<]+)') or get(r'<div class="logo">BenchVision</div>([\w.-]+)</div>') or meta['run']
    run=run.strip().upper()
    # Only generated identifiers are safe to group across different exports.
    strong=re.fullmatch(r'\d{8}-\d{6}_[A-F0-9]{8,32}|(?:CAPTURE|PD)-[A-F0-9]{12,32}',run)
    if strong:meta['run']=run
    meta['code']=run if strong else 'SHA256-'+digest(p).upper()
    meta['local_path']=str(p)
    meta['mtime']=p.stat().st_mtime
    return meta

def scan():
    global active,status
    found=set()
    states=[]
    with LOCK,db:
        saved={p:(i,stamp) for i,p,stamp in db.execute('select id,path,stamp from reports')}
        for item in settings()+[dict(path=str(IMPORTS),enabled=True,recursive=False,fixed=True)]:
            root=Path(item['path'])
            state=dict(item,count=0,error='')
            states.append(state)
            if not item['enabled']:continue
            if not root.is_dir() or not os.access(root,os.R_OK|os.X_OK):
                state['error']='目录不存在或不可读'
                continue
            def unreadable(exc):
                state['error']='部分文件或目录无法读取'
            for base,dirs,names in os.walk(root,onerror=unreadable):
                if not item['recursive']:dirs.clear()
                else:dirs[:]=[n for n in dirs if not n.startswith('.')]
                base=Path(base)
                catalog={}
                index=base.parent/'报告清单.csv'
                if base.name=='reports' and index.is_file():
                    try:
                        with index.open(encoding='utf-8-sig') as f:
                            catalog={Path(x['文件']).name:x for x in csv.DictReader(f)}
                    except (OSError,UnicodeError,csv.Error,KeyError,TypeError):
                        state['error']='清单异常，已改用 HTML 摘要'
                for name in names:
                    if not name.lower().endswith('.html') or name.startswith('.'):continue
                    p=base/name
                    try:
                        if p.is_symlink() or not p.is_file():continue
                        st=p.stat()
                        stamp=f'code7-{st.st_size}-{st.st_mtime_ns}'
                        uid=hashlib.sha256(str(p).encode()).hexdigest()[:20]
                        if uid not in found and saved.get(str(p))!=(uid,stamp):
                            if name not in catalog:
                                with p.open('rb') as f:
                                    if b'benchvision' not in f.read(65536).lower():continue
                            meta=inspect(p,catalog.get(name,{}))
                            db.execute('insert into reports(id,path,stamp,meta) values(?,?,?,?) on conflict(id) do update set stamp=excluded.stamp,meta=excluded.meta',
                                       (uid,str(p),stamp,json.dumps(meta,ensure_ascii=False)))
                        found.add(uid)
                        state['count']+=1
                    except OSError as exc:unreadable(exc)
        active=found
        status=states

def categorize(change):
    op=change['action']
    cid=change.get('category','')
    if not isinstance(cid,str) or (cid and not db.execute('select 1 from categories where id=?',(cid,)).fetchone()):
        raise ValueError('分类已变更，请刷新后重试')
    if op in ('create','rename'):
        name=change['name'].strip()
        if not name or len(name)>40 or name in ('全部','未分类'):
            raise ValueError('请使用 1 至 40 个字符，不能使用「全部」或「未分类」')
        if db.execute('select 1 from categories where name=? and id<>?',(name,cid)).fetchone():
            raise ValueError('分类名称已存在')
        if op=='create' and not cid:
            cid=secrets.token_hex(10)
            db.execute('insert into categories values(?,?)',(cid,name))
        elif op=='rename' and cid:
            db.execute('update categories set name=? where id=?',(name,cid))
        else:
            raise ValueError('请选择有效分类')
    elif op=='remove' and cid:
        for uid,raw in db.execute('select id,notes from reports').fetchall():
            note=json.loads(raw)
            if note.pop('category',None)==cid:
                db.execute('update reports set notes=? where id=?',(json.dumps(note),uid))
        db.execute('delete from categories where id=?',(cid,))
        cid=''
    elif op!='assign':
        raise ValueError('无效操作')
    ids=change.get('ids',[])
    if not isinstance(ids,list) or (op=='assign' and not ids) or (ids and op not in ('assign','create')):
        raise ValueError('请选择报告')
    for uid in ids:
        if uid not in active:raise ValueError('报告已移走，请刷新')
        note=json.loads(db.execute('select notes from reports where id=?',(uid,)).fetchone()[0])
        note.update(archived=True,category=cid)
        db.execute('update reports set notes=? where id=?',(json.dumps(note),uid))
    return cid


def listing():
    with LOCK:
        return dict(categories=[dict(id=i,name=n) for i,n in db.execute("select id,name from categories order by rowid")],rows=[dict(json.loads(m),id=i,**json.loads(n)) for i,m,n in db.execute('select id,meta,notes from reports') if i in active],
                    roots=[x['path'] for x in status if x['enabled']],directories=status,picker=sys.platform=='darwin',token=TOKEN)

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def upload(stream,length,name):
    name=Path(name).name
    if not name.lower().endswith('.html') or len(name.encode())>180:raise ValueError('请选择文件名不超过 180 字节的 HTML')
    with tempfile.NamedTemporaryFile(dir=DATA,delete=False) as tmp:
        p=Path(tmp.name)
        try:
            remaining=length
            while remaining:
                chunk=stream.read(min(remaining,1024*1024))
                if not chunk:raise ValueError('文件不完整')
                tmp.write(chunk)
                remaining-=len(chunk)
            tmp.flush()
            with p.open('rb') as f:
                if b'benchvision' not in f.read(65536).lower():raise ValueError('未识别到 BenchVision 报告')
            key=digest(p)
            with LOCK:
                for uid,path in db.execute('select id,path from reports'):
                    if uid in active and Path(path).stat().st_size==length and digest(Path(path))==key:
                        return dict(duplicate=True,id=uid)
                dest=IMPORTS/(key+'--'+name[:-5]+'.html')
                p.replace(dest)
                scan()
                return dict(id=hashlib.sha256(str(dest).encode()).hexdigest()[:20])
        finally:p.unlink(missing_ok=True)

def preview_header(head):
    """Add the control to older single-run reports without rewriting files."""
    if b'id="copy-run-id"' in head:
        return head
    match = re.search(rb'<div class="over">[^<]*SINGLE RUN[^<]*/[^<]+(?=</div>)', head)
    if not match:
        return head
    return head[:match.end()] + RUN_ID_BUTTON.encode() + head[match.end():]


class Handler(BaseHTTPRequestHandler):
    def send(self,b,kind='application/json; charset=utf-8',status=200):
        if isinstance(b,dict):b=json.dumps(b,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(b)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        if self.headers.get('Host')!=HOST:return self.send_error(403)
        route=urlsplit(self.path).path
        if route in ('/','/icons.js','/app.js','/style.css'):
            return self.send((HOME/(route[1:] or 'index.html')).read_bytes(),
                             ('text/html' if route=='/' else 'text/css' if route.endswith('.css') else 'text/javascript')+'; charset=utf-8')
        if route=='/api':
            scan()
            return self.send(listing())
        m=re.fullmatch('/(open|download)/([a-f0-9]{20})',route)
        if m and m[2] in active:
            with LOCK:path,meta=db.execute('select path,meta from reports where id=?',(m[2],)).fetchone()
            p=Path(path)
            if p.is_symlink() or not p.is_file():return self.send_error(404)
            with p.open('rb') as f:
                self.send_response(200)
                self.send_header('Content-Type','text/html; charset=utf-8')
                head = preview_header(f.read(256*1024)) if m[1]=='open' else b''
                self.send_header('Content-Length',str(os.fstat(f.fileno()).st_size-f.tell()+len(head)))
                self.send_header('Content-Security-Policy',"sandbox allow-scripts allow-downloads; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; base-uri 'none'; frame-ancestors 'none'")
                if m[1]=='download':self.send_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(json.loads(meta)['name']))
                self.end_headers()
                self.wfile.write(head)
                shutil.copyfileobj(f,self.wfile,1024*1024)
            return
        self.send_error(404)
    def do_POST(self):
        if self.headers.get('Host')!=HOST or self.headers.get('X-Hub')!=TOKEN or self.headers.get('Origin')!='http://'+HOST:
            return self.send_error(403)
        try:
            length=int(self.headers.get('Content-Length','0'))
            if self.path=='/categories' and 0<length<1000000:
                change=json.loads(self.rfile.read(length))
                with LOCK,db:
                    cid=categorize(change)
                    result=dict(listing(),category=cid)
                return self.send(result)
            if self.path=='/replay-diff' and 0<length<512:
                from .replay_diff import compare
                ids=json.loads(self.rfile.read(length))
                with LOCK:
                    if not isinstance(ids,list) or not 2<=len(ids)<=4 or not all(i in active for i in ids):
                        raise ValueError('请选择 2 至 4 份有效报告')
                    paths=[Path(db.execute('select path from reports where id=?',(i,)).fetchone()[0]) for i in ids]
                    if any(p.is_symlink() or not p.is_file() for p in paths):raise ValueError('报告已移走')
                return self.send(compare(paths))
            if self.path=='/pick' and not length:
                return self.send(dict(path=pick_folder()))
            if self.path=='/directories' and 0<length<100000:
                changes=json.loads(self.rfile.read(length))
                with LOCK,db:
                    if changes['previous']!=settings():raise ValueError('目录配置已变更，请刷新页面后重试')
                    configure(changes['items'])
                    scan()
                    result=listing()
                return self.send(result)
            if self.path=='/upload' and 0<length<=512*1024**2:
                return self.send(upload(self.rfile,length,unquote(self.headers['X-Name'])))
            if self.path!='/save' or not 0<length<100000:raise ValueError('请求或文件大小不符合要求')
            change=json.loads(self.rfile.read(length))
            uid=change['id']
            with LOCK,db:
                if uid not in active:raise ValueError('报告已移走')
                notes=json.loads(db.execute('select notes from reports where id=?',(uid,)).fetchone()[0])
                if 'archived' in change:notes.pop('category',None)
                for k in ['star','archived','tags','note','title']:
                    if k in change:notes[k]=bool(change[k]) if k in ('star','archived') else str(change[k]).strip()[:4000]
                db.execute('update reports set notes=? where id=?',(json.dumps(notes),uid))
            self.send(dict(ok=True))
        except (OSError,TypeError,ValueError,KeyError,subprocess.TimeoutExpired) as e:self.send(dict(error=str(e)),status=400)


def _hub_running(port):
    """Check only the static homepage, without redirects, proxies or an API scan."""
    conn = HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        conn.request('GET', '/')
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != 'text/html':
                return False
            # Recognize existing v0.6.13 servers as well as newer versions.
            body = response.read(16384)
            return ('<title>BenchVision · 报告库</title>'.encode() in body
                    and b'<script src="/app.js">' in body)
    except (OSError, HTTPException):
        return False
    finally:
        conn.close()


def serve(port=8719, data_dir=None):
    if not 0 <= port <= 65535:
        raise ValueError("端口必须在 0 至 65535 之间")
    try:
        server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        if _hub_running(port):
            print('BenchVision Hub 已在运行')
            print(f'http://127.0.0.1:{port}/')
            if data_dir is not None:
                print('沿用运行中的报告库，本次 --data-dir 未生效。')
            return 0
        print(f'端口 {port} 已被占用，未能确认是 BenchVision Hub。'
              '可用 bvd hub --port 0 自动选择空闲端口。', file=sys.stderr)
        return 1
    with server:
        initialize(data_dir, server.server_port)
        try:
            scan()
            print('http://'+HOST,flush=True)
            print('Hub 数据目录',DATA,flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            db.close()
    return 0
