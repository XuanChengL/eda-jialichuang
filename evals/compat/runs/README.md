# `evals/compat/runs/`

仅保存由 `evals/compat/evaluate.py --write-run` 生成的**真实**模型 attempt 记录（`eprj3-signoff/compat-run@1`）。文件名 `<provider>-<model>-<UTC时间>.json`。

- 当前目录没有任何正式记录（0 家厂商完成正式 attempt）。
- 不得手写、补造或用本地夹具记录冒充真实厂商运行。
- 基础设施失败（超时/限流/网络）允许重试并在 `meta.retry_reason` 记原因；语义失败不重跑。