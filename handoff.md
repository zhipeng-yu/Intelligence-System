# 乐读内部资料库运维交接

## 正式环境

2026-12-24 [正式站](https://ledu-school-archive.pages.dev/) Pages `3a55a877` 对应 `04c36ce`。侧边栏「最近」默认收起，展开后按更新时间排序。桌面和手机视口用合成账号复测展开、搜索、分页与归档。处理器为 `ba51179`，D1 保持 29 项迁移。回退用 Pages `d1b53ad9`，保留处理器及数据。[验收记录](artifacts/workbench-host/report.md)。

## 运行

遵守[硬性规则](AGENTS.md)。当前 Windows 用户需有 Conda base、pywin32、PyMuPDF、Pillow、defusedxml 和已登录的官方 Codex。网页核验账号归属，处理器凭独立密钥按租约领取 D1 任务并交付到 R2。勿在桌面续写工作台线程或记录凭据、手机号。

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\ba51179"
.\automation\start-workbench.ps1 -Status
```

- 立即启动用 `-NativeCurrentLogin`，登录自启用 `-Install -NativeCurrentLogin`，停机用 `-Stop`。无参数是旧 Desktop，`--native` 是旧 LPAC。升级 CLI 先验证空线程和固定回包。
- 每 5 秒心跳，失联 20 秒停收。租约 90 秒，每 20 秒续租，75 秒未确认自行停止。静默约 60 秒探测，约 60 秒仍无响应则中断。追问占一个名额。按账号和聊天保存工作目录，每轮更新 `in`。可复用的 App Server 卸载线程后空闲保留 180 秒。
- 追加和停止走 `turn/steer`、`turn/interrupt`。回执不明先查原聊天，勿重派。分支基于官方轮次定位，原聊天保留。工具记录不含原始参数和输出，浏览器快照用 `browser-preview.png`。
- 原版式预览由心跳唤醒独立队列，需本机 Word、Excel、PowerPoint。按文件版本缓存打印页，删除源文件时清理。失败可切内容模式。分支共享不可变文件，最后一个引用删除才清理原件。
- 切换按[硬性规则](AGENTS.md)确认排队、运行和 `workbench_token_holds` 均为零。Pages 从核准提交提取 `index.html`、`workbench-pdf.js`、`workbench-katex-0.19.1.min.js`、`_routes.json` 和 Functions，保留绑定。
- 切换处理器时，旧版停机后、新版启动前均复核三项为零。旧目录 `-Uninstall` 后从新目录安装并启动。核对唯一正式进程、自启、连续心跳、在线、非演示、8 路和 9 模型。保留旧版、数据及工作目录供回退。

## 积分

[九模型倍率](functions/api/workbench/_pricing.js)以 GPT-6.2 Sol 1× 为基准。按提交时间分周，北京时间周一零点重置。低、中、高档分别为 1,000 万、3,500 万、1 亿点。提交和领取检查余额，不预扣。按官方各线程新增 Token 分模型计量，含子任务。进度与续租上报累计值，按任务去重。失败、删聊和调额保留已报用量。并发可超额，回报不全需核对。

`weekly_tokens` 存整点，`point_rate` 和 `point_units` 使用百分之一点。倍率取[标准费率](https://help.openai.com/en/articles/11481834-chatgpt-rate-card-for-enterprise-and-edu-credit-based-pricing)普通输入、缓存输入、输出相对基准的中位数。

## 待办

- 网络资料工作器保持停机，每分钟任务禁用。上次扫码出现 461/471。先由人工确认官方网页版登录，再验证两名用户独立扫码、核验和检索。通过后再恢复每分钟任务。遇到安全验证或拒绝立即停机，不复用旧共享会话。
- 教学诊断与辅助批改使用火山方舟。诊断的因果判断和验证标准需教师复核。正式站登录后的批改识图仍待验证，作业和点评不得入库。
