"""bvd — benchvision-dump CLI"""
from __future__ import annotations

import argparse
import json
import os
import sys
import subprocess
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from . import __version__, config
from .capture import detector, recorder, runstate, vcsinfo
from .capture.result_scan import looks_like_vllm_result
from . import sync
from . import upload as upload_mod


def _fmt(v, width=12):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


# ------------------------------------------------------------------ commands

def cmd_status(args) -> int:
    home = config.home_dir()
    # Ensure settings.json exists so the user can find and edit it.
    if config.ensure_default_settings():
        print(f"已生成默认配置: {config.settings_path()}\n")
    runs = list(config.runs_dir().glob("*.json"))
    sessions = list(config.servers_dir().glob("*.json"))
    pending = list(config.pending_dir().glob("*.json"))
    print(f"benchvision-dump v{__version__}")
    print(f"  数据目录: {home}")
    print(f"  配置文件: {config.settings_path()}")
    writable = home.exists()
    if not writable:
        try:
            home.mkdir(parents=True, exist_ok=True)
            writable = True
        except Exception:
            pass
    print(f"  目录可写: {'是' if writable else '否 (!)'}")
    print(f"  自动捕获: {'停用' if config.is_disabled() else '启用'}")
    print(f"  运行记录: {len(runs)} | server 会话: {len(sessions)} | 待回收: {len(pending)}")
    sync.status()
    return 0


def cmd_config(args) -> int:
    """Show or edit settings.json."""
    # Ensure settings.json exists so the user can find and edit it.
    config.ensure_default_settings()
    path = config.settings_path()
    if args.config_key and args.config_key.startswith("obs_"):
        raise ValueError("此配置项已移除")
    if args.config_key and args.config_value is not None:
        # Set a value
        config.reload_settings()
        settings = dict(config._load_settings())
        settings[args.config_key] = _coerce_value(args.config_value)
        path.parent.mkdir(parents=True, exist_ok=True)
        config.atomic_write_json(path, settings)
        config.reload_settings()
        print(f"已设置 {args.config_key} = {args.config_value}")
        print(f"配置文件: {path}")
        return 0
    if args.config_key:
        # Show a single value
        val = config.all_settings().get(args.config_key)
        if val is not None:
            print(f"{args.config_key} = {val}")
        else:
            print(f"{args.config_key} = (未设置)")
        return 0
    # Show all
    print(f"配置文件: {path}")
    print(f"文件状态: {'已存在' if path.exists() else '创建失败（目录不可写）'}\n")
    effective = config.all_settings()
    defaults = {
        "home_dir": "~/.benchmark_vision",
        "debug": False,
        "disable": False,
        "server_dev_mode": True,
        "stale_hours": 6.0,
        "vcs_extra_dirs": [],
        "upload_url": "",
        "upload_token": "",
        "upload_headers": {},
    }
    for key in defaults:
        src = "环境变量" if _is_from_env(key) else ("settings.json" if key in config._load_settings() else "默认")
        val = effective.get(key, defaults[key])
        if key in ("upload_token", "upload_headers") and val:
            val = "***"
        print(f"  {key:20s} = {val!s:30s}  [{src}]")
    print(f"\n用法:")
    print(f"  bvd config <key>              # 查看某项")
    print(f"  bvd config <key> <value>      # 设置某项")
    print(f"  bvd config                    # 查看全部")
    return 0


def _coerce_value(raw: str):
    """Coerce string to bool/int/float/list/str for JSON settings."""
    low = raw.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    if raw.startswith("["):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def _is_from_env(key: str) -> bool:
    """Check if a settings key is currently set from an env var."""
    for env_name, settings_key in config._ENV_KEY_MAP.items():
        if settings_key == key:
            return os.environ.get(env_name) is not None
    return False


def cmd_upload(args) -> int:
    if not (args.url or args.token or args.all):
        if sync.enabled() or not (config._setting("upload_url", "BMV_UPLOAD_URL")
                                  or config._setting("upload_token", "BMV_UPLOAD_TOKEN")):
            return sync.upload_pending()
    try:
        result = upload_mod.do_upload(url=args.url, token=args.token, upload_all=args.all)
    except ValueError as e:
        print(f"错误: {e}")
        return 1
    except Exception as e:
        print(f"上传失败: {e}")
        return 1
    msg = f"已上传 {result.get('accepted', 0)} 条运行 + {result.get('sessions', 0)} 条会话"
    if result.get("duplicates"):
        msg += f"（{result['duplicates']} 条重复已跳过）"
    if result.get("message"):
        msg = result["message"]
    print(msg)
    return 0


def cmd_list(args) -> int:
    for path in sorted(config.runs_dir().glob("*.json"))[-args.limit:]:
        try:
            r = config.read_json(path)
        except Exception:
            continue
        c, m = r.get("config") or {}, r.get("metrics") or {}
        print(f"{r.get('id')}  [{r.get('status','?'):>11}] "
              f"model={_fmt(c.get('model_id'),18)} "
              f"thr={_fmt(m.get('request_throughput'),8)} "
              f"p99ttft={_fmt(m.get('p99_ttft_ms'),8)}")
    return 0


def cmd_note(args) -> int:
    path = config.runs_dir() / f"{args.run_id}.json"
    if not path.exists():
        print(f"未找到: {path}")
        return 1
    r = config.read_json(path)
    r["notes"] = args.text[:2000]
    config.atomic_write_json(path, r)
    print(f"已更新 {args.run_id} 备注")
    return 0


