# BenchVision · EPLB 专家负载均衡度

使用 Python 3.10+、Node.js 18+ 和随包的两个 wheel。在压测环境进入解压目录，首次安装或从旧版升级后重新运行压测。服务端已有可用的 BVD 元数据接口时，采集端升级无需重启服务。

```bash
python -m pip install --no-index ./benchvision_dump-0.6.4+observer.3-py3-none-any.whl ./vllm_bench_observer-0.3.5-py3-none-any.whl
vllm-bench-observer doctor
python examples/smoke_observer.py
```

自检生成 sample.html，包含模拟的 P 端日志和 D 端指标。真实压测用下列两种来源之一，也可以同时使用。报告按来源分开，不重复求平均。

## 方式 A　服务已暴露 Prometheus 指标

在压测端检查目标端口。

```bash
curl -fsS http://127.0.0.1:8000/metrics | grep 'eplb:expert_hotness:'
```

只要 Observer 配置的目标在同一 /metrics 下返回下列 Gauge，就随常规指标一起采集，无需额外请求。端口必须同时满足 Observer 对 Running、Waiting、KV Cache 的预检要求。Ascend 的 ms-service-metric 导出端口不一定等于 vLLM 端口。此版本不会自动发现单独的指标端口。

- current_mean、current_max 分别是当前逐层峰均比的均值与最大值。
- update_mean、update_max 为同一热度在新部署方案下的估算。不能据此认定调整生效。
- imbalance 按 rank、phase、layer 展示。phase 支持 current 和 update。层均衡度为该层峰均比的倒数。最大层峰均比越接近 1 越好。只拿到汇总指标时，无法提供具体层号。

## 方式 B　用 Worker 日志

先确认服务已记录 EPLB 信息。Ascend MRv1 搜索 Expert hotness imbalance，vLLM 或支持该功能的 MRv2 搜索 EPLB step 和 balancedness。服务端需要启用相应 MoE/EPLB 功能，部分版本还需在原有 EPLB 配置中打开 log_balancedness。统计可能包含设备同步开销，请记录开关并保持对比组一致。BVD 不修改服务启动参数。

```bash
grep -E 'Expert hotness imbalance|EPLB step:.*balancedness=' /实际路径/worker.log | tail -3
cp -n examples/observer-eplb.json my-observer.json
```

在 my-observer.json 中修改 capture.targets 的地址和 engine_ids，再把 capture.eplb_logs 的 path 改为压测机能读取的持续追加日志。推荐每个目标提供一个对应 EP 组的 rank 0 日志。跨机器时用共享路径，避免把同一个混合日志同时归给多个实例。单实例示例的 D 代表整机。P/D 分离时，将下列字段合并到原配置的 capture 对象，target_id 与 targets 一致。

```json
{
  "eplb_logs": [
    {"target_id": "P0", "path": "/mnt/shared/p0-worker.log"},
    {"target_id": "D0", "path": "/mnt/shared/d0-worker.log"}
  ]
}
```

仅解析采集器就绪至客户端退出时新增的日志，不会把旧事件带进本轮。日志轮转、截断或不可读会在报告里提示。vLLM 的 balancedness 为逐层 Rank 平均 token 负载之和除以逐层 Rank 最大负载之和，越接近 100% 越好。零负载跳过。多模型分别展示。日志横轴用事件序号，不能直接当成秒数。

## 运行和查看

```bash
export BMV_OBSERVER_CONFIG="$PWD/my-observer.json"
```

在同一终端执行原有的 vllm bench serve 命令，不要再传 --observer 或 --observer-config。方式 A 可以直接复制 examples/observer-single.json 为 my-observer.json，再调整指标地址。基础配置不核验 PID，需核验连续性时见 OBSERVER.md。

- 打开输出目录下的 report/report.html，在「服务端专项指标」中找到「EPLB · 专家负载均衡度」。选择数据源，点击定位按钮或拖动滑块查看各层。没有有效数据且未配置日志、没有警告时，报告保持原样。
- report/eplb.json 保存结构化指标，eplb-log.json 保存本轮解析出的日志事件。抓取点是 Gauge 快照数，不等于均衡策略实际执行次数。
- 没有报告值时，先核对服务是否为 MoE、是否开启 EPLB、采集窗口内是否发生一次统计，以及日志权限或指标名称。历史 HTML 未嵌入 EPLB 时无法反推出专家负载。
