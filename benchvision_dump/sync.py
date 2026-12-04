"""Durable, account-bound delivery of locally archived benchmark runs."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import config
from .capture import envbaseline

API = os.environ.get("BMV_PLATFORM_API", "").rstrip("/")
APP = os.environ.get("BMV_PLATFORM_URL", "").rstrip("/")
DB = "platform-sync.sqlite3"


def request(method, path, body=None):
    if not API:
        raise ValueError("请先设置 BMV_PLATFORM_API 为可信的平台 API 根地址")
    args = ["vibe", "openapi", "request", "--method", method, "--url", API + path]
    if body is not None:
        args.extend(["--body", json.dumps(body, separators=(",", ":"), ensure_ascii=False)])
    # Only interactive login may prompt for credentials.
    proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    if proc.returncode:
        raise RuntimeError(f"Vibe 请求失败（退出码 {proc.returncode}），请检查网络及 vibe login status")
    try:
        envelope = json.loads(proc.stdout[proc.stdout.index("{"):])
        if not envelope.get("success"):
            raise ValueError()
        data = envelope["data"]["result"]
        result = json.loads(data) if isinstance(data, str) else data
        if not isinstance(result, dict) or result.get("error"):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("平台未确认请求，请检查网络、账号或应用权限") from None
    return result


def identity():
    user = request("GET", "/me").get("user") or {}
    if not user.get("id"):
        raise RuntimeError("需要登录 Vibe")
    return str(user["id"])


def enabled():
    return (config.home_dir() / DB).is_file()


def connect():
    return sqlite3.connect(config.home_dir() / DB, timeout=15)


def login(args):
    if not shutil.which("vibe"):
        raise RuntimeError("请先安装 Vibe CLI，然后运行 bvd login")
    try:
        account = identity()
    except RuntimeError:
        subprocess.run(["vibe", "login", "--browser"], check=True)
        account = identity()
    home = config.home_dir()
    home.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS profile (account TEXT NOT NULL, enabled_at INTEGER NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, state TEXT NOT NULL, attempts INTEGER DEFAULT 0,
            retry_at REAL DEFAULT 0, error TEXT, sent_at REAL)""")
        current = db.execute("SELECT account FROM profile").fetchone()
        if current and current[0] != account:
            raise RuntimeError("本归档目录已绑定其他账号。请切回原账号或使用独立 BMV_HOME")
        if not current:
            db.executemany("INSERT INTO runs(id,state) VALUES (?, 'history')",
                           ((p.stem,) for p in config.runs_dir().glob("*.json")))
            db.execute("INSERT INTO profile VALUES (?, ?)", (account, int(time.time())))
    print(f"已绑定平台账号 {account}，运行 bvd upload 可上传新记录。")
    return 0


def discover(db):
    with db:
        db.executemany("INSERT OR IGNORE INTO runs(id,state) VALUES (?, 'pending')",
                       ((p.stem,) for p in config.runs_dir().glob("*.json")))


def confirmed(receipt):
    return not receipt.get("copied") and sum(
        receipt.get(key, 0) for key in ("accepted", "duplicates", "restored")
    ) == 1


def send_baselines(record, read, sent):
    for ref in sorted(envbaseline.references(record) - sent):
        env = envbaseline.validate(ref, read(ref))
        reply = request("POST", "/environment-baselines", {"id":ref, "env":env})
        if reply.get("id") != ref:
            raise RuntimeError("平台未确认环境基线；保留记录待重试")
        sent.add(ref)


