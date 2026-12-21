"""Recover saved data from the 0.6.5 summary HTML without executing scripts."""
import base64
import gzip
import json
import re
import shlex
from html import unescape
from pathlib import Path


def read_summary(filename):
    source = Path(filename).read_text(encoding="utf-8")
    blocks = {name: json.loads(unescape(body)) for name, body in re.findall(
        r"<summary>(采集覆盖与开销|运行参数|客户端原始结果|采样异常与事件)</summary><pre>(.*?)</pre>",source,re.S)}
    for name, body in re.findall(
            r'<summary>(采集覆盖与开销|运行参数|客户端原始结果|采样异常与事件)</summary><p>[^<]*</p>'
            r'<button class="download-json">[^<]*</button><script type="application/octet-stream">([A-Za-z0-9+/=]+)</script>',source):
        blocks[name] = json.loads(gzip.decompress(base64.b64decode(body)))
    from .compact import BASE, read_client
    if BASE in source:
        import mmap
        with Path(filename).open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            blocks["客户端原始结果"] = read_client(buf, buf.find(BASE.encode()), 1024**3)
    if "客户端原始结果" not in blocks or "采集覆盖与开销" not in blocks:
        raise ValueError("仅支持含客户端原始结果与采集覆盖信息的旧版 BenchVision 汇总 HTML")
    info = blocks["采集覆盖与开销"]
    rid = re.search(r'<div class="logo">BenchVision</div>([\w.-]+)</div>', source)
    if not rid:
        rid = re.search(r'<meta name="benchvision-run-id" content="([\w.-]+)">', source)
    if not rid:
        raise ValueError("无法识别旧版报告的运行 ID")
    data = dict(run_id=rid[1], recovered=True, config=blocks.get("运行参数",{}),
                metrics=blocks["客户端原始结果"],metrics_timeseries=info,
                server={"instances":[]},start_unix=0)
    # The original copy blocks were already formatted and masked. Preserve
    # them verbatim, parsing static argv only for the parallel strategy.
    for name, body in re.findall(r'<div class="recorded-command"><div class="row"><h3>([^<]*)</h3>.*?</small><pre>(.*?)</pre>',source,re.S):
        text = unescape(body)
        node = dict(recorded_text=text,provenance="历史 HTML 命令快照")
        if name.startswith(("压测","实际进程","子进程")):
            data["reproduction"]=node
            continue
        lines = text.splitlines()
        command = next((i for i,line in enumerate(lines) if line and not line.startswith(("#","export ","cd -- ",": "))),len(lines))
        try:
            node["launch_argv"]=shlex.split("\n".join(lines[command:]).replace(chr(92)+"\n"," "))
        except ValueError:
            pass
        node["role"]=unescape(name)
        if re.fullmatch(r"[PD]\d+", name):
            node["target_id"], node["role"] = name, name[0]
        data["server"]["instances"].append(node)
    series = {}
    match = re.search(r'const \$=id=>document.getElementById\(id\),duration=[^,]+,groups=',source)
    if match:
        groups = json.JSONDecoder().raw_decode(source[match.end():])[0]
        lookup = {"前缀缓存命中率 %":"local_hit_ratio","本地前缀命中率 %":"local_hit_ratio",
                  "外部前缀命中率 %":"external_hit_ratio","投机接收率 %":"spec_acceptance_ratio",
                  "投机接收长度 (tokens)":"spec_acceptance_length"}
        for label,points in groups.items():
            target, _, metric = label.partition(" / ")
            for t,value in points:
                sample = series.setdefault((t,target),dict(timestamp_unix=t,target_id=target,rates={}))
                if value is not None:
                    sample["rates"][lookup.get(metric,metric)] = value/100 if metric.endswith("%") else value
    data["saved_events"]=blocks.get("采样异常与事件",[])
    return data, [series[key] for key in sorted(series)]
