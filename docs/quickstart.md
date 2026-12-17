# BenchVision 新手指南

用一次 `vllm bench serve` 生成一份可以离线打开的 HTML 压测报告。报告里可以查模型配置、首字延迟、吞吐量，还能看到压测过程中运行请求数和 KV Cache 占用的变化。

> **安装后直接压测。** 在运行 `vllm bench serve` 的环境中安装第 2 节的通用 wheel，按原命令压测。默认自动识别地址和拓扑，正常退出后打开 `./benchmark-output/<运行 ID>/report/report.html`。报告只保存在本地。

## 1. 选一条适合你的路线

| 你手头有什么 | 从哪里开始 | 成功标志 |
| --- | --- | --- |
| 只拿到一份报告 | 直接双击 `report.html`，看第 6 节 | 浏览器能切换指标 |
| 有 Linux 或 Apple 芯片 Mac，没有推理卡 | 做第 2 节的模拟验证 | 生成 `sample.html` |
| 已有 vLLM 推理服务 | 在压测环境安装后，从第 3 节开始 | 生成带本轮 ID 的 `report.html` |
| 需要完整的服务端启动配置 | 服务端也安装 BVD，再按原项目脚本启动 | `/_perf_meta` 返回 `ready=True` |

本文使用 BenchVision Dump（简称 BVD）0.6.5。插件采集与生成报告仅使用 Python 标准库。真实压测需要可用的 vLLM 服务和本地分词器。示例采用单实例、单 Engine，TP8 指八卡共同服务一个实例。

## 2. 安装并先跑通一个样例

进入存放 `benchvision_dump-0.6.5-py3-none-any.whl` 的目录。Linux 和 macOS 上的 ARM64、x86_64 都使用同一个文件。插件支持 Python 3.9+，具体压测环境还需满足 vLLM 的版本要求。

**压测端**是运行 `vllm bench serve` 的地方。先激活平时用来压测的 Python 环境。只想看模拟结果时，可以用单独的 Python 虚拟环境，无需安装 vLLM。

```bash
python --version
python -m pip install --no-index --find-links . --upgrade "benchvision-dump==0.6.5"
python -m benchvision_dump.cli doctor
```

确认检查输出显示当前环境的 Python 路径、BenchVision 0.6.5 和检查通过提示。无需安装 Node.js 或独立 Observer。旧版手动配置中的 `node` 字段会被忽略。

**可选的安装自检**需要仓库的 `examples` 目录和 `observer-config.json`。在仓库根目录运行下列命令，可用模拟端点生成 `sample.html`。

```bash
python examples/smoke_observer.py
```

## 3. 确认服务端已经就绪

**服务端**是运行 `vllm serve` 的地方。单机时可用两个终端，一个跑服务，一个跑压测。如果需要服务端静态配置，在服务端的 vLLM 环境安装下面这个包，随后按项目原有脚本启动服务。两端共用同一 Python 环境时，跳过重复安装。

```bash
python -m pip install --no-index --find-links . --upgrade "benchvision-dump==0.6.5"
```

已运行的服务不会自动加载新装的插件。可以先看已有指标，在允许重启时再加载 BVD。服务端的 `/_perf_meta` 包含环境与配置，请仅向受信任的压测端开放。

**回到压测端**，在压测终端执行下面的检查。同一容器使用 `127.0.0.1`。不同容器请改成压测端可达的服务地址。`BASE_URL` 末尾不加 `/v1`。

```bash
export BASE_URL=http://127.0.0.1:8000
curl -sS -o /dev/null -w '健康检查 HTTP %{http_code}\n' "$BASE_URL/health"
curl -fsS "$BASE_URL/v1/models" | python -c 'import json,sys; print([m["id"] for m in json.load(sys.stdin)["data"]])'
curl -fsS "$BASE_URL/metrics" | grep -E '^vllm:(num_requests_running|num_requests_waiting|kv_cache_usage_perc)\{'
curl -fsS "$BASE_URL/_perf_meta" | python -c 'import json,sys; m=json.load(sys.stdin); print("ready=",m.get("ready"),"TP=",m.get("tensor_parallel_size"))'
```

- 健康检查应为 200。记下模型列表中的服务名，如 `qwen3-vl-32b`。
- 指标应包含运行数、等待数和 KV Cache 使用率。插件会自动读取 `engine="0"` 里的编号。空闲时数值为 0 很正常。
- `/_perf_meta` 返回 404 时，仍可尝试采集客户端结果和动态指标。服务端配置可能不完整，BVD 也可能跳过 JSON 归档。若服务需要鉴权，请沿用项目已有的认证方式。

## 4. 默认自动发现，可直接跳到第 5 节

