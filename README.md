<div align="center">

# BenchVision

**一份 HTML 看清单轮压测，用 Hub 对比多轮性能与复现配置。**

[![Release](https://img.shields.io/badge/release-v0.6.13-007D6B)](https://github.com/coder-fny/benchvision-dump/releases/tag/v0.6.13)
![Python](https://img.shields.io/badge/Python-3.9%2B-42658A)
![Dependencies](https://img.shields.io/badge/runtime_dependencies-0-374B58)

**[在线体验交互报告](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7)** · [启动脚本示例](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#replay) · [快速开始](#快速开始) · [本地生成](#试用示例) · [使用指南](docs/guide.md) · [Hub 报告库](docs/hub.md) · [更新说明](docs/releases/0.6.13.md)

</div>

**首 token 变慢了，排队发生在 Prefill 还是 Decode？** 在同一张图上对齐两端的等待请求数，再切到各个 DP，查看负载是否集中在少数引擎上。

BenchVision（`bvd`）自动记录 vLLM 压测结果、服务指标、启动命令和运行环境。沿用现有的 `vllm bench serve` 命令，压测结束后用浏览器打开一个 HTML 文件即可分析。支持普通部署、单 P、单 D 和 PD 分离。

[![BenchVision 报告预览，1P1D 双端对比显示第 33 秒 Prefill 排队 52 个请求，Decode 排队 6 个请求](docs/assets/overview.png)](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7)

*1P1D 合成示例，含 1,200 条请求。第 33 秒，P 端排队 52 个请求，D 端排队 6 个。图中数值仅用于演示。*

**[查看 2P2D 复现配置](https://coder-fny.github.io/benchvision-dump/demo-2p2d.html?v=0.6.13-7#replay)**　展开「启动与压测命令及环境变量」，分别查看 P0、P1、D0、D1 的启动命令和环境差异。在原始记录中下载无损还原的客户端 JSON。两份在线报告均使用合成数据。

**[查看 Decode 等待队列拆分](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#kv)**　示例第 33 秒，D 端共有 6 个请求等待，其中 1 个等待发起 KV、3 个等待完成通知、2 个已完成传输等待调度。选择单个 DP 查看来源，或切换到「按调度原因」查看 capacity 和 deferred。拖选时段后，均值随窗口更新。

报告复用 D 端已有的 `num_requests_kv_fetch_by_stage` 和 `num_requests_waiting_by_reason` 指标，无需改动启动和压测脚本。服务只提供一组指标时，仅展示对应口径。两组都缺失时隐藏拆分面板。两种口径不能相加，队列长度也不能直接换算为传输耗时。

**[查看首页指标卡](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#cache-summary)**　ITL 旁新增本地、外部 Prefix Cache 命中率及投机解码平均接收长度。PD 分离时看 P 端的两层命中率和 D 端的接收长度。悬停可核对计算所用的计数。

**[查看累计 QPS 曲线](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#tokens)**　服务端按正式压测区间累计，灰色准备和收尾区间不计入分母。各节点与 DP 共用起点，缩放不重置。旧报告缺少首请求时间时会标明估算或回退。合成示例中，1,200 条请求用时 61.151 秒，末点为 19.624 QPS。

**[查看 ITL 流式输出间隔分布](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#itl)**　客户端多久收到一次新内容？首页展示 ITL 平均值、P50 和 P90。悬停直方图可查看每个区间的样本数和占比，橙色柱保留长尾。对照 P95、P99 和 TPOT，可区分流式输出间隔与每个 token 的平均耗时。示例使用合成数据。

**[试用联动缩放](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#tokens)**　选择「双端对比 → 在途并发数」，横向拖选第 18–38 秒。图中同时显示 P、D 和两端合计的 Running + Waiting。向下查看同一时段的 EP 负载、逐请求散点和原始指标，双击图表恢复全程。

更新服务端和压测端后，按原命令重启 vLLM 即可。默认每秒从共享指标读取一次快照，压测结束后批量取回。无共享目录的实例沿用 HTTP 轮询。[了解适用条件和采集开销](docs/guide.md#高并发下的采样覆盖)。

**高并发时，D 端有没有漏采？** 打开[采集覆盖与开销](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#coverage)，对照 P、D 的采集方式、快照数和最长采样间隔。合成示例中两端各有 64 帧。再看 [KV 传输](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#kv)，按 DP 比较 Mooncake READ 次数、传输量和耗时。真实服务需保留可读的 D 端 INFO 文件日志。

**[查看 EP 负载均衡分析](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#ep)**　把鼠标移到第 33 秒，P 端均衡度降至 58%。切换到「最大负载」并对照 D 端，观察两端的负载变化。示例为合成数据。

升级采集端和服务端后，按原命令启动服务。BenchVision 自动读取已有的 EPLB 统计，不主动开启跨卡统计。详见[采集条件](docs/guide.md#ep-负载均衡)。

**v0.6.13 默认生成完整单文件 HTML**。自动报告和 `bvd pd-report` 都只需传递一个 HTML，离线打开即可查看图表和报告中保存的原始结果。大批量 ITL 按双精度无损分块保存，服务端指标复用相同时间轴和数值序列。压测结束后才压缩，可在「原始记录」下载完整 JSON.gz。建议使用支持 `CompressionStream` 和 `DecompressionStream` 的现代浏览器。

[试用原始服务指标](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#allmetrics) · 搜索「排队」，按节点和引擎筛选，最多同时对比 8 条曲线。勾选「仅看有变化」排除恒定值，选择累积计数器可切换到每秒速率。

**[本地与外部 Prefix Cache 命中率](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#tokens)**　切换「本地前缀命中率」和「外部前缀命中率」，比较 P、D 双端或各 DP 的趋势。「实测负载与链路」列出两层各自的命中和查询 token 数。分母不同，两个百分比不能直接相加。外部命中可能包含 P/D 传输，不能直接视为 KV Pool 命中。

**运行编码**随压测记录保存。新运行使用时间戳加完整 UUIDv4（32 位十六进制），`bvd capture` 使用 `capture-` 加完整 UUIDv4。由原 ZIP 或受支持的旧版汇总 HTML 重制时保留原编码，包括旧短码。HTML 的 `benchvision-run-id` 元数据可用于跨目录去重。重新导入没有运行编码的原始压测结果会创建新记录。

支持 vLLM 的 `start_times` 和 `latencies`。旧归档中若已保存完整、逐条对应的成功请求时间，重新生成报告即可查看[客户端输入 TPS、输出 TPS 和完成 QPS](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#tokens)，无需重新压测。

TPOT 优先使用客户端提供的各项统计值，缺失的分位数从逐请求数据计算。缺少逐请求 TPOT 时，按 `(端到端耗时 - TTFT) / (输出 Token 数 - 1)` 补算。仅输出一个 Token 时显示 `-`。

## 快速开始

只想管理已有 HTML？[安装并启动 Hub](docs/hub.md#1-启动)。

### 1. 安装到运行 vLLM 的 Python 环境

服务端和压测端使用不同环境时，两边分别安装。已经运行的服务需要重启才能加载插件。

```bash
curl -fsSL 'https://github.com/coder-fny/benchvision-dump/releases/download/v0.6.13/install.sh?rev=7' | bash
```

在 vLLM 所用的 Python 环境中执行。脚本默认使用 `python3`，下载并校验 WHL，再调用 `bvd status` 初始化环境基线。首次安装请在设置服务专用变量前执行，重新安装会保留已有基线。之后照常执行 `bash serve.sh`。离线安装可将两个附件下载到本地后执行 `bash install.sh ./benchvision_dump-0.6.13-py3-none-any.whl`。

### 2. 照常启动服务、运行压测

已有启动和压测脚本可以继续使用。下面以单机为例，将两个终端中的模型路径换成本地路径。

**服务端**

```bash
vllm serve /path/to/model --port 8000
```

**压测端**　等服务就绪后执行。加上 `--save-detailed`，让支持该选项的 vLLM 版本保存逐请求数据。

```bash
vllm bench serve --model /path/to/model --base-url http://127.0.0.1:8000 \
  --dataset-name random --random-input-len 1024 --random-output-len 128 \
  --num-prompts 200 --max-concurrency 16 --request-rate 4 \
  --save-result --save-detailed
```

### 3. 打开报告

终端会打印 HTML 路径，默认保存在 `~/.benchmark_vision/reports/`。文件名包含本轮可用的模型、部署形态、并行策略、负载和实测 QPS，方便从多轮结果里找到目标报告。

| 想知道什么 | 在报告里怎么看 |
| --- | --- |
| 实际吞吐赶得上发请求的速度吗？ | 对照目标 Request Rate、实测 QPS 和并发上限，再看 Running、Waiting 随时间的变化。 |
| EP 各卡的专家负载均衡吗？ | [EP 负载均衡分析](docs/guide.md#ep-负载均衡)展示均衡度、平均和最大负载，支持 P、D 对比。需服务已输出 EPLB 日志。 |
| 哪些请求拖高了首 token 延迟？ | 查看 TTFT 的平均值、P50、P90，点击散点定位请求，核对输入长度和排队时间。 |
| 输入 TPS 上升，有多少来自缓存？ | 对照输入 TPS、未命中 TPS、本地与外部前缀命中率。 |
| Decode 的投机解码表现如何？ | 一起看输出 TPS、TPOT、投机接收率和平均接收长度。 |
| 怎么复现上次的结果？ | 在「复现配置」复制已采集的启动命令、环境变量和压测命令。开启脚本快照后还可下载脚本 ZIP。 |

报告按实际采集内容展示。没有请求完成时间时，散点图按请求序号排列。每条请求只输出一个 token 时，TPOT 显示 `-`。

## Hub 本地报告库

从 v0.6.13 开始，Hub 随 WHL 安装。只需管理已有报告时，电脑上安装 Python 3.9+ 即可，无需安装 vLLM。运行以下命令，打开 [本机报告库](http://127.0.0.1:8719/)。

```bash
bvd hub
```

**从报告回到 Hub**　点击[示例报告顶部的「复制 Run ID」](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7)，粘贴到 Hub 搜索框即可定位同一轮压测。已归档的报告请在「已归档」中搜索。

**筛选多轮测试**　点击报告下方的标签，或从工具栏「标签」多选并切换任一、全部匹配。完整文件名自动换行。悬停或聚焦部署胶囊可查看各端并行策略，点击参数可进一步筛选。

**找回访问地址**　忘了 Hub 的访问地址？再次运行 `bvd hub`，命令会显示已运行的 Hub 地址并退出，原服务和数据目录保持不变。若其他程序占用了端口，可用 `bvd hub --port 0` 自动选择空闲端口。

Hub 默认读取 `~/.benchmark_vision/reports`，也可在「同步目录」添加其他路径。按运行编码去重，用表头筛选和自定义列找到可比的报告，再勾选 2 至 4 份查看性能和复现配置差异。索引和手动导入的副本保存在本机，默认位于 `~/.benchmark_vision/hub`。

点击报告行的星标即可收藏。**「我的收藏」也显示已归档的报告**。同一运行编码有多个副本时，默认显示最近修改的已收藏文件。

[查看 Hub 界面预览](https://coder-fny.github.io/benchvision-dump/hub.html?v=0.6.13-7) · [启动、筛选和旧库迁移说明](docs/hub.md)

## 试用示例

**[直接打开 1P1D 示例报告](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7)**，无需安装。

想在本地生成同一份报告？安装 BenchVision 后运行以下命令即可，无需模型或加速卡。

```bash
curl -fL https://raw.githubusercontent.com/coder-fny/benchvision-dump/v0.6.13/examples/demo-1p1d.zip -o demo-1p1d.zip
bvd pd-report demo-1p1d.zip -o demo.html
```

打开 `demo.html`，在「请求与吞吐趋势」选择 **双端对比 → Waiting**，悬停在第 33 秒查看两端读数。再切换到 **P · Prefill → 各 DP 多线**，看每个引擎的排队情况。

打开[环境变量基线与差异](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#env-diff)，对照安装时和服务启动时的值。示例中 `OMP_NUM_THREADS` 从 2 改为 P 端的 4 和 D 端的 8，`DEMO_DEBUG` 在两端都已移除。

想看服务怎么启动？打开[复现配置](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-7#replay)，展开「启动与压测命令及环境变量」，查看 P、D 的自定义变量、变更状态和脚本行号，分别复制启动和压测命令。也可直接下载脚本 ZIP，里面包含五份 Shell 模板和使用说明。示例使用合成数据，运行前请按实际模型和硬件调整配置。

## 接入 PD 分离

通过代理压测时，保留原来的请求入口。如果代理没有提供成员地址，在压测端指定可访问的 P、D 实例地址，帮助 BenchVision 找到各端的元数据和指标。

```bash
export VLLM_PERF_PD_ENDPOINTS="http://prefill.example.org:8000,http://decode.example.org:8000"
```

如果压测客户端是自定义脚本，可以用 [`bvd capture`](docs/guide.md#自定义压测脚本) 包裹原命令。多 P 多 D 可重复传入 `--p` 和 `--d`，也可通过支持节点列表的 `--router` 发现实例。压测开始前读取各节点的 `/_perf_meta`，在复现配置中按实例查看启动命令、并行策略及可用的环境基线差异。

`vllm bench serve` 自动采集、`bvd capture` 和独立采样默认均为每秒一次，采样窗口可能包含预热。端到端 QPS 以客户端结果为准，P、D 两端的完成速率不能相加。

## 保存与分享

```bash
bvd list
# 将 RUN_ID 换成上一步列出的单轮运行 ID
bvd export RUN_ID -o run.zip
bvd pd-report run.zip -o report.html
```

- **分享结果**　HTML 可离线查看。需要重新生成报告时，请保留单轮 ZIP，里面包含已归档的指标时序和引用的环境基线。
- **控制开销**　默认每秒采样。支持多进程共享指标的 vLLM 由服务端独立进程定时快照，压测结束后批量读取并生成 HTML。旧服务自动回退到 HTTP 轮询。设置 `BMV_METRICS=0` 可关闭自动服务端采样，便于在同一负载下比较开销。
- **保护敏感信息**　数据默认保存在本地。HTML 和 ZIP 可能包含内网地址、环境变量和命令。脚本正文需要显式开启采集，分享前请检查内容。

[命令行速查](docs/guide.md#命令行) · [指标口径与采样配置](docs/guide.md#服务端采样) · [环境配置](docs/guide.md#配置) · [从源码构建](docs/guide.md#从源码构建)
