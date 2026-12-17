# benchvision-dump

轻量级 vLLM benchmark 自动采集插件（`bvd`）。零第三方依赖，装上即生效：
在客户端（跑 `vllm bench`）与服务端（跑 `vllm serve`）的 Python 进程启动时自动挂载，
把性能指标、启动参数、运行环境与代码版本保存在本地 JSON 中，方便追溯两次压测之间的配置差异。

- Python >= 3.9，纯 Python 包（`py3-none-any`）
- 当前版本：[0.6.5](docs/releases/0.6.5.md)
- 数据目录：默认 `~/.benchmark_vision`（`runs/`、`servers/`、`reports/`、`pending/`）

## 快速开始

在服务端和压测端的 Python 环境中分别安装 [v0.6.5](https://github.com/coder-fny/benchvision-dump/releases/tag/v0.6.5)，再启动服务并运行原有压测。已运行的服务需重启才能加载新版插件。

```bash
python -m pip install --upgrade --force-reinstall --no-cache-dir https://github.com/coder-fny/benchvision-dump/releases/download/v0.6.5/benchvision_dump-0.6.5-py3-none-any.whl
bvd --version
bvd status
```

每轮结束后，直接打开终端打印的 HTML 文件。报告主体采用单栏布局，每个分析模块独占一行，顶部核心指标卡保留并排展示。单 P、单 D、PD 分离和普通部署共用一套报告模板，按已采集的数据展示以下分析。

| 视图 | 可查看的内容 |
| --- | --- |
| 概览 | 部署形态、P/D 并行策略、并发上限、目标 Request Rate、成功数、实测 QPS、输入与输出 TPS、TTFT 和 TPOT 的平均值及 P50、P90 |
| 请求与吞吐趋势 | P/D 双端对比、各 DP 曲线与汇总、未命中 TPS、运行和等待请求、缓存命中率、投机接收率与接收长度 |
| 负载与明细 | 长度分布、DP 负载均衡、KV 传输、NPU 采样和逐请求数据 |
| 复现配置 | 复制已采集的环境变量、启动和压测命令，下载已启用的脚本快照 |

可用视图取决于客户端结果和服务端暴露的指标。只有汇总数据时无法恢复逐请求明细。

**升级提示**　0.6.5 仅在本地归档，移除了 `login`、`upload` 和 `import-bundle`。跨机器分享请使用 `bvd export`。自定义压测客户端请参阅[外部采集示例](#在不修改脚本的情况下采集-pd)。

## 工作原理

wheel 根部带一个 `benchvision_dump_hook.pth`（内容 `import benchvision_dump.autohook;`），
安装后落在 site-packages 根目录，因此每个 Python 进程启动时都会执行 `autohook`。
`autohook` 只做字符串级的进程判定，普通进程不加载采集栈：

| 进程类型 | 判定依据 | 动作 |
| --- | --- | --- |
| bench 客户端 | `vllm bench` / `benchmark_serving.py` / `benchmark_throughput.py` | 采集 benchmark 结果 |
| vLLM 服务端 | `vllm serve`、`python -m vllm.entrypoints.openai.api_server` | 记录服务会话与启动参数 |
| 其他 | — | 完成进程识别后返回 |

## 从源码安装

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
bvd capture --help          # 查看外部压测采集选项
bvd pd-report run.zip -o report.html  # 从单轮归档生成离线报告
bvd pd-report old.html -o rebuilt.html  # 从 0.6.5 旧版汇总 HTML 恢复已保存的数据
bvd export [run_id ...] -o runs.zip  # 导出本地记录和引用的环境基线
bvd status                 # 查看归档目录和记录状态
bvd list [-n 30]           # 列出本地运行记录
bvd note <run_id> <text>   # 给记录加备注
bvd tag <run_id> <tag...>  # 打标签（-tag 移除）
bvd import <file.json>...  # 导入历史结果 JSON
bvd enable | disable       # 启停自动捕获（也可用数据目录下的 disabled 标记文件）
bvd reconcile              # 回收中断运行留下的 pending 标记
bvd config [key] [value]   # 查看/修改 settings.json
bvd --version
```

## 压测期间的服务端指标（0.6.5）

运行 `vllm bench serve` 或 `benchmark_serving.py` 时，自动采样使用独立 Python 子进程。Linux 下增加 10 点 nice 值，默认每 5 秒一次，HTTP 超时 800 ms，最长两小时。采样超时不会追赶错过的周期。收尾并发补采，客户端记录压测结束时间后才等待采集器，等待上限 3 秒。进程创建、服务端输出指标、日志和存储仍有资源成本。基准对照请用 `BMV_METRICS=0` 关闭这部分采集。显式指定原生 `--observer` 或 `--observer-config` 也会跳过自动采集。

自动模式优先用 `VLLM_PERF_PD_ENDPOINTS`，也支持启动元数据和路由成员发现。只对可信服务使用自动发现。Conductor 不提供实例地址时请显式配置。提供 `BMV_METRICS_CONFIG` 指向 JSON 可覆盖目标。examples/telemetry.json 仅采集本机的 P、Master、本地 NPU 和日志。examples/host-only.json 不访问推理端口。验证时使用独立命令和显式目标，避免路由发现。只需追加的目标放入 extra_targets。单个进程最多 32 个目标，每次每端点最多读取 8 MiB。日志和硬件仅按显式配置启用。独立运行示例：

```bash
python3 -m benchvision_dump.capture.metrics_sampler --config examples/telemetry.json --seconds 60
```

- 自动模式沿用原有归档条件。成功后记录中的 metrics_timeseries 关联 `$BMV_HOME/runs/metrics/<run_id>.jsonl.gz`，随 bvd export 导出。独立命令另存同名 JSON 摘要，不依赖服务安装插件。
- 时序行含采集机时间、目标 ID、角色及原始指标。engines 保存分引擎值，missing 和 complete 标识 Running、Waiting、KV 使用率缺项。建议显式配置预期 engine_ids，完全没出现的引擎无法通过动态发现推断。
- delta 先按引擎差分，再跨引擎相加。rates.qps 只统计完成量，排除 abort/error。prompt_tps、computed_tps、generation_tps 分别为输入、实际计算、生成速率。实际计算优先使用 local_compute，否则按输入减去缓存。客户端端到端 QPS、TTFT、TPOT 仍取原始 benchmark 结果，服务窗口包含预热，禁止把 P 和 D 的完成速率相加。不同角色分别按 target_id 查看。
- 优先使用进程启动时间。可配置同一 PID 命名空间下的本机 pid 或在 vLLM 目标设 check_meta 为 true，通过 /_perf_meta 获取 run_id，后者增加请求。无身份依据时差分标为 unverified。采集错误、计数回退、引擎或身份变化会断开差分窗口。缺指标不填零。
- Mooncake Master 提供容量、已分配量、写入对象大小、查询次数和失败计数。实际读写字节依赖后端暴露的 master_read_bytes_total 和 master_write_bytes_total。D2D 的传输耗时、字节数、失败数来自 vLLM histogram/counter，active_transfer_bytes_per_s 按累加传输耗时计算，不能当作链路峰值。
- log 来源只读取启动后追加的行，每次最多 4 MiB。提取 EPLB step、专家重平衡、Mooncake READ 事件，不存原始日志文本。日志轮转和截断会中断当前窗口。D 侧事件需要采集器能读取 D 日志。npu 来源仅读取本机 npu-smi info，不能代表远端卡。原始 Prometheus 标签可能包含模型和实例信息，分享前请检查。
- summary 中 seconds 表示有效差分时间，collector 给出自动采集进程 CPU 秒、子命令 CPU 秒、峰值 RSS 和 nice 值。启用额外采集前请先在目标负载上做开关对照。

## 在不修改脚本的情况下采集 PD

标准 vLLM 仍使用原有自动挂钩。客户端和服务端在启动时保存命令、目录、白名单环境变量和可读的模型配置。在启动前设置 `BMV_CAPTURE_SCRIPTS=1` 可附带本地脚本正文。归档时按 server run ID 关联同一数据目录里的服务快照，脚本正文不会通过 /_perf_meta 广播。标准压测已有的 input_lens、output_lens、ttfts 等数值数组会保留，未输出的字段不做推算。

其他客户端可在原命令外加一层采集。下面的 PID 来自本机已有服务，端口、PID 和结果路径需对应本次运行。不要把远端 PID 当作本机 PID。省略 PID 时仍可采集 HTTP 时序。

```bash
bvd capture --p http://127.0.0.1:25411 --d http://127.0.0.1:25421 \
  --p-pid "$P_PID" --d-pid "$D_PID" --scripts --engines 4 \
  --result result.json -- bash benchmark.sh
bvd export "$RUN_ID" -o run.zip
bvd pd-report run.zip -o report.html
```

- 入口等待前台压测命令退出，保留其非零返回码。请使用全新的结果路径。启动前读取快照，独立低优先级进程每五秒读取一次两端 /metrics，退出后读取结果并压缩归档。采集与压测共用机器和服务，仍有开销。可按需加 --p-log、--d-log 和 --npu。--simulation 标记模拟环境。
- --scripts 只读取参数里的 Python 和 shell 文件、同目录的直接字面量引用，以及 Linux 上可识别的父 shell 脚本。每个快照最多 8 个文件，每个最多 64 KiB。不执行脚本解析，不递归扫描目录。exec 已替换的入口可用 --include-script serve.sh 和 --include-script run-pd.sh 指定，标为手动提供。Linux 读取同用户进程的 /proc，macOS 用 KERN_PROCARGS2 读取参数和初始环境，并用 lsof 获取目录。没有访问权限时标记缺失。仅对可信命令开启脚本收集，敏感词过滤无法识别所有私密数据，分享前请检查 ZIP。
- --result 可省略，此时仅归档启动快照与服务时序。支持含 completed、duration 的标准 vLLM JSON。若已有客户端输出包含 client、requests、seconds、start_unix 的 PD 记录（字段示例见 capture/pd_trial.py），可生成完整逐请求报告。结果文件上限 128 MiB。不在请求路径插桩，无法从聚合指标恢复自定义客户端未记录的单请求事件。重建时优先使用单轮导出 ZIP。旧版汇总 HTML 没有保存各 DP 的完整时序，无法由它推算 DP 不均衡率。


### 命令来源与边界

- 外部采集将提交的 argv 保存在 reproduction 中。启动观察线程在约 50、300、1000 ms 时读取入口及其子进程，每轮最多八个进程。入口已稳定且不是 shell 时提前结束。process_observation.processes 保存各次观察到的不同进程和命令，附带 PID、父 PID、参数数组、目录、来源、白名单环境变量及采样命中次数。观察线程独立于压测进程，期间不会停止被测进程，也不代理流量。
- 复制命令时只进行 Shell 转义和分行。报告不执行脚本、不解析脚本内容来构造命令，也不将结果中的默认值、自动生成的盐值等添加到 argv。入口和进程分别展示。多个子进程可能包含辅助程序，不能假设每个进程都是压测客户端。
- 长时间预热后才启动的子进程、极短任务、在其他容器或其他主机启动的进程可能无法观测。操作系统提供的是采样时可见的参数和初始环境，无法还原用户原来的引号、重定向、管道或运行中修改过的环境。服务环境和压测结果可能包含内部信息，导出前请审阅。
- vLLM 自动挂钩在注入保存参数前记录自身进程，未安装挂钩的脚本可直接在原命令外使用 bvd capture。服务与客户端无需改动代码或脚本。脚本正文需显式开启 --scripts 或 BMV_CAPTURE_SCRIPTS=1。

## 每轮自动生成离线 HTML

安装本版本后，标准 vLLM 自动挂钩在压测退出并读到结果后生成报告。外部客户端使用原有的 `bvd capture … -- 原命令` 入口。无需再执行 export 或 pd-report。报告生成在正式压测计时和采样结束后进行，会增加命令退出前的处理时间。报告写入失败时不改变压测退出码。

默认目录为 `~/.benchmark_vision/reports/`，设置 BMV_HOME 后使用其下的 reports 目录。终端打印本轮绝对路径，`bvd status` 可查看目录。HTML 可离线打开，包含命令、内网地址及用户启用的脚本快照，请按原始采集记录的权限保管。

文件名按开始时间、模型、部署形态、并行策略、请求数 N、并发上限 C、目标 RR、实测 QPS 和运行 ID 后缀排列。相同并行策略只写一次，异构部署按 P 和 D 分开标注。模拟报告含 sim，缺失项省略。全部信息取自该轮记录。

标准 vLLM 和外部采集共用交互式报告。没有逐请求完成时间时，散点图使用原始数组序号，吞吐趋势只显示有时间依据的采样。每条请求只输出一个 token 时，TPOT 显示 `-`。只有汇总结果时展示已保存的指标、延迟统计和可用时序。服务端元数据不足以通过归档校验时，生成标有“客户端结果”的本地 HTML，不将其混入已核验的运行记录。没有可读结果的标准压测或被强制终止的进程无法自动生成报告。

趋势图中的前缀缓存命中率使用本地 prefix_cache_hits_total 与 prefix_cache_queries_total 的区间增量比，不含外部 KV 命中。投机接收率为接收草稿 token 数除以草稿 token 总数。投机接收长度按 vLLM 口径包含奖励 token，等于 1 加接收草稿 token 数除以草稿轮数。各 DP 分别做差，汇总时先合计分子、分母。分母为零、计数器缺失或重置时留空。

## 配置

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


## 本地归档

采集结果仅写入本地。跨机 PD 压测时，压测端仍通过测试集群内的 `/_perf_meta` 获取各服务实例的启动信息。

压测端将结果写入数据目录的 `runs/<run_id>.json`，服务端将启动会话写入各自数据目录的 `servers/`。使用 `bvd list` 查找运行，再用 `bvd export <run_id> -o run.zip` 打包记录及其引用的环境基线。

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

产物：`dist/benchvision_dump-0.6.5-py3-none-any.whl`。
`setup.py` 里的自定义 `build_py` 负责把 `benchvision_dump_hook.pth` 放进 wheel 根目录，
这是自动挂载生效的前提，不要删除。

## 归档格式与兼容性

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

安装插件后，在每个服务容器内执行 `bvd env baseline`，再设置本轮调优变量并启动服务。初始化基线和运行服务时使用同一个 `BMV_HOME`。需要重新建立基线时执行 `bvd env baseline --reset`。旧基线保留供历史记录和导出使用。

P/D 各自比较服务启动环境与本容器基线。初始化后环境字段为 `env_baseline_id` 和 `env_delta`（added / changed / removed），无基线时保留 env_snapshot。敏感值先脱敏再比较，因此两个不同的已脱敏值无法区分。差量描述环境变化，不能标识修改人。离线交付使用 `bvd export RUN_ID -o run.zip`，其中包含引用的基线。

0.6.3 起，初始化基线后，默认白名单以外的自定义变量也参与新增、修改、删除比较。未变化的白名单外变量仅参与服务容器本地比较，不进入接口、运行归档或离线包。BMV_ENV_SKIP 可排除名称或以下划线结尾的前缀。升级自 0.6.2 时请在设置调优变量前重新初始化基线；旧版未记录的变量从本次初始化起比较。

## 版本发布说明

从 [0.6.4](docs/releases/0.6.4.md) 起，每个版本在 `docs/releases/<版本号>.md` 记录用户可见的改动和验证方式。维护者将说明与版本号一并提交后，推送对应的 `v<版本号>` 标签，GitHub Actions 会用该说明创建 [GitHub Release](https://github.com/coder-fny/benchvision-dump/releases)。