插件从原命令的 `--base-url` 或 `--host`、`--port` 取得地址。在可信的 P/D 服务中，路由或元数据接口需要提供实例角色和可访问的地址。每个实例的 `/metrics` 需要提供带 Engine 编号的运行数、等待数和 KV 使用率。路由成员不完整或指标无法读取时，插件会生成客户端报告，说明缺少哪些数据。

旧版手动配置继续生效。若要切回自动发现，在压测终端执行 `unset BMV_OBSERVER_CONFIG`。如果之前专门指定了 P/D 实例地址，也可取消 `VLLM_PERF_PD_ENDPOINTS`。

### 可选的手动配置

需要自定义输出目录、采样间隔、独立指标地址或身份命令时，先复制一份单实例配置。

```bash
cp -n examples/observer-single.json my-observer.json
export BMV_OBSERVER_CONFIG="$PWD/my-observer.json"
```

用文本编辑器打开 `my-observer.json`，按下表核对。与默认值一致时无需修改。

| 配置项 | 默认值 | 什么时候要改 |
| --- | --- | --- |
| `url` | `http://127.0.0.1:8000/metrics` | 服务不在本机 8000 端口时，填第 3 节能访问的完整指标地址 |
| `engine_ids` | `["0"]` | 按指标中的实际编号填写，如 `["0","1"]`。不能按卡数推断 |
| `output_dir` | `./benchmark-output` | 相对路径从运行压测时的目录算起。固定存放位置可写绝对路径 |
| `interval_ms` | `1000` | 每秒采一次。修改后要保证 `timeout_ms` 不大于它 |
| `duration_ms` | `7200000` | 上限两小时，需覆盖启动、预热、正式测量和收尾 |

```bash
python -m json.tool "$BMV_OBSERVER_CONFIG" > /dev/null && echo "配置 JSON 格式正确"
```

这条命令只检查语法，端点连通性在实际运行时检查。单实例模板把整机放在报告的 `D` 栏。它默认不验证进程身份，因此无需填写 PID，部分速率可能显示未核验。需要核验时见第 8 节。

## 5. 跑第一轮真实压测

已有可用的 `vllm bench serve` 命令时，直接在压测环境运行即可。**不要再追加 `--observer` 或 `--observer-config`**，否则 BVD 会跳过自己的采集器。也无需执行 `vllm-bench-observer install`。

没有现成命令时，可用下面的短测。先把 `MODEL` 改成第 3 节查到的服务名，把 `TOKENIZER` 改为压测端实际能读取的模型或分词器目录。请在允许压测的测试服务上执行。

```bash
export MODEL=qwen3-vl-32b
export TOKENIZER=/home/admin/model
vllm bench serve --backend vllm --base-url "$BASE_URL" \
  --model "$MODEL" --tokenizer "$TOKENIZER" \
  --dataset-name random --random-input-len 512 --random-output-len 128 \
  --num-prompts 4 --max-concurrency 2 --ignore-eos \
  --percentile-metrics ttft,tpot,itl,e2el --metric-percentiles 50,90,99
```

启动时看第一行，压测进程退出后看第二行。每次运行的 ID 都不同。

```text
[bvd observer] 采集中 …/benchmark-output/<运行 ID>
[bvd observer] 报告 …/benchmark-output/<运行 ID>/report/report.html
```

只看到压测成功并不能确认采集成功。若没有第二行，先看第 7 节。使用默认输出目录时，可以这样列出报告。

```bash
find ./benchmark-output -name report.html -print
```

**从 iTask 下载报告**时，在本地电脑终端运行下面的命令。把任务名和路径换成自己的，路径使用上面第二行打印的绝对路径。

```bash
itask cp "你的任务名:/远端完整路径/report/report.html" ./qwen-report.html
```

## 6. 打开报告，先看这四处

点击标题旁的 **复制全部指标**，可同时复制顶部指标的分组文本和富文本表格。纯文本粘贴按部署、负载、长度、执行结果、吞吐量、延迟和缓存分组。支持 HTML 粘贴的表格软件可保留分组底色，并将平均延迟、P50、P99 分列。实际采用的格式由浏览器和目标软件决定。浏览器限制自动复制时，按页面提示手动复制。复制范围不含下方静态参数、原始请求或图表。

在 **静态参数与采集质量** 旁点击 **复制全部参数**，可复制采集状态和各组参数，支持分组文本和两列表格。搜索和折叠不影响复制范围。P、D 启动脚本请在对应服务端分组内单独复制。

顶部蓝色的「输入指标」汇总部署形态、并行策略、负载配置和实测长度。单实例单独标识，P/D 分离时按角色列出策略。实例数和 Engine 数分别统计。同角色存在多种策略时显示「混合配置」，可展开下方静态参数查看各实例。

