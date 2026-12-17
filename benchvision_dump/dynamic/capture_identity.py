#!/usr/bin/env python3
"""Read-only process/container identity and observability config capture. No service start."""
import argparse, ast, hashlib, io, json, os, re, subprocess, sys, tarfile
from pathlib import Path
def sha(b): return hashlib.sha256(b).hexdigest()
def run(argv):
    p=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20,check=False)
    if p.returncode: raise RuntimeError("Read-only command failed: "+argv[0]+" exit="+str(p.returncode))
    return p.stdout
def proc(pid):
    p=Path("/proc")/str(pid)
    raw=(p/"stat").read_text(); parts=raw[raw.rfind(")")+2:].split()
    if parts[0] == "Z": raise RuntimeError("Process is a zombie: "+str(pid))
    cmd=(p/"cmdline").read_bytes()
    return {"pid":int(pid),"start_ticks":parts[19],"state":parts[0],"ppid":int(parts[1]),
            "argv":[x.decode(errors="replace") for x in cmd.split(b"\0") if x],"argv_source_sha256":sha(cmd)}
def redact(value):
    if isinstance(value,dict): return {k:("[REDACTED]" if re.search(r"(password|secret|api.?key|auth.?token|access.?token)",k,re.I) else redact(v)) for k,v in value.items()}
    if isinstance(value,list): return [redact(v) for v in value]
    return value
def argv_redacted(args):
    out=[]; pending=False
    for s in args:
        if pending: out.append("[REDACTED]");pending=False;continue
        if re.match(r"^--(?:api-key|password|token|hf-token|auth-token)(?:=|$)",s):
            if "=" in s: out.append(s.split("=",1)[0]+"=[REDACTED]")
            else: out.append(s);pending=True
        else:
            try: out.append(json.dumps(redact(json.loads(s)),separators=(",",":")))
            except (ValueError,TypeError): out.append(s)
    return out