def deliver(db, account, rid, sent=None):
    try:
        record = config.read_json(config.runs_dir() / (rid + ".json"))
        if record.get("id") != rid or record.get("type") != "bench_run":
            raise ValueError("归档 ID 或类型不匹配")
        since = db.execute("SELECT enabled_at FROM profile").fetchone()[0]
        captured = datetime.fromisoformat(record["captured_at"]).timestamp()
        if record.get("source") != "auto" or captured < since:
            with db:
                db.execute("UPDATE runs SET state='history',error=NULL WHERE id=?", (rid,))
            return
        if identity() != account:
            raise RuntimeError("当前登录账号与归档绑定账号不一致")
        send_baselines(record, lambda ref: config.read_json(envbaseline.path_for(ref)), sent if sent is not None else set())
        receipt = request("POST", "/upload", {"runs": [record]})
        if not confirmed(receipt):
            raise RuntimeError("上传回执未确认原 run ID")
    except (OSError, KeyError, TypeError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        with db:
            db.execute("""UPDATE runs SET attempts=attempts+1,error=?,
                       retry_at=0 WHERE id=?""",
                       (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__, rid))
    else:
        with db:
            db.execute("UPDATE runs SET state='sent',sent_at=?,error=NULL WHERE id=?", (time.time(), rid))


@contextmanager
def worker_lock():
    # A separate database keeps the process lock independent of queue writes.
    with closing(sqlite3.connect(config.home_dir() / "platform-worker.lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            yield False
        else:
            try:
                yield True
            finally:
                lock.rollback()


def upload_pending():
    if not enabled():
        raise ValueError("请先用 bvd login 绑定归档目录；已有记录可用 bvd export 导出。")
    with worker_lock() as acquired:
        if not acquired:
            raise RuntimeError("上传任务正在运行；升级前启动的后台同步进程须先停止。")
        with closing(connect()) as db:
            account = db.execute("SELECT account FROM profile").fetchone()[0]
            discover(db)
            pending = db.execute("SELECT id FROM runs WHERE state='pending' ORDER BY id").fetchall()
            before = db.execute("SELECT COUNT(*) FROM runs WHERE state='sent'").fetchone()[0]
            sent_baselines = set()
            for (rid,) in pending:
                deliver(db, account, rid, sent_baselines)
            failed = db.execute("SELECT id,error FROM runs WHERE state='pending' AND error IS NOT NULL").fetchall()
            if failed:
                for rid, error in failed:
                    print(f"{rid} 上传失败：{error}")
                return 1
            sent = db.execute("SELECT COUNT(*) FROM runs WHERE state='sent'").fetchone()[0] - before
            print(f"账号 {account}，本次确认上传 {sent} 条运行")
            return 0


def status():
    if not enabled():
        print("  尚未绑定上传账号；bvd login 可绑定，bvd export 可离线导出")
        return
    with closing(connect()) as db:
        discover(db)
        account = db.execute("SELECT account FROM profile").fetchone()[0]
        counts = dict(db.execute("SELECT state,count(*) FROM runs GROUP BY state"))
        print(f"  平台 {APP}  我的运行 / {account}")
        print(f"  待传 {counts.get('pending', 0)}，已确认 {counts.get('sent', 0)}，历史跳过 {counts.get('history', 0)}")
        failed = db.execute("SELECT id,error FROM runs WHERE state='pending' AND error IS NOT NULL ORDER BY rowid DESC LIMIT 1").fetchone()
        if failed:
            print(f"  待重试 {failed[0]}：{failed[1]}；可再次执行 bvd upload")
        latest = db.execute("SELECT id FROM runs WHERE state='sent' ORDER BY sent_at DESC LIMIT 1").fetchone()
        if latest and APP:
            print(f"  最近送达 {latest[0]}  {APP}#/runs?q={quote(latest[0])}")


def export_runs(args):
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
                refs.update(envbaseline.references(config.read_json(paths[rid])))
                archive.write(paths[rid], "runs/" + paths[rid].name)
            for ref in sorted(refs):
                path = envbaseline.path_for(ref)
                env = envbaseline.validate(ref, config.read_json(path))
                archive.writestr("env-baselines/"+path.name, json.dumps({"type":"env_baseline","id":ref,"env":env}, ensure_ascii=False))
        tmp.flush()
        os.link(tmp.name, dest)
    print(f"已导出 {len(ids)} 条运行：{dest}")
    return 0


def import_bundle(args):
    """Import explicitly selected offline runs using the web app's upload route."""
    account = identity()
    with zipfile.ZipFile(args.bundle) as archive:
        entries = [e for e in archive.infolist() if e.filename.startswith("runs/") and e.filename.endswith(".json")]
        if not entries:
            raise ValueError("归档包内没有 runs/*.json")
        def read_base(ref):
            path = "env-baselines/" + envbaseline.path_for(ref).name
            if path not in archive.namelist():
                raise ValueError("离线包缺少环境基线：" + ref)
            return json.loads(archive.read(path))["env"]
        sent_baselines = set()
        for entry in entries:
            record = json.loads(archive.read(entry))
            rid = record.get("id")
            if record.get("type") != "bench_run" or entry.filename != f"runs/{rid}.json":
                raise ValueError(f"无效运行归档：{entry.filename}")
            send_baselines(record, read_base, sent_baselines)
            receipt = request("POST", "/upload", {"runs": [record]})
            if not confirmed(receipt):
                raise RuntimeError(f"平台未确认原 run ID：{rid}")
            print(f"{account}  {rid}  新增 {receipt.get('accepted', 0)}  "
                  f"重复 {receipt.get('duplicates', 0)}  恢复 {receipt.get('restored', 0)}")
    return 0
