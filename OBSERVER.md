# BenchVision 离线报告

## 安装

压测端需要 Python 3.10+、Node.js 18+ 和支持 --save-result、--save-detailed、--result-filename 的 vllm bench serve。解压后在压测环境执行以下命令。使用随包原版 Observer 0.3.5。若装过 0.3.5+offline.1，显式安装下列 wheel 会切回原版。

```bash
python -m pip install --no-index ./benchvision_dump-0.6.4+observer.5-py3-none-any.whl ./vllm_bench_observer-0.3.5-py3-none-any.whl
vllm-bench-observer doctor
```

## 默认使用

在安装上述 wheel 的环境中，照常执行 `vllm bench serve`。无需设置采集变量、导出 assets 或修改 vLLM 源码。终端会打印报告的绝对路径。升级时若之前设置了 `BMV_OBSERVER_CONFIG`，执行 `unset BMV_OBSERVER_CONFIG` 可恢复自动发现。

- 地址取自 `--base-url` 或 `--host` 和 `--port`，缺省为 `http://127.0.0.1:8000`。单个端点在报告中使用 D 栏，Engine 编号直接读取 `/metrics`。
- 仅对可信服务使用自动发现。P/D 路由可以通过 `/healthcheck` 与空实例列表的 `/instances/add` 查询返回成员，或由 `/_perf_meta` 返回带角色、主机和端口的实例列表。设置了 `VLLM_PERF_PD_ENDPOINTS` 时优先使用指定地址，按元数据确认角色。
- 默认每秒一次，最长两小时，自动发现最多 32 个目标。自动模式不执行进程身份命令。需要进程连续性证明的速率可能缺失。独立指标端口、日志和身份脚本请用手动配置。
- 缺少 Node.js 或 Observer、路由无法提供完整成员、任一目标缺少必要指标、预检或渲染失败时，保留客户端 HTML 并说明原因。需要本轮有效的 vLLM 结果和可写目录。没有结果时不会复用历史数据。
- 设置 `BMV_OBSERVER_ENABLE=0` 关闭报告，保留 BVD 归档。设置 `BMV_DISABLE=1` 关闭插件。以上开关只读取环境变量。

## 可选的手动配置

仅当示例中的进程身份命令需要脚本时，执行一次 `vllm-bench-observer assets ./observer-assets`，目标目录应尚不存在。

编辑 observer-config.json。示例假设一台 Linux 主机可访问 prefill 和 decode 容器及相应 /proc。为每个实例配置实际 /metrics URL、唯一 target_id、角色、engine_ids 和 identity_command。该命令会执行，仅使用可信配置。相对路径以压测工作目录为准。远程服务需要在对应主机执行身份脚本，例如通过已有 SSH 连接。

如果无法读取服务进程，可移除 identity_command 并将 requirements.identity.required 设置为 false。此时进程连续性和依赖该证明的速率会缺失。基础指标 Running、Waiting 和 KV Cache 仍为必需。duration_ms 是包含启动、预热及收尾的上限。P/D 完成 QPS 需要至少 10 秒有效计数和进程证明，Mooncake 传输耗时还需要 D 侧 worker 日志，详见 observer-assets/scripts/capture-kit/capture/config.example.json。

在同一个终端设置以下变量，再执行平时的 vllm bench serve 命令。第二行仅在 BVD 无法自动发现 P/D 服务时需要，地址须与采集配置指向相同实例。避免让内网地址经过 HTTP 代理。

```bash
export BMV_OBSERVER_CONFIG="$PWD/observer-config.json"
export VLLM_PERF_PD_ENDPOINTS="http://127.0.0.1:8000,http://127.0.0.1:8001"
```

不要同时传 --observer 或 --observer-config，否则 BVD 会让原生 Observer 接管。未指定文件名时自动分配本轮唯一文件名。自定义 --result-filename 时并发运行请使用不同文件。关闭 BMV_AUTO_SAVE 时需显式传 --save-result。取消手动配置可执行 unset BMV_OBSERVER_CONFIG。

## 输出

打开 benchmark-output/<运行 ID>/report/report.html，复制这个单文件即可离线查看。动态曲线覆盖整个客户端进程采集窗口，包含启动、预热和收尾。客户端吞吐和延迟使用 vLLM 自己测得的结果。配置中的采集目标和 BVD 发现的服务实例分组列出，未按顺序推断对应关系。分享前检查模型路径、实例标识等信息。原始目录可能包含请求内容、启动参数和本地环境信息，请妥善保管。

BVD 原有 JSON 归档条件不变。满足条件时，BMV_HOME/runs 下的记录与报告使用同一 ID。若 /_perf_meta 缺失，仍会尝试生成报告并标注未满足归档条件。没有新增上传操作。预检失败时查看标准错误及 collector.log。报告失败查看 report-build.log，原版渲染要求至少两个真实采样槽且每个展示输入文件不超过 32 MiB。

sample.html 来自本地模拟端点。源码中可用已安装两个 wheel 的 Python 运行 python examples/smoke_observer.py 复验。
