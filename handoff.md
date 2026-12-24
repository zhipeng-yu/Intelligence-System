# 乐读内部资料库运维交接

## 正式环境

2026-12-24 [正式站](https://ledu-school-archive.pages.dev/)与本机处理器使用 `fc68fd0`。Pages `6fefd012` 只更新工作台音视频附件接口，首页内容不变。D1 保持 24 项迁移（0001～0022、0024、0026）。17 条教师额度仍启用，未重新开通。匿名请求状态、聊天、领取接口均为 401。

工作台按网站账号校验会话和文件归属。处理器使用独立的 `WORKBENCH_WORKER_KEY`，主动领取 Cloudflare D1 队列任务，按租约回传进度、追问、用量和成品，附件存入 R2。工作台之外的模块仍按原管理员权限和独立认证运行。

### 本机执行权限

`NativeCurrentLogin` 通过官方 Codex App Server 的 `local` 环境执行，使用当前 Windows 登录用户、`dangerFullAccess` 和 `approvalPolicy=never`。任务可读写该用户能访问的文件，使用软件、网络、Skills 和已授权工具。工作目录及网页归属不能隔离宿主机权限。请勿在桌面端续写工作台线程，勿将手机号、凭据或会话写入日志和仓库。

正式链路不依赖 LPAC、专用 curl、代理桥或四项技能目录。独立账号旧模式 `--native` 仍使用原隔离路径。升级 CLI 后先做空线程和固定回包验收。环境需 Windows 登录会话、Conda base、pywin32、PyMuPDF、Pillow、defusedxml 及已登录的官方 Codex。详见[本机验收记录](artifacts/workbench-host/report.md)。

### 运行与回退

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\fc68fd0"
.\automation\start-workbench.ps1 -Status
```

- 登录自启用 `-Install -NativeCurrentLogin`，立即启动用 `-NativeCurrentLogin`，临时停机用 `-Stop`。无参数仍是旧 Desktop 模式。核对自启、唯一正式进程、连续心跳、`ready=1`、`demo=0`、`parallel=8` 和 9 个模型。
- 发布与推送分开授权。切换前确认 queued、running 和 workbench_token_holds 均为零。旧目录停机后复核，再卸载旧自启并从新发布目录安装和启动。Pages 仅从核准提交提取首页、路由与 Functions，保留绑定。回退基线为 Pages `3b2b6057`、处理器 `f144495`，保留 0026 和已有数据。旧版无法处理新版音视频附件。
- 每 5 秒心跳，失联 20 秒停收。租约 90 秒，每 20 秒续租，75 秒未获确认自行停止。静默约 60 秒探测官方环境，再约 60 秒无响应中断。追问占用一个名额，可在暂停接单时回答。结果不明先查原聊天，不重派已开始推理的请求。

### 积分

[九模型倍率](functions/api/workbench/_pricing.js)以 GPT-6.2 Sol 1× 为基准。按提交时间分周，北京时间周一零点重置。低、中、高档分别为 1,000 万、3,500 万、1 亿点。提交和领取检查余额，不预扣。按官方各线程累计 Token 差值分模型计量，含子任务，进度与续租上报累计值，按任务去重结算。失败、删聊和调额保留已报用量。并发可超额，回报不全需核对。

`weekly_tokens` 存整点，`point_rate` 和 `point_units` 使用百分之一点。倍率取[标准费率](https://help.openai.com/en/articles/11481834-chatgpt-rate-card-for-enterprise-and-edu-credit-based-pricing)普通输入、缓存输入、输出相对基准的中位数。

## 待办

- 网络资料工作器保持停机，每分钟任务禁用。上次扫码出现 461/471。先由人工确认官方网页版登录，再验证两名用户独立扫码、核验和检索。通过后再恢复每分钟任务。遇到安全验证或拒绝立即停机，不复用旧共享会话。
- 教学诊断与辅助批改使用火山方舟。诊断的因果判断和验证标准需教师复核。正式站登录后的批改识图仍待验证，作业和点评不得入库。
