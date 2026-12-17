"""Export local run records and their referenced environment baselines."""
import json
import os
from pathlib import Path
import tempfile
import zipfile

from . import config
from .capture import envbaseline


def export_runs(args, *, quiet=False):
    directory = config.runs_dir()
    paths = {p.stem: p for p in directory.glob("*.json")}
    ids = list(dict.fromkeys(args.run_id or sorted(paths)))
    if not ids or any(rid not in paths for rid in ids):
        raise ValueError("没有可导出的记录，或指定 run ID 不存在")
    dest = Path(args.output).expanduser().absolute()
    if dest.suffix.lower() != ".zip":
        raise ValueError("导出文件名必须以 .zip 结尾")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent) as tmp:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            refs = set()
            for rid in ids:
                record = config.read_json(paths[rid])
                refs.update(envbaseline.references(record))
                if record.get("metrics_timeseries"):
                    name = "metrics/" + rid + ".jsonl.gz"
                    if record["metrics_timeseries"].get("path") != name:
                        raise ValueError("指标时间序列引用无效")
                    archive.write(directory / name, "runs/" + name)
                archive.write(paths[rid], "runs/" + paths[rid].name)
            for ref in sorted(refs):
                path = envbaseline.path_for(ref)
                env = envbaseline.validate(ref, config.read_json(path))
                archive.writestr("env-baselines/"+path.name, json.dumps({"type":"env_baseline","id":ref,"env":env}, ensure_ascii=False))
        tmp.flush()
        os.link(tmp.name, dest)
    if not quiet:
        print(f"已导出 {len(ids)} 条运行：{dest}")
    return 0
