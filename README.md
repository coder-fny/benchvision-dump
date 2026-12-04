# benchvision-dump

轻量级 vLLM benchmark 自动采集插件（`bvd`）。零第三方依赖，装上即生效：
在客户端（跑 `vllm bench`）与服务端（跑 `vllm serve`）的 Python 进程启动时自动挂载，
把指标、启动参数、环境与代码版本落盘为 JSON，供 BenchVision 平台可视化。

- Python >= 3.9，纯 Python 包（`py3-none-any`）
- 当前版本：0.6.4
- 数据目录：默认 `~/.benchmark_vision`（`runs/`、`servers/`、`pending/`）

## 工作原理

wheel 根部带一个 `benchvision_dump_hook.pth`（内容 `import benchvision_dump.autohook;`），
安装后落在 site-packages 根目录，因此每个 Python 进程启动时都会执行 `autohook`。
`autohook` 只做字符串级的进程判定，普通进程不加载采集栈：

| 进程类型 | 判定依据 | 动作 |
| --- | --- | --- |
| bench 客户端 | `vllm bench` / `benchmark_serving.py` / `benchmark_throughput.py` | 采集 benchmark 结果 |
| vLLM 服务端 | `vllm serve`、`python -m vllm.entrypoints.openai.api_server` | 记录服务会话与启动参数 |
| 其他 | — | 立即返回，无开销 |

## 安装

```bash
python -m pip install .
```

将 wheel 安装到运行 vLLM 的 Python 环境；服务端与客户端共用同一环境时只需装一次。安装后照常运行：

```bash
vllm serve <model> ...          # 服务端
vllm bench serve --model ...    # 客户端
```

## 命令行

```bash
bvd login                  # 使用 Vibe CLI 登录并绑定本归档目录
bvd export [run_id ...] -o runs.zip  # 可直接导入网页的离线包
bvd import-bundle runs.zip # 用当前 Vibe 账号将离线包导入我的运行
bvd status                 # 采集/上传状态
bvd list [-n 30]           # 列出本地运行记录
bvd note <run_id> <text>   # 给记录加备注
bvd tag <run_id> <tag...>  # 打标签（-tag 移除）
bvd import <file.json>...  # 导入历史结果 JSON
bvd enable | disable       # 启停自动捕获（也可用数据目录下的 disabled 标记文件）
bvd reconcile              # 回收中断运行留下的 pending 标记
bvd upload                 # 显式上传登录绑定后产生的待传运行
bvd upload --url U --token T  # 兼容 HTTP 接口，发送本地未上传的运行及服务会话
bvd config [key] [value]   # 查看/修改 settings.json
bvd --version
```

## 配置

本地采集和导出可直接使用。对接自有平台时，设置 `BMV_PLATFORM_API` 为可信的 API 根地址，可选设置 `BMV_PLATFORM_URL` 为网页地址。直接 HTTP 上传使用 `BMV_UPLOAD_URL` 和显式上传凭据。

所有配置项统一放在 `settings.json`（位置：数据目录下；默认 `~/.benchmark_vision/settings.json`，
可用 `BMV_HOME` 改）。`bvd config` 读写该文件；`BMV_*` 环境变量优先级更高，适合 CI/自动化。

| 配置项 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `home_dir` | `BMV_HOME` | `~/.benchmark_vision` | 数据根目录 |
| `debug` | `BMV_DEBUG` | `false` | 打印 `[bmv]` 调试日志到 stderr |
| `disable` | `BMV_DISABLE` | `false` | 全局关闭自动采集 |
| `server_dev_mode` | `BMV_SERVER_DEV_MODE` | `true` | 服务端采集开关 |
| `stale_hours` | `BMV_STALE_HOURS` | `6.0` | pending 标记超时判定为中断 |
| `vcs_extra_dirs` | `BMV_VCS_EXTRA_DIRS` | `[]` | 额外采集代码版本的仓库目录（`:` 分隔） |
| `upload_url` | `BMV_UPLOAD_URL` | 空 | 平台上传地址 |
| `upload_token` | `BMV_UPLOAD_TOKEN` | 空 | 平台鉴权 token |
| `upload_headers` | `BMV_UPLOAD_HEADERS` | `{}` | 额外请求头 |


