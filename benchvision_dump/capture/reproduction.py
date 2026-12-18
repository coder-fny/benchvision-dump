"""Bounded, local launch snapshots. Never execute or source collected files."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys

from . import envpolicy

SECRET = re.compile(r'(?i)(?:api[-_]?key|password|passwd|secret|credential|authorization|bearer\s|private key|access[-_]?token|(?:HF|OPENAI|GITHUB|AUTH)_TOKEN|signature=|://[^/\s]+@|\btoken\s*[=:])')


def read_small(path, limit=65536):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("not regular")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not regular")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("oversize")
        return data


def snapshot(argv, cwd=None, env=None, scripts=False):
    cwd = Path(cwd or os.getcwd())
    # The observer controls extra names. A target cannot opt into dumping
    # its entire environment or override the observer's exclusions.
    env = dict(os.environ if env is None else env)
    env.pop("BMV_ENV_ALL", None)
    for rule in ("BMV_ENV_EXTRA", "BMV_ENV_SKIP"):
        env[rule] = ",".join(filter(None, (os.getenv(rule), env.get(rule))))
    clean = lambda s: envpolicy.MASK if SECRET.search(s) else s
    masked = envpolicy.launch_argv(argv)
    for i, arg in enumerate(argv):
        if arg in ('-c', '-lc', '-xc', '--command') and i+1 < len(masked):
            # Inline programs may contain arbitrary secrets.
            masked[i+1] = envpolicy.MASK
        if arg.startswith('-') and '=' not in arg and SECRET.search(arg) and i+1 < len(masked):
            masked[i+1] = envpolicy.MASK
    result = dict(cwd=str(cwd), launch_argv=[clean(a) for a in masked],
                  env_snapshot={k:clean(v) for k,v in envpolicy.collect(env).items()
                                if not k.startswith("BMV_ENV_")}, scripts=[])
    if 'serve' in argv and 'bench' not in argv:
        try:
            model = argv[argv.index('serve')+1]
            config = read_small(cwd/model/'config.json')
            if not SECRET.search(config.decode()):
                parsed = json.loads(config)
                if isinstance(parsed, dict):
                    result['model_config'] = parsed
        except (IndexError, ValueError, OSError):
            pass
    if not scripts:
        return result
    queue = [(cwd/a,'argv') for a in argv if a.endswith(('.py','.sh','.bash'))][:8]
    seen = set()
    while queue and len(seen)<8:
        path, source = queue.pop(0)
        path = path.absolute()
        if path in seen:
            continue
        seen.add(path)
        item = dict(path=str(path),source=source)
        result['scripts'].append(item)
        try:
            data = read_small(path)
            item['sha256'] = hashlib.sha256(data).hexdigest()
            text = data.decode()
            if SECRET.search(text):
                item['omitted'] = 'potential credentials'
                continue
            item['text'] = text
            if source=='argv' and path.suffix in ('.sh','.bash'):
                for line in text.splitlines():
                    parts = shlex.split(line, comments=True)
                    if parts[:1]==['exec']:
                        parts = parts[1:]
                    if parts and re.fullmatch(r'python[0-9.]*|bash|sh',Path(parts[0]).name):
                        for token in parts[1:]:
                            if not token.startswith('-'):
                                ref = cwd/token
                                if ref.suffix in ('.py','.sh','.bash') and ref.resolve().parent==path.resolve().parent:
                                    queue.append((ref,'literal reference'))
                                break
        except (ValueError,OSError):
            item['incomplete'] = True
    return result


def _mac_data(pid):
    """Read NUL-separated argv and the initial environment of a same-uid process."""
    import ctypes as c
    lib = c.CDLL(None, use_errno=True)
    # PROC_PIDTBSDINFO begins with flags, status, xstatus, pid, ppid, uid.
    info = (c.c_uint32 * 64)()
    if lib.proc_pidinfo(pid, 3, 0, info, c.sizeof(info)) < 24 or info[5] != os.getuid():
        raise PermissionError()
    size = c.c_size_t(1024 * 1024)
    buf = c.create_string_buffer(size.value)
    # CTL_KERN, KERN_PROCARGS2
    if lib.sysctl((c.c_int * 3)(1, 49, pid), 3, buf, c.byref(size), None, 0):
        raise OSError(c.get_errno(), "process args unavailable")
    count = c.c_int.from_buffer(buf).value
    fields = buf.raw[4:size.value].partition(b'\0')[2].lstrip(b'\0').split(b'\0')
    if not 0 < count < len(fields):
        raise ValueError("invalid argument count")
    argv = [x.decode() for x in fields[:count]]
    env = {}
    for raw in fields[count:]:
        if not raw:
            break
        key, sep, value = raw.partition(b'=')
        if sep:
            env[key.decode(errors='replace')] = value.decode(errors='replace')
    if pid == os.getpid():
        cwd = os.getcwd()
    else:
        listing = subprocess.check_output(
            ['/usr/sbin/lsof','-a','-p',str(pid),'-d','cwd','-Fn'],
            timeout=1, text=True, stderr=subprocess.DEVNULL)
        cwd = next(x[1:] for x in listing.splitlines() if x.startswith('n'))
    return argv, cwd, env


def process(pid, scripts=False):
    if not pid or pid < 1 or pid > 2**31-1:
        return dict(env_snapshot={}, unavailable='no local PID')
    root = Path('/proc',str(pid))
    try:
        if sys.platform == 'darwin':
            argv, cwd, env = _mac_data(pid)
            source = 'KERN_PROCARGS2'
        else:
            if root.stat().st_uid != os.getuid():
                raise PermissionError()
            argv = read_small(root/'cmdline', 262144).decode().rstrip('\0').split('\0')
            env = dict(x.split('=',1) for x in read_small(root/'environ',262144).decode(errors='replace').split('\0') if '=' in x)
            cwd = os.readlink(root/'cwd')
            source = 'procfs'
        if not argv or not argv[0]:
            raise ValueError("empty argv")
        return dict(snapshot(argv,cwd,env,scripts),pid=pid,provenance=source)
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError, AttributeError):
        return dict(env_snapshot={},unavailable='process inaccessible')


def _children(pid):
    if sys.platform == 'darwin':
        import ctypes as c
        buf = (c.c_int * 8)()
        count = c.CDLL(None).proc_listchildpids(pid, buf, c.sizeof(buf))
        return [x for x in buf[:max(0,count)] if x > 0]
    children = Path('/proc',str(pid),'task',str(pid),'children')
    return [int(x) for x in read_small(children).split()[:8]]


def observe_child(proc, scripts=False):
    """Bounded startup observations, never instrument requests or parse shell text."""
    import time
    seen = {}
    for delay in (0.05, 0.25, 0.7):
        if proc.poll() is not None:
            break
        time.sleep(delay)
        if proc.poll() is not None:
            break
        pending = [(proc.pid,os.getpid())]
        visited = set()
        while pending and len(visited)<8:
            pid, parent = pending.pop(0)
            if pid in visited:
                continue
            visited.add(pid)
            if proc.poll() is not None:
                break
            node = process(pid, scripts)
            argv = node.get('launch_argv')
            if argv:
                key = (pid, tuple(argv), node['cwd'])
                if key not in seen:
                    seen[key] = dict(node, parent_pid=parent, samples=0)
                seen[key]['samples'] += 1
            try:
                pending.extend((child,pid) for child in _children(pid))
            except (OSError, ValueError, AttributeError):
                pass
        if (len(seen) == 1 and next(iter(seen.values()))['samples'] >= 2
                and Path(next(iter(seen.values()))['launch_argv'][0]).name not in ('bash','sh','zsh','dash')):
            break
    return list(seen.values())


def add_launchers(data, paths):
    """Mark explicit provenance, including scripts already replaced by exec."""
    if len(paths) > 8:
        raise ValueError("at most eight additional scripts")
    for path in paths:
        if Path(path).suffix not in ('.py', '.sh', '.bash'):
            raise ValueError("expected a shell or Python script")
        entries = snapshot([path], env={}, scripts=True)['scripts']
        if entries:
            entries[0]['source'] = 'user supplied'
        data['scripts'].extend(entries[:8-len(data['scripts'])])


def add_parent(data, pid):
    # Never traverse arbitrary ancestors or read interactive shell history.
    if not sys.platform.startswith('linux'):
        return
    try:
        status = read_small(Path('/proc', str(pid), 'status')).decode()
        parent = int(re.search(r'^PPid:\s+(\d+)', status, re.M)[1])
        if parent <= 1:
            return
        info = process(parent)
        argv = info.get('launch_argv', [])
        if not argv or Path(argv[0]).name not in ('bash', 'sh', 'zsh', 'dash'):
            return
        for arg in argv[1:]:
            if arg in ('-c','--command'):
                return
            if not arg.startswith('-'):
                if arg.endswith(('.sh','.bash')):
                    files = snapshot([arg], info['cwd'], {}, True)['scripts']
                    files[0]['source'] = 'parent shell'
                    data['scripts'].extend(files[:8-len(data['scripts'])])
                break
    except (OSError, ValueError, IndexError, TypeError):
        pass


def current():
    try:
        scripts = os.getenv("BMV_CAPTURE_SCRIPTS") == "1"
        data = process(os.getpid(), scripts)
        if not data.get("launch_argv"):
            data = dict(snapshot(getattr(sys, "orig_argv", sys.argv), scripts=scripts),
                        provenance="python argv")
        if scripts:
            add_parent(data, os.getpid())
        return data
    except Exception:
        return {}


def attach(record, client, meta):
    """Only join local session files with exact server run IDs, after timing."""
    from .. import config
    record['reproduction'] = client
    try:
        ids = {x.get('run_id') for x in [meta]+list(meta.get('instances') or []) if x.get('run_id')}
        if not ids:
            return
        servers = {}
        for path in config.servers_dir().glob('*.json'):
            try:
                session = json.loads(read_small(path, 2**20))
                key = session.get('server_run_id')
                if key in ids and session.get('reproduction'):
                    servers[key] = session['reproduction']
                    if len(servers)==len(ids):
                        break
            except (OSError, ValueError, AttributeError):
                continue
        if servers:
            record['server_reproduction'] = servers
    except Exception:
        pass