长度以客户端逐请求的 token 数为准，配置值单独列出。变长请求显示平均值、P50、P90、P99 和范围。点击「查看长度分布」可按区间查看条数与占比。已知失败的请求和缺失值不参与统计。输入输出比取配对样本的输入总量除以输出总量，分母为零或无法配对时显示「—」。

绿色的「输出指标」汇总实测吞吐、延迟和成功率。成功率按完成数除以完成与失败总数计算。缺失数据用「—」显示。

1. **先确认数据完整。** 对照终端的运行 ID、完成数和失败数。查看“静态参数与采集质量”中的采集状态。P/D 各实例的抓取失败数和进程连续性详见本轮目录下的 `capture/analysis/coverage.json`。未采集与数值 0 含义不同。
2. **再确认压测条件。** 搜索 `tensor-parallel-size`、`max-model-len` 或 `random_input_len`。只有负载和部署条件一致，性能差异才容易解释。
3. **看用户体验。** TTFT 是等到首个输出 token 的时间，TPOT 是后续每个输出 token 平均耗时。P50 是中位数。样本少时不要用 P99 判断稳定性。
4. **看资源与吞吐。** 点击顶部「综合时序分析」，默认同时显示运行请求、等待请求和 KV Cache 占用。正式吞吐请看客户端摘要，末次定时采样可能早于最后一批请求完成。

### 查看和保留 P/D 启动脚本

展开「静态参数与采集质量」下的 **prefill** 或 **decode**，也可以直接搜索「启动脚本」。有服务端元数据或可用的进程快照时，可以复制或下载按实例还原的脚本。本轮 `report/launch-scripts/` 中也有副本，文件名的编号对应服务端分组编号。报告仅展示选定的环境变量与启动参数。脚本可能包含机器地址和模型路径，分享和执行前请核对，特别是多机部署中的节点编号、网卡和端口。

如果还需要原始脚本，可以根据脚本所在位置任选一种方式。原文件可能含密钥，只在可信机器上启用。原文件按字节保存，不执行，不嵌入 HTML，也不通过服务元数据接口发送。支持不超过 512 KiB 的普通 `.sh`、`.bash` 文件。

- **压测端能访问两侧脚本** 时，在运行压测前按本轮目标 ID 指定路径。例如 1P1D 可使用下面的命令。使用手动配置时，也可以在每个 `capture.targets[]` 中填写 `launch_script`。环境变量映射优先。副本和 SHA-256 清单位于本轮 `launch-scripts/source/`。自动发现多个同角色实例时请核对 ID 与实际目标的对应关系。

  ```bash
  export BMV_OBS_LAUNCH_SCRIPTS='{"P0":"/shared/prefill.sh","D0":"/shared/decode.sh"}'
  ```

- **脚本只在服务端可见** 时，在各自的 Bash 启动脚本里、执行 `vllm serve` 之前加入下列命令。服务端也需安装支持该功能的插件。服务就绪后，原文件保存在该服务端的 `$BMV_HOME/launch-scripts/<服务会话ID>.sh` 中，默认根目录为 `~/.benchmark_vision`。

  ```bash
  export BMV_OBS_LAUNCH_SCRIPT="$(realpath "${BASH_SOURCE[0]}")"
  ```

### 如何对照不同时间序列

- 选择「吞吐分析」「排队分析」等快捷组合，或打开「选择指标」搜索和多选。只有能关联到实际采样槽的 EPLB 才会出现在综合图中。只有事件序号的日志、未对齐的客户端时间线和整轮快照仍保留在专项区。
- 可以按角色、实例或 Engine 对比。按角色汇总时 P、D 分开统计。运行和等待请求数相加，KV Cache 占用取所选 Engine 的算术平均。EPLB 始终保留其原始实例粒度。缺测断线，单个成员缺测时不显示不完整的合计。
- 单图叠加最多使用左右两个单位。选中更多单位时自动按指标拆成多图，共用时间轴、时间窗口和游标。点击图例隐藏或恢复曲线。
- 默认只收起首尾连续空闲段，各保留两个点。可切换完整窗口，或拖动底部两端手柄缩放、拖动选区平移。点击曲线锁定时间，左右键逐点检查。「恢复默认」重置筛选和窗口。
- 服务端 QPS 使用约 10 秒滚动窗口及各目标的单调抓取时间。无法核验连续性时，吞吐分析优先展示相对采集首点的累计完成数。缺失的速率不会补零。
- 在「综合时序分析」展开「逐 Engine 采样明细」，用采样点左右按钮切换时刻。表格跟随角色、实例和 Engine 筛选，缺测显示为 —。

### 实测参考 · Qwen3-VL-32B-Instruct

A2 910B2C 八卡，TP8、DP1、BF16，最大上下文 262144。两轮都用并发 4、8 个请求、1 秒采样。下表来自实际压测，供读图参考。第 5 节短测的负载更小，不应期待相同数字。