def cmd_tag(args) -> int:
    path = config.runs_dir() / f"{args.run_id}.json"
    if not path.exists():
        print(f"未找到: {path}")
        return 1
    r = config.read_json(path)
    tags = list(r.get("tags") or [])
    for t in args.tags:
        if t.startswith("-") and t[1:] in tags:
            tags.remove(t[1:])
        elif t not in tags:
            tags.append(t)
    r["tags"] = tags
    config.atomic_write_json(path, r)
    print(f"{args.run_id} tags = {tags}")
    return 0


def cmd_import(args) -> int:
    ok = fail = 0
    for f in args.files:
        p = Path(f).expanduser()
        if not p.is_file():
            print(f"跳过: {p}")
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            obj = None
        if not looks_like_vllm_result(obj):
            print(f"跳过 (未识别): {p}")
            fail += 1
            continue
        conf, metrics, extra = recorder.split_result(obj)
        status = recorder.decide_status(metrics, None)
        ts = datetime.fromtimestamp(p.stat().st_mtime).astimezone()
        rid = f"{ts.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"
        record = {
            "schema_version": 1, "type": "bench_run", "id": rid,
            "captured_at": ts.isoformat(timespec="seconds"), "source": "import",
            "tool": "import", "status": status,
            "config": {**conf, "extra": extra} if extra else conf,
            "metrics": metrics, "env": {},
            "server": {"base_url": None, "source": None, "info": {},
                       "env_snapshot": None, "launch_argv": None, "session_id": None},
            "notes": f"imported from {p.name}", "tags": ["imported"],
        }
        config.atomic_write_json(config.runs_dir() / f"{rid}.json", record)
        ok += 1
    print(f"导入 {ok} 成功, {fail} 跳过")
    return 0


def cmd_enable(args) -> int:
    (config.home_dir() / "disabled").unlink(missing_ok=True)
    print("已启用自动捕获")
    return 0


def cmd_disable(args) -> int:
    home = config.home_dir()
    home.mkdir(parents=True, exist_ok=True)
    (home / "disabled").write_text("disabled\n", encoding="utf-8")
    print(f"已停用自动捕获 ({home / 'disabled'})")
    return 0


def cmd_reconcile(args) -> int:
    from .store_lite import reconcile
    n = reconcile()
    print(f"回收 {n} 个标记")
    return 0


# ------------------------------------------------------------------- parser

def build_parser():
    import os
    p = argparse.ArgumentParser(prog="bvd", description="benchvision-dump: 采集与上传")
    p.add_argument("--version", action="version", version=f"bvd {__version__}")
    sub = p.add_subparsers(dest="command")

    from . import report_runtime
    sp = sub.add_parser("doctor", help="检查离线报告采集与渲染环境")
    sp.set_defaults(func=report_runtime.doctor)
    sp = sub.add_parser("observer-assets", help="导出可选的手动配置工具")
    sp.add_argument("directory", help="新建的目标目录")
    sp.set_defaults(func=report_runtime.export_assets)

    sp = sub.add_parser("status", help="采集/上传状态")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("login", help="绑定账号并设置新记录起点")
    sp.set_defaults(func=sync.login)
    sp = sub.add_parser("export", help="打包本地记录和基线为 ZIP")
    sp.add_argument("run_id", nargs="*", help="默认导出本地全部运行")
    sp.add_argument("-o", "--output", default="benchvision-runs.zip")
    sp.set_defaults(func=sync.export_runs)

    sp = sub.add_parser("import-bundle", help="以当前账号导入离线 ZIP")
    sp.add_argument("bundle")
    sp.set_defaults(func=sync.import_bundle)

    sp = sub.add_parser("upload", help="发送归档记录")
    sp.add_argument("--url", help="接收地址（默认 BMV_UPLOAD_URL）")
    sp.add_argument("--token", help="鉴权 token（默认 BMV_UPLOAD_TOKEN）")
    sp.add_argument("--all", action="store_true", help="通过兼容接口重新上传全部（含已上传）")
    sp.set_defaults(func=cmd_upload)

    sp = sub.add_parser("list", help="列出本地运行")
    sp.add_argument("-n", "--limit", type=int, default=30)
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("note", help="添加备注")
    sp.add_argument("run_id"); sp.add_argument("text")
    sp.set_defaults(func=cmd_note)

    sp = sub.add_parser("tag", help="打标签（-tag 移除）")
    sp.add_argument("run_id"); sp.add_argument("tags", nargs="+")
    sp.set_defaults(func=cmd_tag)

    sp = sub.add_parser("import", help="导入历史结果 JSON")
    sp.add_argument("files", nargs="+")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("enable", help="启用自动捕获")
    sp.set_defaults(func=cmd_enable)

    from .capture import envbaseline
    env_cmd = sub.add_parser("env", help="服务环境基线").add_subparsers(dest="env_action", required=True)
    baseline = env_cmd.add_parser("baseline", help="初始化本容器的环境基线")
    baseline.add_argument("--reset", action="store_true", help="显式重建基线，保留历史引用")
    baseline.set_defaults(func=envbaseline.initialize)

    sp = sub.add_parser("disable", help="停用自动捕获")
    sp.set_defaults(func=cmd_disable)

    sp = sub.add_parser("reconcile", help="回收中断标记")
    sp.set_defaults(func=cmd_reconcile)

    sp = sub.add_parser("config", help="查看/设置配置 (settings.json)")
    sp.add_argument("config_key", nargs="?", default=None, help="配置项名称")
    sp.add_argument("config_value", nargs="?", default=None, help="配置项值")
    sp.set_defaults(func=cmd_config)
    return p


def main(argv=None) -> int:
    import os  # keep module import-cost zero for the hook
    # Pods may default to latin-1 / POSIX locale; ensure Chinese output works.
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, 'reconfigure'):
            try:
                _stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