def flag(args,key):
    for i,a in enumerate(args):
        if a==key: return args[i+1] if i+1<len(args) and not args[i+1].startswith("--") else True
        if a.startswith(key+"="): return a.split("=",1)[1]
    return None
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--pid",type=int);ap.add_argument("--engine-pid",action="append",default=[])
    ap.add_argument("--container");ap.add_argument("--docker-host")
    ap.add_argument("--vllm-source",help="Actual package root containing config/observability.py")
    ap.add_argument("--mooncake-root",help="Actual active connector source root; scan read-only")
    a=ap.parse_args()
    if not a.pid and not a.container: ap.error("--pid or --container required")
    docker=["docker"]+(["-H",a.docker_host] if a.docker_host else [])
    container=None
    if a.container:
        container=json.loads(run(docker+["inspect",a.container]))[0]
        if not container["State"].get("Running") or not container["State"].get("Pid"): raise RuntimeError("Container is not running")
        top=run(docker+["top",a.container,"-eo","pid,ppid,args"]).decode()
        ids=[]
        for l in top.splitlines()[1:]:
            parts=l.strip().split(None,2)
            if len(parts)==3 and ("vllm" in parts[2].lower() or "EngineCore" in parts[2] or "Worker_" in parts[2]): ids.append(int(parts[0]))
        if not ids: raise RuntimeError("No serving process found in the declared container")
        processes=[proc(p) for p in ids]
    else: processes=[proc(a.pid)]
    engines={}
    for x in processes:
        text=" ".join(x["argv"])
        m=re.search(r"EngineCore_DP(\d+)",text)
        if m: engines[m[1]]={"pid":x["pid"],"start_ticks":x["start_ticks"]}
        elif "EngineCore" in text and len([p for p in processes if "EngineCore" in " ".join(p["argv"])])==1: engines["0"]={"pid":x["pid"],"start_ticks":x["start_ticks"]}
    for mapping in a.engine_pid:
        k,p=mapping.split("=",1);x=proc(int(p));engines[k]={"pid":x["pid"],"start_ticks":x["start_ticks"]}
        if not any(y["pid"]==x["pid"] for y in processes): processes.append(x)
    serving=next((x for x in processes if "serve" in x["argv"] or any("api_server" in s for s in x["argv"])),None)
    exporter=serving or next((x for x in processes if "APIServer" in " ".join(x["argv"])),processes[0])
    sources=[]
    def source_files(path):
        if container:
            data=run(docker+["cp",container["Id"]+":"+path,"-"])
            t=tarfile.open(fileobj=io.BytesIO(data))
            return [(m.name,t.extractfile(m).read()) for m in t.getmembers() if m.isfile() and m.name.endswith(".py")]
        p=Path(path)
        return [(str(f),f.read_bytes()) for f in ([p] if p.is_file() else sorted(p.rglob("*.py")))]
    runtime={"enable_mfu_metrics":None,"speculative_config":None}
    observed={"status":"serving_argv_unavailable","argv_tail":None,"environment":None,"logging_config_sha256":None}
    if serving:
        args=serving["argv"]
        if "serve" in args:
            observed["argv_tail"]=argv_redacted(args[args.index("serve"):]);observed["status"]="actual_proc_argv"
        try:
            selected={}
            for pair in (Path("/proc")/str(serving["pid"])/"environ").read_bytes().split(b"\0"):
                k,sep,v=pair.partition(b"=")
                if k in (b"VLLM_LOGGING_LEVEL",b"VLLM_LOGGING_CONFIG_PATH",b"PYTHONUNBUFFERED"):
                    selected[k.decode()]=v.decode(errors="replace")
            observed["environment"]=selected
            cfg=selected.get("VLLM_LOGGING_CONFIG_PATH")
            if cfg:
                if container:
                    archive=tarfile.open(fileobj=io.BytesIO(run(docker+["cp",container["Id"]+":"+cfg,"-"])))
                    data=next(archive.extractfile(m).read() for m in archive.getmembers() if m.isfile())
                else:data=Path(cfg).read_bytes()
                observed["logging_config_sha256"]=sha(data)
        except (OSError,RuntimeError,StopIteration,tarfile.TarError) as e:
            observed["environment_status"]="unverified: "+str(type(e).__name__)
    runtime["startup_observation"]=observed
    default_mfu=None
    if a.vllm_source:
        for name,b in source_files(a.vllm_source.rstrip("/")+"/config/observability.py"):
            sources.append({"path":name,"sha256":sha(b)})
            for node in ast.walk(ast.parse(b.decode())):
                if isinstance(node,ast.AnnAssign) and isinstance(node.target,ast.Name) and node.target.id=="enable_mfu_metrics" and isinstance(node.value,ast.Constant): default_mfu=node.value.value
    if serving:
        args=serving["argv"]; val=flag(args,"--enable-mfu-metrics")
        if val is not None: runtime["enable_mfu_metrics"]=str(val).lower() not in ("false","0","no")
        elif not any(x in args for x in ("--config","--config-file")) and isinstance(default_mfu,bool): runtime["enable_mfu_metrics"]=default_mfu
        raw=flag(args,"--speculative-config")
        if isinstance(raw,str):
            try: runtime["speculative_config"]=redact(json.loads(raw))
            except ValueError: runtime["speculative_config_status"]="unparsed_actual_argv"
        runtime["argv_source"]="actual /proc serving argv"
    else: runtime["argv_source"]="serving argv unavailable after process-title rewrite; runtime flags remain unverified"
    if a.mooncake_root:
        calls=[]; success_log=False
        for name,b in source_files(a.mooncake_root):
            sources.append({"path":name,"sha256":sha(b)});text=b.decode(errors="replace")
            success_log=success_log or "KV cache transfer for requests" in text
            try:
                for n in ast.walk(ast.parse(text)):
                    if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr in ("record_transfer","record_failed_transfer"): calls.append({"file":name,"line":n.lineno,"method":n.func.attr})
            except SyntaxError: raise RuntimeError("Cannot parse active connector source: "+name)
        runtime["mooncake_stats"]={"native_recording":"call_sites_present_unverified" if any(x["method"]=="record_transfer" for x in calls) else "missing_call_sites","call_sites":calls,"success_log_message_present":success_log,"scope":"Source call sites are not proof of the effective runtime path; live event growth still required"}
    result={"schema_version":"capture.identity.v1","host_boot_id":Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "exporter":{"pid":exporter["pid"],"start_ticks":exporter["start_ticks"]},"engines":engines,
            "worker_start_ticks":{str(x["pid"]):x["start_ticks"] for x in processes},
            "processes":[{**x,"argv":argv_redacted(x["argv"])} for x in processes],"runtime":runtime,"source_files":sources}
    if container: result.update(container_id=container["Id"],image_id=container["Image"],container_started_at=container["State"]["StartedAt"])
    print(json.dumps(result,separators=(",",":")))
if __name__=="__main__":
    try: main()
    except Exception as e: print(json.dumps({"error":str(e)}),file=sys.stderr);sys.exit(2)