| 场景 | 成功 | TTFT P50 | TPOT P50 | 输出吞吐 | 有效采样 |
| --- | --- | --- | --- | --- | --- |
| 4096 输入、1536 输出 | 8/8 | 989.58 ms | 15.36 ms/token | 250.00 token/s | 59/59 |
| 1024 文本加一张 448×448 图片、500 输出 | 8/8 | 393.82 ms | 14.53 ms/token | 260.87 token/s | 25/25 |

若要复现图文负载，保留前面设置的三个变量，在支持 `random-mm` 的版本上运行以下命令。每条请求带一张随机图片，此测试只衡量性能。

```bash
vllm bench serve --backend openai-chat --endpoint /v1/chat/completions \
  --base-url "$BASE_URL" --model "$MODEL" --tokenizer "$TOKENIZER" \
  --dataset-name random-mm --random-mm-base-items-per-request 1 \
  --random-mm-num-mm-items-range-ratio 0 --random-mm-bucket-config '{(448, 448, 1): 1.0}' \
  --random-input-len 1024 --random-output-len 500 --ignore-eos \
  --num-prompts 8 --max-concurrency 4 --seed 42 \
  --percentile-metrics ttft,tpot,itl,e2el --metric-percentiles 50,90,99
```

分享前检查模型路径、实例标识与错误信息。通常只需发送 `report.html`。原始目录可能包含请求内容、环境信息和启动参数，请保留在受控环境中。

## 7. 没有报告时怎么查

| 现象 | 优先检查 |
| --- | --- |
| 没有“采集中” | 在压测终端执行 `echo "$BMV_OBSERVER_ENABLE"` 和 `which python vllm`，确认报告开关没有设为 0。检查 BVD 是否装在运行 vLLM 的环境、是否被 `BMV_DISABLE` 或 `bvd disable` 关闭 |
| 只有客户端报告或预检失败 | 执行 `bvd doctor` 检查Python 环境和报告资源，再看本轮目录的 `collector.log`、`capture/preflight.json`。确认地址、Engine 编号和三项基础指标 |
| 压测成功但没有报告 | 看 `report-build.log` 和 `capture/capture-result.json`。检查目录可写、运行时间足够覆盖两次采样、是否有本轮结果文件。单个展示输入上限为 32 MiB |
| 报告有图但静态参数少 | 核对服务端是否安装并加载 BVD，检查 `/_perf_meta`。若用了基础模板，进程身份未核验是预期行为 |
| 昇腾启动报 `Failed to infer device type` | 若使用继承系统包的虚拟环境，在启动服务前确认 `VLLM_PLUGINS` 包含 `ascend`、原项目所需插件及 `benchvision_meta`。不要只保留 BVD 插件 |
| 没有 BVD 归档但有 HTML | 两者各自判断是否能输出。运行 `bvd list` 查看归档，核对服务就绪状态和启动信息 |

查询本轮采集状态时，将路径换成“采集中”后面的目录。

```bash
RUN_DIR="./benchmark-output/替换为本轮运行ID"
cat "$RUN_DIR/capture/capture-result.json"
tail -n 30 "$RUN_DIR/collector.log"
tail -n 30 "$RUN_DIR/report-build.log"
```

## 8. 日常复用和进阶配置

**下次运行**时，激活安装插件的 Python 环境，直接运行原压测命令。若引用了 `BASE_URL`、`MODEL`、`TOKENIZER`，也要在新终端重新设置。关闭自动报告用 `export BMV_OBSERVER_ENABLE=0`，恢复用 `unset BMV_OBSERVER_ENABLE`，这会保留 BVD 原有本地归档能力。

**同机核验进程身份。** 在 Linux 压测端能读取服务的 `/proc` 时，首次运行 `bvd observer-assets ./observer-assets`，再用 `ps -eo pid,ppid,args | grep -E 'vllm serve|EngineCore'` 找到对应服务的 API 进程和 EngineCore 进程。确认二者属于同一实例。将 `requirements.identity.required` 改为 `true`，并在首个目标对象中添加下面的字段，注意相邻字段之间用逗号分隔。示例路径、PID 都要替换，重启服务后请重新核对。

```json
"identity_command": [
  "python", "/绝对路径/observer-assets/scripts/capture-kit/capture/capture_identity.py",
  "--pid", "1234", "--engine-pid", "0=5678"
]
```

**手动指定 P/D 分离部署。** 路由无法返回成员地址或需要核验进程时，根目录的 `observer-config.json` 是双实例模板。先另存副本，按实际情况调整 P 和 D 的地址、Engine 列表与身份采集命令，再将 `BMV_OBSERVER_CONFIG` 指向副本。身份命令会执行，只使用可信配置。远程服务的进程信息要在服务所在主机读取。只有真实分离部署才用 P/D 专项图分析两侧差异。