## 采集和上传

压测机器只需安装插件，采集过程无需平台登录。benchmark 写入
`$BMV_HOME/runs/`，服务端写入 `$BMV_HOME/servers/`。

- 在同一目录中按需上传：先执行 `bvd login` 绑定账号，之后照常压测。
  需要归档到平台时运行 `bvd upload`。它处理本次扫描到的待传记录后退出。
  已配置自定义 HTTP 上传地址或 token 的旧客户端可继续显式执行兼容上传；绑定账号后默认走平台账号队列。
  上传失败时保留待传状态，再次执行该命令即可重试。首次绑定前的记录默认跳过。
  `bvd status` 可查看账号、待传数量和上传结果。
- 在另一台机器上传：采集后执行 `bvd export <run_id> -o run.zip`，
  复制到已登录 Vibe 的机器，再执行 `bvd import-bundle run.zip`。
  同一账号按原 run ID 去重。
- 从旧版升级：先停止该归档目录已运行的旧版 `python -m benchvision_dump.sync`
  进程，再更新插件。运行中的 vLLM 服务需重启才能加载新版采集钩子。

## 安全说明

- **环境快照遮蔽凭证**：`env_snapshot` 白名单命中 `*_AK` / `*_SK` / `*_KEY` / `*_TOKEN` / `*_SECRET`
  等名称时值替换为 `***`，只保留"设置过"这一事实。
- **settings.json 位置**：默认 `~/.benchmark_vision/settings.json`（不再写进 site-packages），
  pip 升级不会丢配置；旧版本写在包目录的配置仍会被自动识别。

## 从源码构建

```bash
python3 -m build                    # 推荐（需 pip install build）
# 或老环境直接：
python3 setup.py bdist_wheel
```

产物：`dist/benchvision_dump-0.6.1-py3-none-any.whl`。
`setup.py` 里的自定义 `build_py` 负责把 `benchvision_dump_hook.pth` 放进 wheel 根目录，
这是自动挂载生效的前提，不要删除。

## 目录结构

```
benchvision_dump_hook.pth     # 自动挂载钩子（site-packages 根）
benchvision_dump/
  __init__.py                 # 版本号 + 首次导入生成默认 settings.json
  autohook.py                 # .pth 入口，进程分类与挂载
  cli.py                      # bvd 命令
  config.py                   # 路径/配置解析（settings.json + BMV_* 环境变量）
  store_lite.py               # 本地 JSON 存储
  upload.py                   # 平台上传
  capture/                    # 采集实现
    detector.py               # 进程识别
    recorder.py               # bench 结果落盘
    serversession.py          # 服务端会话
    autosave.py               # 自动保存
    result_scan.py            # 结果文件扫描
    runstate.py               # 运行状态/pending 标记
    envinfo.py envpolicy.py   # 环境信息与过滤策略
    modelinfo.py serverinfo.py pdinfo.py vcsinfo.py
tests/                        # 冒烟测试
```

## 说明

本工程由官方 wheel `benchvision_dump-0.2.7-py3-none-any.whl` 还原而来：
源码逐字节一致，构建配置（`pyproject.toml` / `setup.cfg` / `setup.py` / `MANIFEST.in`）按 wheel 元数据重建，
用于恢复可维护的源码仓库。

### 0.5.1 跨机 PD 压测归档

每条新归档的 PD 压测在 `server.instances` 中分别保存 prefill 和 decode 的
`run_id`、启动参数 `launch_argv`、启动命令 `launch_command`、环境快照
`env_snapshot` 和对应的 `env_commands`。环境命令按采集范围内的生效值生成
`export` 语句，密钥等敏感参数会脱敏。顶层的 `benchmark_command` 和 `argv`
保留插件注入保存参数之前的压测命令，`metrics` 保存本轮性能数据。

