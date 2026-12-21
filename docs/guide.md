# BenchVision 使用指南

[返回首页](../README.md) · [v0.6.13 发布说明](releases/0.6.13.md) · [下载 wheel](https://github.com/coder-fny/benchvision-dump/releases/download/v0.6.13/benchvision_dump-0.6.13-py3-none-any.whl)

**先选入口。** 如果你已经在跑 `vllm bench serve`，直接安装插件，保留原来的启动和压测命令即可。只有需要单独观察服务或使用自定义客户端时，才需要额外的采集命令。

| 我现在要做什么 | 从哪里开始 | 得到什么 |
| --- | --- | --- |
| 集中管理本机 HTML | [Hub 使用指南](hub.md) | 去重、筛选、分类和复现配置对比 |
| 没有模型，先看看报告 | [在线预览](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8) · [本地生成](#运行示例) | 1P1D 交互式 HTML |
| 用 vLLM 压普通服务、单 P 或单 D | [自动采集](#自动采集) | 压测结束后自动生成报告 |
| 通过代理压测 PD 分离服务 | [接入 PD 分离](#接入-pd-分离) | 同一份报告中对照 P、D 和各 DP |
| 用自己的脚本压测一对 P、D | [自定义压测脚本](#自定义压测脚本) | 命令快照、服务时序和可读的客户端结果 |
| 只观察运行中的服务 | [服务端采样](#服务端采样) | 压缩时序和 JSON 摘要 |
| 已有归档或旧版 HTML | [导出与重建](#导出与重建) | 重新生成一份单轮报告 |

[指标口径](#读懂报告) · [配置](#配置) · [命令行](#命令行) · [排查问题](#排查问题) · [从源码构建](#从源码构建)

## 安装

需要 Python 3.9 或更高版本。BenchVision 运行时只使用 Python 标准库。升级已有安装也可使用下面的命令。

```bash
curl -fsSL 'https://github.com/coder-fny/benchvision-dump/releases/download/v0.6.13/install.sh?rev=8' | bash
```

在 vLLM 所用的 Python 环境中执行。脚本默认使用 `python3`，下载并校验 WHL，再调用 `bvd status` 初始化环境基线。首次安装请在设置服务专用变量前执行，重新安装会保留已有基线。之后照常执行 `bash serve.sh`。离线安装可将两个附件下载到本地后执行 `bash install.sh ./benchvision_dump-0.6.13-py3-none-any.whl`。

- 只看报告或读取已有归档时，在本机安装一次就够了。
- 使用自动采集时，在压测端和每个服务实例实际运行 vLLM 的 Python 环境中安装。共用同一环境只需装一次。**已启动的服务需重启**，新进程才会加载插件。
- `bvd status` 显示本地数据目录、可写状态、自动捕获开关和报告目录。它不会检查远端服务是否就绪。

> **服务端部署前请检查访问范围。** 插件会提供包含启动参数和环境信息的 `/_perf_meta` 端点。默认未设置 `VLLM_PERF_TOKEN` 时，插件不要求访问令牌。只向可信压测端开放。有关令牌、开发模式和脚本快照，见[配置](#配置)。

## 启动 Hub

在单轮报告顶部点击「复制 Run ID」，把完整编码粘贴到 Hub 搜索框。浏览器禁止自动复制时，按提示手动复制。旧报告从升级后的 Hub 打开也可使用此功能，原文件不变。升级后请重启已运行的 Hub，保留原有数据目录。

按标签查找同一组实验时，点击报告下方的标签或工具栏「标签」。例如同时选择「基线」和「量化」，默认取并集，切换到「匹配全部标签」后只保留两者都有的报告。把鼠标移到部署胶囊上可查看并筛选 P、D 各自的并行策略。

安装后执行 `bvd hub`，在浏览器中打开 [本机报告库](http://127.0.0.1:8719/)。仅需管理报告时无需安装 vLLM。「我的收藏」包含已归档报告，并按运行编码显示最新的已收藏副本。详见 [Hub 使用指南](hub.md#收藏与归档)。

重复执行 `bvd hub` 可查看已有服务地址。如果首次启动指定了端口，例如 `bvd hub --port 8720`，再次执行时也要指定同一端口。其他程序占用端口时，可用 `bvd hub --port 0` 自动选择空闲端口。

## 运行示例

**[打开 1P1D 交互式报告](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8)**，无需安装。

要在本地生成同一份报告，请先安装 BenchVision，再在空目录执行以下命令。无需模型、加速卡或在线服务。

```bash
curl -fL https://raw.githubusercontent.com/coder-fny/benchvision-dump/v0.6.13/examples/demo-1p1d.zip -o demo-1p1d.zip
bvd pd-report demo-1p1d.zip -o demo.html
```

用浏览器打开 `demo.html`。这份[合成归档](../examples/demo-1p1d.zip)有 1,200 条请求。先选 **双端对比 → Waiting**，悬停在第 33 秒，P 端有 52 个请求等待，D 端有 6 个。再选 **P · Prefill → 各 DP 多线**，点击图例逐条隐藏或恢复曲线。

### 运行编码与缓存命中率

自动采集生成时间戳加 32 位十六进制 UUIDv4，外部采集使用 `capture-` 前缀和完整 UUIDv4。报告以 `<meta name="benchvision-run-id">` 保存运行编码。重制同一原始 ZIP 或支持的旧汇总 HTML 时沿用原编码。文件名只用于展示，跨目录识别请读元数据。

在「实测负载与链路」查看各节点两层命中率与命中 / 查询 token 数。两个分母分别取 `prefix_cache_queries_total` 和 `external_prefix_cache_queries_total` 的增量。「无查询」代表分母为零，「未采集」代表缺少计数，0% 代表有查询且未命中。外部命中也可能来自 P/D 传输。历史归档有连续原始计数时可恢复趋势，缺失的计数不会补零。

### 体验报告功能

首页「Prefix Cache · 投机解码」显示整轮加权结果。PD 分离时，本地、外部命中率分别用 P 端各节点的命中总量除以对应查询总量，不能相加。D 端平均接收长度为 1 加上接收草稿 token 总数除以草稿轮数。单端部署使用本端计数。悬停查看分子与分母，计数缺失或分母为零时显示 `-`。

[查看累计 QPS](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#tokens)。在「请求与吞吐趋势」中切换「完成 QPS」和「累计 QPS」，分别查看短期波动与整轮平均速率的变化。

- 客户端按累计成功请求数除以从压测开始经过的秒数计算。展示窗口只改变取点间隔，末点使用实际总时长。
- 服务端各节点和 DP 共用压测起点。优先使用归档的首请求时间和客户端时长。旧报告在完成总数一致且时间与服务活动吻合时，以末次完成采样减去压测时长估算起点，否则使用首次活动前的采样并标明估算。灰色准备和收尾区间不计入分母，压测中途的空闲仍计时。跨边界的增量按整个采样区间计入，可能有采样误差。P 和 D 分别计数，不能相加。计数器重置或增量不可核实时停止累计。
- 悬停可查看累计完成数和耗时。缩放只改变显示范围，保留原累计起点。

[查看 ITL 流式输出间隔](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#itl)。ITL 衡量客户端连续收到两次流式输出之间的时间。一次输出可能包含多个 token，因此 ITL 和 TPOT 可以相差很大。示例模拟了输出合并与间隔波动。

报告以毫秒显示 ITL。每个统计值优先采用客户端发布的结果。缺少的分位数由全部有效 `itls` 样本合并后线性插值计算，原始间隔单位为秒。直方图末柱包含所有超过或等于末档起点的样本。只有汇总结果时显示可用统计值，缺少间隔时不使用 TPOT 推算。

在「请求与吞吐趋势 → 双端对比 → 在途并发数」查看 P、D 与合计三条曲线。每端汇总所有节点的 Running 和 Waiting，按半个采样周期内的读数对齐。缺少节点时，该端与合计留空。交接中的请求可能同时计入两端，不能将合计直接当作客户端去重并发。

在时序图或按完成时间绘制的请求散点图上横向拖选，其他时间图同步放大。悬停时横轴显示指针时间，折线读数另列采样时间。可再次拖选、回退或双击恢复全程。各图按相对秒数对齐，客户端与服务端的零点可能不同。缩放只改变视图，整轮汇总与长度分布不变。

**高并发时，D 端有没有漏采？** 打开[采集覆盖与开销](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#coverage)，对照 P、D 的采集方式、快照数和最长采样间隔。合成示例中两端各有 64 帧。再看 [KV 传输](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#kv)，按 DP 比较 Mooncake READ 次数、传输量和耗时。真实服务需保留可读的 D 端 INFO 文件日志。


| 入口 | 可以试什么 |
| --- | --- |
| [请求与吞吐趋势](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#tokens) | 切换客户端、P、D、双端对比。查看未命中 TPS、前缀缓存命中率、KV 传输和 D 端投机接收率、接收长度 |
| [DP 负载均衡分析](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#loads) | 切换请求数、输入量和 KV 占用峰值，比较各 DP 的负载 |
| [EP 负载均衡分析](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#ep) | 切换 P、D 和双端对比，悬停查看第 33 秒 P 端的 58% 均衡度，核对第 40 秒的热点对比 |
| [KV 传输观测](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#kv) | 查看所有 DP 汇总或单个 DP 的等待队列，切换 KV 阶段和调度原因，拖选时段核对均值及传输计数与 READ 事件 |
| [服务端各阶段平均耗时](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#stages) | 对比 P、D 两端的 Render 预处理、排队、预填充和解码耗时 |
| [原始服务指标](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#allmetrics) | 搜索中文别名或指标名，按节点、引擎及其他标签筛选。可对比 P、D 共 8 条曲线，点击图例移除曲线。计数器可按实际采样间隔计算每秒速率，跳过回退和重复时间点 |
| [逐请求明细](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#requests) | 点击散点定位请求，切换延迟与长度，使用页首的导出按钮下载 CSV |
| [环境变量基线与差异](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#env-diff) | 两端共用同一份安装基线，逐行对比新增、修改、已移除和未变化的变量。脚本行号仅供定位声明。 |
| [复现配置](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8#replay) | 展开「启动与压测命令及环境变量」复制命令。展开「查看脚本快照」阅读脚本，或下载完整 ZIP |

脚本包包含 `prefill.sh`、`decode.sh`、`benchmark.sh`、`capture.sh` 和 `README.md`。这些是同机 4+4 卡的命令模板。使用前请替换模型路径，核对设备、地址、端口和连接器兼容性。`capture.sh` 会调用 `benchmark.sh`，两者不需要重复执行。

示例中的请求、环境、进程、设备和耗时全部由[示例生成器](../examples/build_demo.py)构造。在仓库根目录运行 `python -m examples.build_demo` 可重新生成示例 ZIP。曲线用于演示交互，不能作为硬件性能参考。

<details>
<summary>查看示例报告截图</summary>

[![1P1D 示例报告，双端等待请求趋势与悬停读数](assets/overview.png)](https://coder-fny.github.io/benchvision-dump/demo.html?v=0.6.13-8)

</details>

## TPOT 统计

TPOT 优先使用客户端提供的各项统计值，缺失的分位数从逐请求数据计算。缺少逐请求 TPOT 时，按 `(端到端耗时 - TTFT) / (输出 Token 数 - 1)` 补算。仅输出一个 Token 时显示 `-`。 失败请求、耗时缺失或端到端耗时小于 TTFT 的记录不参与补算。

## 单文件报告

自动报告和 `bvd pd-report` 默认将图表、逐请求明细、原始指标和报告已有的原始结果保存在同一个 HTML 中。无需外置 JSON 或网络连接。压缩在压测计时结束后进行，会占用报告生成时间。大批量逐请求 ITL 使用双精度分块存储，完整保留请求顺序、空行和数值。大规模指标按名称分组，相同时间轴和读数序列只存一份，查看时才解压。Hub 支持新旧报告。

展开「原始记录 → 客户端原始结果」下载完整 JSON.gz。大批量 ITL 在浏览器中按块还原，JSON 排版和键顺序可能变化。请使用支持 `CompressionStream` 和 `DecompressionStream` 的现代浏览器。

HTML 保留报告使用的数据。采集阶段已丢弃的字段无法恢复，需要重新生成报告时请保留原始 ZIP。分享前请检查命令和环境变量中是否有敏感信息。

## 自动采集

客户端曲线按请求完成时间分桶。优先使用 `request_start_times` 和 `request_end_times`。对于只提供 `start_times` 和 `latencies` 的 vLLM 版本，以最早的请求开始时间为零点，再加上各自的耗时（秒）得到完成时间。请保留逐请求明细。只有汇总数据时无法还原曲线。

### 普通服务、单 P 和单 D

已有脚本的用户可以直接运行原命令。以下示例以单机普通服务为例，在两个终端中将 `/path/to/model` 换成同一个模型路径。

**终端一 · 启动服务**

```bash
vllm serve /path/to/model --host 127.0.0.1 --port 8000
```

**终端二 · 等服务就绪后发起压测**

```bash
vllm bench serve --model /path/to/model --base-url http://127.0.0.1:8000 \
  --dataset-name random --random-input-len 1024 --random-output-len 128 \
  --num-prompts 200 --max-concurrency 16 --request-rate 4 \
  --save-result --save-detailed
```

`--save-detailed` 让支持该选项的 vLLM 版本保存逐请求数组。用 `vllm bench serve --help` 核对当前环境的参数。只保存汇总值时，报告无法还原每条请求。BenchVision 可自动补充结果保存参数，但不会自动开启详细数组。

测单 P 或单 D 时，将请求发往已经支持该压测方式的目标服务。插件根据服务上报的角色识别部署形态。切换到直连测试前，清除上一次 PD 测试留下的 `VLLM_PERF_PD_ENDPOINTS`，或只保留本次目标地址。

### 在哪里看结果

压测结束后，在压测端查找终端打印的 `BenchVision HTML:` 路径。报告可直接离线打开。文件名会按已采集内容加入模型、部署形态、并行策略、请求数、并发上限、目标速率、实测 QPS 和运行 ID 后缀。

| 默认路径（相对于 `~/.benchmark_vision/`） | 内容 |
| --- | --- |
| `reports/*.html` | 单轮离线报告，文件名包含 `sim` 时表示模拟运行 |
| `runs/<run_id>.json` | 已归档的客户端结果、服务实例和复现信息 |
| `runs/metrics/<run_id>.jsonl.gz` | 已关联的服务端采样，按行压缩保存 |
| `servers/` | 服务进程所在环境中的启动会话 |
| `env-baselines/` | 环境基线及引用 |
| `pending/` | 尚未收尾的运行标记 |

**有 HTML 不一定有可导出的记录。** 自动采集会检查服务就绪状态、成员完整性、启动参数、环境信息和有效性能指标。若客户端有可读的成功或部分成功结果，但服务端校验未通过，仍可能生成标有“客户端结果”的 HTML。该报告不会出现在 `bvd list` 中。没有可读结果或进程被强制终止时，无法保证生成报告。

## 接入 PD 分离

压测端需要区分两个地址。**请求入口**是原来的代理地址，**采集目标**是各 P、D 实例的服务地址。设置采集目标不会改变推理请求的路由。

1. 在 P、D 各实例及压测端安装插件，重启需要加载插件的服务。
2. 代理能提供完整成员信息时可使用自动发现。否则，在压测端显式指定各实例的基础 URL。多个地址用逗号分隔，省略 `/metrics` 和 `/_perf_meta`。
3. 继续使用原来的代理地址和压测命令。报告顶部应显示部署形态与两端并行策略，趋势图可以选择两端对比。

```bash
# 在压测端设置，替换为本轮可访问的实例地址
export VLLM_PERF_PD_ENDPOINTS="http://prefill.example.org:8000,http://decode.example.org:8000"
# 接着运行原来的 vllm bench serve 命令，--base-url 仍指向代理
```

角色取自实例元数据，不能靠地址顺序推断。若代理声明的实例数与实际发现的成员不匹配，自动归档可能失败。**能访问代理不代表能从压测端访问每个实例。** 请分别核对各实例的 `/_perf_meta` 和 `/metrics`。

## 自定义压测脚本

`bvd capture` 在外部启动压测命令并等待它退出。支持一对或多对 P、D，P 和 D 的数量可以不同。单端 vLLM 压测用[自动采集](#自动采集)，只读指标用[独立采样](#服务端采样)。

假设已有的 `benchmark.sh` 会在当前目录写出 `result.json`，并在压测结束后退出。请替换示例地址，确保运行前结果文件尚不存在。

```bash
bvd capture \
  --p http://127.0.0.1:25411 \
  --d http://127.0.0.1:25421 \
  --result result.json \
  -- bash benchmark.sh
```

`--` 之后是原命令。脚本自行决定请求入口。若脚本把压测放到后台后立即退出，采集也会提前结束。

### 多 P 多 D 与启动命令

[查看 2P2D 合成示例](https://coder-fny.github.io/benchvision-dump/demo-2p2d.html?v=0.6.13-8#replay)。复现配置按节点显示地址、启动命令及可用的环境基线差异。下载「原始记录 → 客户端原始结果」可还原所有 ITL 样本。

保留原来的服务脚本和压测脚本。下例用三个 Prefill 和两个 Decode 实例采集一轮，脚本负责产生新的 `result.json`。

```bash
bvd capture \
  --p http://p0:29416 --p http://p1:29416 --p http://p2:29416 \
  --d http://d0:39216 --d http://d1:39216 \
  --result result.json -- bash run.sh group
```

- 同一角色也可用逗号分隔地址。报告按同角色的地址顺序编号，单个实例沿用 P 或 D。跨轮对比建议维持顺序。日志路径和本机 PID 如需指定，按该角色的顺序逐个提供。服务、日志和 NPU 采集目标合计最多 32 个。
- 支持节点列表的路由可用 `--router http://proxy:8000` 代替全部 `--p`、`--d`。只提供聚合指标的 Conductor 无法返回实例清单，请显式提供地址。
- 没有指定地址或路由时，自动读取 `VLLM_PERF_PD_ENDPOINTS`，根据各节点元数据识别角色。无法判断角色或角色冲突时会在压测开始前提示，避免按顺序猜测。

压测客户端启动前，采集器并发读取各节点的 `/_perf_meta`，最多同时请求 8 个节点。服务进程需已加载 BenchVision 插件，配置了鉴权时使用匹配的 `VLLM_PERF_TOKEN`。从服务端快照获取启动参数、并行策略和已脱敏的环境变量。服务提供有效环境基线时，报告会列出每个实例的新增、修改和移除项。已知角色的某个服务无法返回元数据时，继续采集其指标，并提示缺失项。可读取的本机 PID 可补充命令。远端脚本正文不会随元数据自动下载。

新增的元数据读取只发生在准备阶段。计时期间沿用独立采样进程，结果归档和 HTML 生成在压测命令退出后进行。

| 可选参数 | 何时使用 |
| --- | --- |
| `--result PATH` | 读取脚本实际写出的新 JSON，最大 128 MiB。支持包含 `completed`、`duration` 的 vLLM 结果，或包含 `client`、`requests`、`seconds`、`start_unix` 的详细记录。省略时只采集命令和服务信息 |
| `--p-pid PID`、`--d-pid PID` | 采集器能直接读取对应本机进程时补充服务命令和环境。跨主机或 PID 命名空间不同请省略 |
| `--engines 4` | 两端都预期有 4 个引擎时，检查编号 0–3 的指标是否齐全。两端数量不同可省略 |
| `--p-log PATH`、`--d-log PATH`、`--npu` | 读取采集器可访问的日志和本机 NPU。指定远端 URL 不会让硬件采集自动切到远端 |
| `--scripts`、`--include-script PATH` | 显式保存脚本正文。对已被 `exec` 替换的脚本，可配合 `--scripts` 重复指定路径 |
| `--simulation` | 在报告和文件名中标记模拟运行 |

外部入口会关闭子进程的重复自动捕获，并使用自己的采样目标。不要同时设置 `BMV_METRICS=0`。原命令失败时保留其非零退出码；即使压测成功，结果文件无效或采集失败也可能让外层命令返回非零。先查看终端中的运行 ID 和错误信息。

## 服务端采样

### 选择采样方式

| 入口 | 默认间隔 | HTTP 超时 | 输出 |
| --- | ---: | ---: | --- |
| `vllm bench serve`、`benchmark_serving.py` 自动采样 | 1 秒 | 5,000 ms | 随通过校验的本轮记录归档 |
| `bvd capture` | 1 秒 | 5,000 ms | 随外部采集记录归档 |
| `python -m benchvision_dump.capture.metrics_sampler` | 1 秒 | 5,000 ms | 独立时序和摘要，不生成压测报告 |

表中为未覆盖的默认值。自动采样默认最多运行 2 小时。采样器按实际间隔计算速率，错过的周期不补发。离线 `vllm bench throughput` 不会启动这里的在线服务采样器。

每个指标端点独立串行采集，慢响应不触发并行补采。默认 HTTP 超时 5 秒，收尾等待在压测计时结束后进行。「采集覆盖与开销」按实际请求显示成功率，另列超时次数和跳过的周期。原始时序中相邻读数间距超过采样周期的 1.5 倍时标记缺口。

跨缺口仅在引擎集合、可用指标和已知服务身份一致且计数未回退时累计差值。缺少服务身份时，跨缺口结果标为估算。报告按计数器增量与实际间隔计算平均 TPS、QPS 和传输速率，命中率与投机接收率按区间增量计算。原始采样视图中悬停可查看区间。期间的瞬时速率、队列深度和峰值无法还原。

### 高并发下的采样覆盖

服务端和压测端都更新 BenchVision 后，按原命令重启 vLLM 以加载插件。沿用原来的启动和压测脚本即可。默认 1 秒间隔下，自动采集和 `bvd capture` 按节点协商采集方式。在报告「采集覆盖与开销」中查看每个 P、D 的采集方式、快照数、快照耗时和缺口。

- **服务端定时快照**　适用于启用了 Prometheus 多进程共享目录的 vLLM。采集开始时，服务端按需启动一个低优先级独立进程，只读已有指标文件。同一目录的多个 API 进程共享采样，保留各 DP、标签和直方图。压测期间不逐秒请求 `/metrics`。结束时固定末帧，再分批取回并生成报告。采样首尾可能包含预热或收尾。
- **快照不完整**　每个共享目录的压缩帧缓存上限为 128 MiB，超出后先淘汰最早的数据。服务进程退出、缓存覆盖或批量读取失败可能导致缺失。报告保留取得的读数，无法还原的瞬时值留空。最后一个会话关闭后停止采样，空闲约 5 秒后进程退出。客户端异常退出时会话按采集时限加 60 秒过期。
- **HTTP 轮询**　旧插件、无共享目录、起始握手失败、显式 `check_meta` 或自定义为非 1 秒的采样间隔会沿用原采样。也可以在采样 JSON 中设置 `"server_snapshots": false`。新接口 `POST /_perf_meta/snapshots` 沿用元数据令牌校验，经过代理时需要允许该路径。

独立进程仍会使用少量 CPU 和内存。需要量化对吞吐与时延的影响时，在相同负载下用 `BMV_METRICS=0` 对照，比较多轮 QPS、TTFT 和 TPOT。

对于 HTTP 轮询，先比较「采集覆盖与开销」中的跳过周期、HTTP 抓取和解析耗时。即使请求全部成功，抓取与处理超过采样周期时仍会漏点。尽量避免多个监控程序同时轮询同一端点。若端点持续响应较慢，可以将采样周期设为 2 至 3 秒，降低抓取频率。调整图表窗口只改变展示，不会补回缺失的瞬时数据。

### 自动采集 Decode READ 日志

Linux 上使用含此功能的 BenchVision 启动 D 服务和采集端，沿用原有启动及压测命令。新版 D 端插件复用 EPLB 首尾请求，记录标准输出与错误输出指向的普通文件位置。若日志为共享目录中的 `head/server.log`，也会检查同属主的 `worker/server.log`。显式指定本机 D PID 时可直接读取该进程的文件日志。已设置 D 日志目标时使用原显式配置，避免重复计数。

- 自动模式只在结束时解析新增的 Mooncake `KV cache transfer for requests ... took ... ms` 日志。只保存 DP、耗时、区间数、字节数，不保存原行或请求 ID。不要让无关服务共用同一日志。统计覆盖首尾采样之间的所有 READ，可能包含同期其他请求。
- 每个端点限制新增 64 MiB、10 万条事件和约 2 秒解析时间。日志轮转、超限、管道、终端输出、未输出 INFO 或缺少插件时，可能无法补充 READ。使用「KV 传输观测」核查采集状态及各 DP 的覆盖范围。数据仅用于日志统计，不覆盖 Prometheus 原始读数。
- 采集配置中设置 `"kv_logs": false` 可关闭自动日志解析。禁用 EPLB 首尾采集也会停用远端自动发现。旧服务须在升级后按原命令重新启动以加载插件。

### 指定采样目标

将下列内容保存为 `metrics.json`，按部署修改地址和引擎编号。用 `target_id` 区分实例，`role` 填 `P`、`D` 或 `single`。同一地址不要重复配置。

```json
{
  "interval_ms": 1000,
  "timeout_ms": 5000,
  "targets": [
    {"target_id": "P0", "role": "P", "url": "http://127.0.0.1:25411", "engine_ids": [0, 1, 2, 3]},
    {"target_id": "D0", "role": "D", "url": "http://127.0.0.1:25421", "engine_ids": [0, 1, 2, 3]}
  ]
}
```

- **随 vLLM 压测采样**　在压测端设置 `export BMV_METRICS_CONFIG="$PWD/metrics.json"`，然后运行原命令。`targets` 替换自动发现的采样目标。若只想追加目标，省略 `targets` 并使用 `extra_targets`。此文件不替代 PD 成员元数据配置。
- **单独观察 60 秒**　执行下面的命令。独立运行时显式提供目标，不依赖客户端压测。终端打印摘要路径、快照数和错误数，摘要与时序位于 `runs/metrics/`。

```bash
python -m benchvision_dump.capture.metrics_sampler --config metrics.json --seconds 60
```

最多配置 32 个目标，每次每端点最多读取 8 MiB。需要扩展时参考 [vLLM、Mooncake Master、日志和 NPU 配置](../examples/telemetry.json) 或 [跳过推理端口的配置](../examples/host-only.json)。后者仍访问 Mooncake Master。请先修改示例中的端口和日志路径。

<details>
<summary>如何判断某段曲线是否可信</summary>

- `engines` 保存各引擎读数。`missing` 和 `complete` 描述 Running、Waiting、KV 使用率等缺项。动态发现无法识别从未出现的引擎，已知数量时建议指定 `engine_ids`。
- 采样器优先使用配置的本机 PID 或端点暴露的进程启动时间。可设 `check_meta: true` 额外查询服务身份。缺少身份依据时连续性标记为 `unverified`。
- 采集失败、计数器回退、引擎集合或进程身份变化会中断差分。速率至少需要两个连续有效样本。检查 `metrics_timeseries.summary` 中的 `resets`、`incomplete`、`identity_verified`。
- `log` 目标只读取采样开始后追加的日志，提取可识别的 EPLB 和 Mooncake 事件。日志轮转、截断或无读取权限都可能导致事件缺失。

</details>

### 评估采集开销

自动采样使用独立 Python 进程，在支持的平台尝试将 nice 值增加 10。报告在压测计时结束后生成，可能延长命令退出时间。服务端导出指标、读日志、运行 `npu-smi` 和写盘仍有开销。

要评估影响，保持请求集、预热、缓存状态、并发与速率一致，交替运行多轮。比较以下三种设置的 QPS、TTFT、TPOT，再查看报告里的采集 CPU 时间和峰值内存。

| 在压测端启动前设置 | 用途 |
| --- | --- |
| `BMV_DISABLE=1` | 关闭该进程的自动捕获，使用压测工具自身输出作为对照 |
| `BMV_METRICS=0` | 保留客户端自动记录和报告，关闭后台指标采样 |
| 两者均不设置 | 按当前配置正常采集 |

若客户端显式使用 `--observer` 或 `--observer-config`，BenchVision 也会跳过自动指标采样。以上对照针对标准压测入口。

## 读懂报告

**先看客户端结果，再看服务端趋势。** 客户端计时覆盖这一轮请求，服务端采样窗口可能还包含预热和收尾。排查某个时间段时，请先核对两边的时间范围。

| 问题 | 看哪些指标 | 解读方式 |
| --- | --- | --- |
| 发出的负载和完成量一致吗？ | 并发上限、目标 Request Rate、实测 QPS | 并发上限是配置值，峰值并发另看实测负载。`inf` 表示不限制到达速率，并发上限仍有效 |
| 请求在哪一端排队？ | 双端对比 → Waiting / Running | 在同一时刻比较 P 和 D，再切到单端查看各 DP。短暂排队可能发生在采样点之间 |
| 同样的输入量，计算量为什么不同？ | 输入 TPS、未命中 TPS、前缀缓存命中率 | 未命中 TPS 优先使用本地计算计数，缺少时按输入减去已缓存 token 估算。本地和外部各按该层命中 token 数除以查询 token 数，百分比不能相加 |
| 慢在首 token 还是后续生成？ | TTFT、TPOT 的平均值、P50、P90 | TTFT 是首 token 延迟，TPOT 是后续每个输出 token 的平均耗时。每条请求只输出 1 个 token 时，TPOT 显示 `-` |
| 是少数 DP 负载过高吗？ | DP 负载均衡分析 | 对照成功请求、输入量、未命中量和 KV 使用峰值。不均衡率为同端最大值除以均值，再减 1，按百分比显示 |
| 投机解码接收了多少？ | 投机接收率、投机接收长度 | 接收率为接收的草稿 token 数除以提出的草稿 token 数。接收长度为 1 加接收的草稿 token 数除以草稿轮数，含奖励 token |

在「请求与吞吐趋势」切到服务端或双端对比，使用「展示窗口」合并已有采样点。默认保留原始读数。TPS、QPS 和传输速率按区间中点归窗、按时长加权，其他指标取窗口内有效读数的算术平均。悬停可查看窗口范围和数值。切换窗口不会改变采集频率，也无法恢复采样点之间的波动。

服务端速率按相邻样本的计数增量除以实际间隔计算。汇总 DP 时先对各引擎做差，比例指标先合计分子和分母。**不要将 P 和 D 的完成 QPS 相加**，它们可能处理的是同一批请求。服务端完成量排除标为 abort 或 error 的请求。

### EP 负载均衡

服务端和压测端都安装带此功能的版本，按原命令启动服务和压测。已运行的服务需在下次正常启动时加载新版。支持普通部署、单 P、单 D 和能定位各实例的 PD 分离。每个节点独立统计，主模型和草稿模型按匿名模型标识区分。

- 在「EP 负载均衡分析」切换均衡度、平均负载和最大负载。均衡度为 EPLB 日志中的 avg_tokens / max_tokens，越接近 100% 越均衡。按有效样本等权计算均值、最低值、P50、P90。Step 在调度周期内可以重复。
- 重平衡完成与跳过按日志条数展示。仅在引擎实际输出热点对比时显示调整前后的 mean 和 max。日志未输出时无法推断实际迁移次数。
- 仅观察已有的 vLLM EPLB 日志，不开启额外的跨卡统计。若引擎关闭了 log_balancedness、过滤了 INFO 或测试不足一次输出间隔，报告会提示无样本。旧报告没有原始事件时无法补算。
- 默认每个服务使用约 520 KiB 的私有映射，保留最近 8192 条事件。API 与 rank 0 worker 需共享映射目录及进程环境。服务端不接管标准输出，不保存原始日志行。独立采集进程在首尾读取 /_perf_meta/eplb，沿用元数据接口鉴权。时间按服务端事件距读取时刻的间隔对齐，存在网络延迟误差。并行压测共享服务负载，不能按请求归因。
- 若显式提供对应角色的日志目标，则优先从日志增量解析，避免重复。采集配置顶层设置 `"eplb": false` 可关闭自动读取。显式日志目标不受该项影响。

### 哪些视图取决于采集内容

- **请求明细**需要可对齐的数值数组或详细请求记录。只有汇总结果无法还原散点。没有有效的逐请求完成时间时，横轴使用请求序号，客户端时间曲线不会凭空补齐。
- **各 DP 曲线**需要带引擎标签的连续样本。只有汇总速率时，无法反推出某个 DP 的读数。
- **KV 传输**需要对应的字节和耗时计数，或可识别的 READ 日志。块列表长度不能直接换算为带宽。Mooncake Master 的容量、读写统计与 P/D 直传指标分别来自不同端点。
- **复现配置**只展示实际记录的参数、环境和快照。复制前请核对模型路径、主机地址、设备编号和已脱敏的值。Shell 引号、管道、重定向以及运行中修改的环境变量未必能还原。

## 导出与重建

在压测端找到运行 ID，然后导出**一轮**。下面的 `RUN_ID` 替换成 `bvd list` 显示的完整 ID。

```bash
bvd list -n 10
bvd export RUN_ID -o run.zip
bvd pd-report run.zip -o report.html
```

`bvd export` 可以打包多轮；省略 ID 会导出全部本地运行。`bvd pd-report` 一次只接受一轮归档。请使用新的输出文件名，已有 ZIP 和 HTML 不会被覆盖。

| 手头的文件 | 如何使用 |
| --- | --- |
| HTML 报告 | 直接用浏览器打开，无需连接原服务 |
| 单轮 ZIP | 优先用它重建，保留已归档的时序和环境基线引用。支持 schema v3、`bvd.external.1` 和 `bvd.pd.1` |
| 旧版 0.6.5 汇总 HTML | 运行 `bvd pd-report old.html -o rebuilt.html`。需要原页面含“客户端原始结果”和“采集覆盖与开销”。可恢复已保存的数据，无法补回未存储的 DP 计数和请求完成时间 |
| 历史 vLLM JSON | `bvd import result.json` 可导入本地列表。它生成 schema v1 记录，不自动补采服务信息，也不能直接用当前报告入口重建 |

<details>
<summary>单轮 ZIP 里有哪些文件？</summary>

| 路径 | 内容 |
| --- | --- |
| `runs/<run_id>.json` | 单轮主记录。标准 vLLM 归档从 `config`、`metrics`、`server.instances` 查看负载、结果与各实例启动参数 |
| `runs/metrics/<run_id>.jsonl.gz` | 有采样时由 `metrics_timeseries.path` 引用，路径相对于 `runs/` |
| `env-baselines/<id>.json` | 已关联的环境基线，按 ID 去重 |

标准归档中的 `environment_ref` 和 `benchmark_environment_ref` 是 `environments` 数组的下标，从 0 开始。进程命令和脚本快照可能位于 `reproduction`、`server_reproduction`、`process_observation`。不同入口可用字段不同。

</details>

## 配置

用 `bvd status` 确认当前生效的数据目录和配置文件位置。默认配置文件是 `~/.benchmark_vision/settings.json`。设置 `BMV_HOME` 后，命令和新启动的进程会在指定目录查找配置。请在压测和后续导出时使用同一个目录。

### 持久配置

下表中的环境变量优先于同名用途的配置项。执行 `bvd config` 查看设置，使用 `bvd config stale_hours 12` 这类命令修改。自动捕获还会检查数据目录下的 `disabled` 标记。

| 配置项 | 环境变量 | 默认值 | 作用 |
| --- | --- | --- | --- |
| `home_dir` | `BMV_HOME` | `~/.benchmark_vision` | 数据根目录 |
| `disable` | `BMV_DISABLE` | `false` | 停用自动捕获 |
| `debug` | `BMV_DEBUG` | `false` | 调试。排查早期挂钩问题请在启动前显式设置 `BMV_DEBUG=1` |
| `server_dev_mode` | `BMV_SERVER_DEV_MODE` | `true` | 允许插件在未指定时设置 `VLLM_SERVER_DEV_MODE=1`，方便读取 `/server_info` |
| `stale_hours` | `BMV_STALE_HOURS` | `6` | 回收遗留运行标记时的超时阈值 |
| `vcs_extra_dirs` | `BMV_VCS_EXTRA_DIRS` | `[]` | 额外检查版本的仓库目录，环境变量用冒号分隔 |

### 进程环境变量

以下选项直接从进程环境读取。将它们设置在需要生效的终端或容器中。

| 变量 | 用途 |
| --- | --- |
| `VLLM_PERF_PD_ENDPOINTS` | 压测端指定服务成员地址，逗号或分号分隔 |
| `VLLM_PERF_TOKEN` | 服务端与压测端配置相同的令牌，供元数据接口校验。它不会给采样器的 `/metrics` 请求自动添加认证 |
| `BMV_METRICS_CONFIG` | 自动采样的 JSON 配置路径 |
| `BMV_METRICS=0` | 停止自动服务端指标采样 |
| `BMV_AUTO_SAVE=0` | 禁用自动补充结果保存参数。此时应自行确保压测工具写出可读取的结果 |
| `BMV_CAPTURE_SCRIPTS=1` | 在自动采集时附带可识别的本地脚本正文 |
| `BMV_ENV_EXTRA` | 追加自定义变量名或以下划线结尾的前缀，例如 `MYTEAM_,CUSTOM_MODE`。用逗号分隔 |
| `BMV_ENV_SKIP` | 排除指定变量或以下划线结尾的前缀，例如 `PRIVATE_,INTERNAL_KEY` |

### 查看启动脚本设置的变量

照常运行 `bash serve.sh 192.0.2.10` 或原有的启动命令。在「复现配置 → 启动与压测命令及环境变量」查看各服务的启动环境。采集在服务启动时完成，不需要修改脚本或手动建立基线。

- Linux 和 macOS 上，同用户的父 Shell 仍可读时，自动对比父 Shell 初始环境与服务进程收到的环境。表中展示新增、修改、移除及简单声明的行号。行号不证明某个分支执行过。可观测到 `source` 带来的最终变化，不能还原临时赋值或未导出的局部值。
- `exec` 可能替换入口脚本。如果父脚本明确调用的同目录子脚本中仅有一个匹配 `exec vllm serve`，报告标注「推断」，以父 Shell 初始环境和可识别的静态导出为参照。不能据此证明分支执行或还原所有动态赋值。
- Linux 下直接运行 `bash serve.sh` 后由 `exec vllm serve` 替换时，工具在服务工作目录内最多检查 32 个当前用户所有、组和其他用户不可写的 Shell 脚本（目录最多 512 项）。唯一匹配实际命令参数和静态导出值时标为推断。仅记录可识别声明及进程值，不能还原启动前状态，未确认的 `unset` 不进入复制命令。若有多个候选或只看到上层交互 Shell 且无法匹配，报告单列「父 Shell 环境差异」，其中也可能有终端中预先设置的变量。无法匹配且没有可读父 Shell 时，保留常规环境快照和已有基线。
- 变量可能随服务元数据传给压测端。用 `BMV_ENV_SKIP` 排除私有变量。脚本正文仍需单独开启采集。

### 环境基线与脚本快照

在启动服务或压测的同一个 Shell 里导出自定义变量。P、D 和压测客户端各自读取进程环境。默认采集 `DSV41_` 前缀以及 `IR_AB_DIR`、`MMC_LOCAL_CONFIG_PATH`、`CPU_AFFINITY_CONF`、`PYTHONHASHSEED` 等调优项。其他变量可按名称或前缀追加，排除规则优先。

```bash
export BMV_ENV_EXTRA="MYTEAM_,CUSTOM_MODE"
export BMV_ENV_SKIP="MYTEAM_PRIVATE_"
export MYTEAM_TILE_SIZE=128 CUSTOM_MODE=fast
```

未导出的 Shell 局部变量对进程不可见。已启动的服务需要在新环境中重新启动才能获取新变量。旧 ZIP 如果保留了基线和增量，可以重新生成 HTML 恢复其中的环境变量。

自动采集启用时，安装脚本通过 `bvd status` 建立基线，也可手动运行 `bvd env baseline`。基线仅在本地保存，文件权限为 0600。服务入口的快照与基线对比，优先展示差异，脚本推断仅补充声明和行号。即使 `exec` 替换了 Shell 且脚本无法读取，也能识别自定义变量的新增、修改和删除。同值重复设置无法从差异判断。差异也可能来自终端设置或激活环境。敏感值脱敏后无法判断同名密钥是否轮换。基线和服务使用同一数据目录。归档用 `env_baseline_id` 和 `env_delta` 记录新增、修改和删除；没有基线时保留可采集的环境快照。需要重建时执行 `bvd env baseline --reset`，旧基线保留供历史记录引用。

每份脚本快照最多包含 8 个文件，每个文件最多 64 KiB。自动采集只会按服务运行 ID 关联同一数据目录下可见的服务快照。跨机器能读到元数据，不代表脚本正文也会传回客户端。外部采集会在启动初期观察入口与子进程，极短任务或长时间预热后才启动的进程可能错过观察窗口。

**分享前请检查 HTML 和 ZIP。** 快照可能包含内部地址、路径和脚本内容。脱敏规则无法识别所有秘密信息。若无需插件自动启用开发模式，启动服务前设置 `BMV_SERVER_DEV_MODE=0`，并检查运行环境是否已自行设置 `VLLM_SERVER_DEV_MODE`。

## 命令行

0.6.13 使用本地归档，已移除 `login`、`upload` 和 `import-bundle`。跨机器传递结果请使用单轮 ZIP。

| 任务 | 命令 |
| --- | --- |
| 确认环境 | `bvd --version`、`bvd status` |
| 查看运行和添加备注 | `bvd list -n 10`、`bvd note RUN_ID "调整并发上限"` |
| 添加或移除已有标签 | `bvd tag RUN_ID baseline`、`bvd tag RUN_ID -- -baseline` |
| 导出与重建 | `bvd export RUN_ID -o run.zip`、`bvd pd-report run.zip -o report.html` |
| 查看外部采集选项 | `bvd capture --help` |
| 查看或修改配置 | `bvd config`、`bvd config stale_hours 12` |
| 暂停或恢复自动捕获 | `bvd disable`、`bvd enable` |
| 回收中断标记 | `bvd reconcile`，只回收遗留状态，无法恢复未写出的结果 |

## 排查问题

| 现象 | 优先检查 |
| --- | --- |
| 安装后没有 HTML | 在压测端运行 `bvd status`，检查目录和捕获开关。确认 `bvd` 和 `vllm` 使用同一 Python 环境，进程正常退出且写出了结果。必要时启动前设置 `BMV_DEBUG=1` |
| 有 HTML，列表中找不到这轮 | 查看报告是否标有“客户端结果”。核对各实例是否已重启、元数据是否就绪、令牌是否一致，以及代理发现的成员是否完整 |
| 只有一个端或角色不对 | 检查是否残留上一轮的 `VLLM_PERF_PD_ENDPOINTS`。核对 P、D 的实例 URL、实际角色和显式采样配置 |
| HTTP 返回成功但采样报错 | 确认目标的 `/metrics` 返回相应指标文本，检查超时、代理、响应大小和采样错误。可用独立采样先验证单个目标 |
| 没有 DP 曲线或命中率 | 检查是否有连续有效样本、引擎标签和对应计数器。分母为零时比例无定义，不能按 0% 解读 |
| `bvd capture` 启动失败 | 确认 P、D 两个地址都已传入，`--result` 对应文件尚不存在，采样未被禁用，原命令放在 `--` 之后 |
| 导出或重建失败 | 确认运行 ID、单轮 ZIP、引用的时序文件、归档格式和输出路径。重新生成时请换新文件名 |

## 从源码构建

在仓库根目录执行。构建工具和测试不属于 BenchVision 的运行时依赖。

```bash
python -m pip install build
python -m build
python -m unittest discover -s tests
```

安装 `dist/` 下的 wheel，确认根目录中包含 `benchvision_dump_hook.pth`。Python 启动时通过它识别服务和压测进程。普通 Python 进程只做入口识别，不加载完整采集模块。

[返回首页](../README.md) · [版本记录](https://github.com/coder-fny/benchvision-dump/releases)
