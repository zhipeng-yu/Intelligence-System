# 乐读内部资料库运维交接

2026-12-31 [正式站](https://ledu-school-archive.pages.dev/) Pages `c7b68d4f`，网页和 Functions `469ba2b`，D1 至 `0040`（37 项）。处理器 `233152e`，本机更新[启动脚本](automation/start-workbench.ps1)和[无窗口入口](automation/workbench_launcher.py)。[验收](artifacts/workbench-host/report.md)

[性能与上线验收](artifacts/workbench-host/performance-604bb33.md) · [原生能力验收](artifacts/workbench-host/native-audit-20261225.md)

本地待发布的流式与续聊优化无需迁移。处理器按已确认版本追加正文，失配重传快照。原生续聊使用本轮输入和文件清单，冷恢复按租约分页读取完整历史。新旧端兼容，先更新 Pages 再换处理器。

[0040](migrations/0040_site_admins.sql) 先迁移再发 Pages。[全站管理员](readme.md#账号与管理员)按账号 ID 授权，各用独立链接。无记录沿用原账号与密钥，空摘要表示已撤权。重置后用新链接。回退保留角色表和鉴权逻辑。

[0039](migrations/0039_workbench_followups.sql) 待发队列按账号、聊天隔离，固定提交周、模型、强度、倍率和版本。空闲时队首及附件转入任务表，停止或失败暂停。回退保留表和触发器。

回退保留 `0038` 过程图及 R2 引用、`0037` 版本快照、`0033`、`0034` 表列及分段读取、`0036` 额度视图、触发器、接口、20 亿点续租支持和 `GRADING_PROVIDER=ark`。原低、中档已合并，无法仅凭现有额度区分。

## 运行

遵守[硬性规则](AGENTS.md)。需 Windows 登录会话、Conda base、pywin32、PyMuPDF、Pillow、defusedxml 及已登录的官方 Codex。成品存 R2。勿在桌面续写工作台线程或记录凭据、手机号。

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\233152e"
.\automation\start-workbench.ps1 -Status
```

- 默认启动和自启均用 `NativeCurrentLogin`，异常不回退。升级 Codex 先验空线程、固定回包及文件交付。
- `-Install` 安装登录快捷方式和当前用户计划任务，均用 `pythonw.exe`。每分钟检查守护进程，正常时不启动 PowerShell。异常退出后无窗口恢复。`-Stop` 暂停至手动启动或下次登录，`-Uninstall` 移除两个入口。
- 离线先查上方状态，确认 `SupervisorRunning`、`RecoveryEnabled` 均为真，再查 D1 的 `ready`、`seen_ms`。进程存在不代表已能接单。
- `turn/start.additionalContext={}` 清空应用附加指令，省略会沿用旧值。旧线程及分支可能含历史指令。教师项目说明随原文传入。
- 心跳 5 秒，失联 20 秒停收。租约 90 秒，每 20 秒续租，75 秒未确认即停。静默 60 秒探测，再等 60 秒无响应即中断。追问占一席。卸载线程后 App Server 空闲复用 180 秒。
- `turn/steer` 追加，`turn/interrupt` 停止。回执不明查原聊天，勿重派。按账号、聊天分目录，每轮更新 `in`。确认停止后原生末轮失配，或切点缺失但已核实分支副本时，用该聊天的 `in/000000.txt` 和附件新建官方线程，不接入异常线程。
- `activity` 记录公开事件、命令及输出，凭据脱敏，不传内部推理。浏览器快照用 `browser-preview.png`。模型与强度取自 `status.catalog`，失效须重选。
- 本机 Office 按心跳生成原版页，按版本缓存，失败切内容模式。网页用 PDF.js 按需绘页。预览改动用[合成账号和固定回包](tests/workbench_bench/file_preview.mjs)验收。
- 同账号分支、排队、复用共享不可变原件，独立 ID，末次删除才清理。按租约核对历史文件，验摘要和校验器版本，失配并行重取重验。过程图单独授权，旧事件不补图。
- 阶段耗时见 `%LOCALAPPDATA%\LeduWorkbench\worker-events.log`（仅阶段和数值，轮换一份）。仅交付文本有变时，`activity.original` 存公开原文。
- 首字慢先查 WebSocket。App Server 沿用显式 `HTTPS_PROXY` 或 `ALL_PROXY`，否则继承 Windows 已启用的本机 HTTPS 代理。勿硬编码端口。

## 切换

1. 排队（含 `0039` 的 `workbench_followups`）、运行、待结算（`workbench_token_holds`）须清零。Pages 用核准提交的 Functions 和 `.assetsignore` 所列文件及路由，核对包内绑定。PDF.js 6.5.438 脚本及许可来自 npm `pdfjs-dist`。
2. 仅改网页不停机。换处理器趁心跳刚更新，条件确认三项清零并置 `workbench_service.ready=0`。复核暂停和清零后立即停机，心跳可能恢复接单。
3. 停机后、启动前复核三项。有新任务先恢复原服务核对，勿自动重派。旧目录 `-Uninstall`，新目录安装启动。核对唯一正式进程、自启、连续心跳、在线、非演示、8 路和 9 模型。保留旧版、数据和工作目录。

## 积分

[九模型倍率](functions/api/workbench/_pricing.js)以 GPT-6.2 Sol 1× 为基准，取[标准费率](https://help.openai.com/en/articles/11481834-chatgpt-rate-card-for-enterprise-and-edu-credit-based-pricing)普通输入、缓存输入、输出相对基准的中位数。`weekly_tokens` 存整点，`point_rate` 和 `point_units` 用百分之一点。

[每周额度](readme.md#每周额度)按提交周核算，提交和领取时查余额，不预扣。原低、中档并入 Plus，高档转 Pro，原 8 亿点改称 Max。暂停和自定义额度不参与自助升级。

[0036](migrations/0036_workbench_quota_upgrade.sql) 按已结算及在途用量判断是否超过 80%。每人一条申请，满 12 小时由心跳处理，查额度时补处理。改档清除申请。Plus、Pro 永久升一级，Max 临时升 Ultra，仅限生效周。

按官方各线程新增 Token 分模型计量，含子任务。进度、续租报累计值，按任务去重。失败、删聊、调额保留已报用量。并发可超额，回报不全须核对。

## 待办

- 网络资料工作器及每分钟任务已停。扫码报 461/471。人工确认官方网页版登录，再验两人独立扫码、核验和检索，通过后恢复定时任务。遇安全验证或拒绝立即停机，不复用旧共享会话。
- 教学诊断与辅助批改用火山方舟。教师复核诊断因果和验证标准。正式站登录后批改识图待验，作业和点评不得入库。