任一角色缺少启动命令或环境信息，或服务压测没有成功请求或有效性能指标时，
该轮跳过归档。硬中断遗留的标记可用 `bvd reconcile` 回收到
`BMV_HOME/diagnostics/aborted/` 供排查。

### 0.5.2 PD 压测归档（schema_version 3）

压测端在 `BMV_HOME/runs/<id>.json` 写入本轮结果。顶层 `argv` 为 benchmark
命令参数，`metrics` 为性能结果。`server.cluster_run_id` 标识服务组合，
`server.instances` 为各角色独立的启动记录。按 `role` 查找 prefill/decode，
用 `launch_argv` 还原该端命令，用 `env_snapshot` 还原已采集的环境变量。
可在 POSIX shell 中按如下方式打印：
```bash
jq -r '.server.instances[] | "# " + .role, (.env_snapshot | to_entries[] |
  "export " + .key + "=" + (.value | @sh)), (.launch_argv | @sh)' "$record"
jq -r '.argv | @sh' "$record"
```
服务就绪后另存的 `servers/<session_id>.json` 按服务进程生成。

### 0.5.3 运行环境

PD 归档的 `environments` 数组按内容去重，数组下标从 0 开始。
`benchmark_environment_ref` 指向压测进程的环境，每个 P/D 实例的
`environment_ref` 指向对应服务进程的环境。环境包含 `cards`、
`cann_version`、`driver_versions` 和 `pip_list`（包名到版本的映射）。
服务端升级后需重新启动服务才能上报完整快照。旧端点只使用它实际返回的字段；
未上报或读取失败的版本、包清单以 null 表示。容器中无可见卡时 cards 为 []。

### 单 Prefill 和单 Decode

0.6.1 支持直接对单 P 或单 D 的服务地址压测，也可通过
`VLLM_PERF_PD_ENDPOINTS` 指定该服务唯一的元数据端点。角色由服务的
`/_perf_meta` 上报。新归档的 `topology_mode` 为 `prefill_only` 或
`decode_only`，`server.instances` 包含该端的启动参数、环境及运行标识。
混合 P/D 部署继续使用 `pd_disaggregated`；配置或路由报告的成员缺失时跳过归档。

### 0.6.2 服务环境基线

平台「使用文档」提供一键命令，在每个服务容器的 vLLM Python 环境中执行，完成下载、SHA-256 校验、安装和基线初始化。在设置本轮调优变量之前执行，随后启动服务。压测端也需安装相同版本。基线和运行应使用同一 BMV_HOME，普通重装保留当前基线；主动切换基线使用 `bvd env baseline --reset`。旧基线保留供历史记录和导出使用。

P/D 各自比较服务启动环境与本容器基线。初始化后环境字段为 `env_baseline_id` 和 `env_delta`（added / changed / removed），无基线时保留 env_snapshot。敏感值先脱敏再比较，因此两个不同的已脱敏值无法区分。差量描述环境变化，不能标识修改人。离线交付使用 `bvd export RUN_ID -o run.zip`，其中包含引用的基线；在另一台联网机执行 `bvd import-bundle run.zip`。采集与上传分离。

0.6.3 起，一键安装初始化后，默认白名单以外的自定义变量也参与新增、修改、删除比较。未变化的白名单外变量仅参与服务容器本地比较，不进入接口、运行归档或离线包。BMV_ENV_SKIP 可排除名称或以下划线结尾的前缀。升级自 0.6.2 时请在设置调优变量前执行安装命令；旧版未记录的变量从本次初始化起比较。

## 版本发布说明

从 [0.6.4](docs/releases/0.6.4.md) 起，每个版本在 `docs/releases/<版本号>.md` 记录用户可见的改动和验证方式。维护者将说明与版本号一并提交后，推送对应的 `v<版本号>` 标签，GitHub Actions 会用该说明创建 [GitHub Release](https://github.com/coder-fny/benchvision-dump/releases)。
