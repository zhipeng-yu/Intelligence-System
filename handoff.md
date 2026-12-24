# 乐读内部资料库运维交接

## 正式环境

2026-12-24 [正式站](https://ledu-school-archive.pages.dev/) Pages `99fe1f67` 和处理器均为 `558c856`。沿用 D1 的 25 项迁移和 17 条有效教师额度。回退基线为 Pages `2a34b461` 和处理器 `ff7b6fa`。[验收和限制](artifacts/workbench-host/report.md)。

## 运行

遵守[工作台架构硬性规则](AGENTS.md)。登录的 Windows 用户需有 Conda base、pywin32、PyMuPDF、Pillow、defusedxml 和已登录的官方 Codex。网页校验账号归属，处理器用独立的 `WORKBENCH_WORKER_KEY` 主动领取 D1 任务，按租约交付到 R2。目录不隔离本机权限。勿在桌面续写工作台线程，勿记录凭据或手机号。

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\558c856"
.\automation\start-workbench.ps1 -Status
```

- 立即启动用 `-NativeCurrentLogin`，登录自启用 `-Install -NativeCurrentLogin`，停机用 `-Stop`。无参数是旧 Desktop，`--native` 是旧 LPAC。升级 CLI 先验证空线程和固定回包。
- 每 5 秒心跳，失联 20 秒停收。租约 90 秒，每 20 秒续租，75 秒未确认自行停止。静默约 60 秒探测，约 60 秒仍无响应则中断。追问占一个名额。按账号和聊天保存工作目录，每轮更新 `in`。可复用的 App Server 卸载线程后空闲保留 180 秒。
- 轮内文字和停止分别走 `turn/steer`、`turn/interrupt`。先查原聊天的回执，结果不明勿重派。工具摘要不含命令参数和原始输出。浏览器仅展示任务主动写出的 `browser-preview.png`。项目说明在领取时读取。
- 推送与发布分别授权。切换前、旧版停机后、新版启动前检查排队、运行和 `workbench_token_holds` 均为零。从核准提交提取 `index.html`、`workbench-katex-0.19.1.min.js`、`_routes.json` 和 Functions，保留绑定。旧目录 `-Uninstall` 后从新目录安装并启动。核对唯一进程、自启、连续心跳、在线、非演示、8 路和 9 模型。保留上一版 Pages、处理器、数据和工作目录用于回退。

## 积分

[九模型倍率](functions/api/workbench/_pricing.js)以 GPT-6.2 Sol 1× 为基准。按提交时间分周，北京时间周一零点重置。低、中、高档分别为 1,000 万、3,500 万、1 亿点。提交和领取检查余额，不预扣。按官方各线程新增 Token 分模型计量，含子任务。进度与续租上报累计值，按任务去重。失败、删聊和调额保留已报用量。并发可超额，回报不全需核对。

`weekly_tokens` 存整点，`point_rate` 和 `point_units` 使用百分之一点。倍率取[标准费率](https://help.openai.com/en/articles/11481834-chatgpt-rate-card-for-enterprise-and-edu-credit-based-pricing)普通输入、缓存输入、输出相对基准的中位数。

## 待办

- 网络资料工作器保持停机，每分钟任务禁用。上次扫码出现 461/471。先由人工确认官方网页版登录，再验证两名用户独立扫码、核验和检索。通过后再恢复每分钟任务。遇到安全验证或拒绝立即停机，不复用旧共享会话。
- 教学诊断与辅助批改使用火山方舟。诊断的因果判断和验证标准需教师复核。正式站登录后的批改识图仍待验证，作业和点评不得入库。
