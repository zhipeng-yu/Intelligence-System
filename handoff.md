# 乐读内部资料库运维交接

## 正式环境

2026-12-25 [正式站](https://ledu-school-archive.pages.dev/) Pages `dae68bba`，网页、Functions、处理器 `3d64df8`，D1 已应用 `0033`，共 30 项。[验收记录](artifacts/workbench-host/report.md)含历次版本。前版 Pages `4deb7654`、处理器 `d3d198f`。**回退保留新增表和列，旧 Functions 只能读长回答首段，须保留续段读取能力。**

## 运行

遵守[硬性规则](AGENTS.md)。需 Windows 登录会话、Conda base、pywin32、PyMuPDF、Pillow、defusedxml 和已登录的官方 Codex。网页核验归属，处理器凭独立密钥按租约领取 D1 任务，成品存 R2。勿在桌面续写工作台线程或记录凭据、手机号。

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\3d64df8"
.\automation\start-workbench.ps1 -Status
```

- 启动用 `-NativeCurrentLogin`，自启用 `-Install -NativeCurrentLogin`，停机用 `-Stop`。无参数是旧 Desktop，`--native` 是旧 LPAC。升级 Codex 先验空线程、固定回包、Work 指引和网页交付上下文。
- 心跳 5 秒，失联 20 秒停收。租约 90 秒，每 20 秒续租，75 秒未确认自行停止。静默约 60 秒探测，再约 60 秒无响应则中断。追问占一个名额。App Server 卸载线程后可空闲复用 180 秒。
- 追加、停止走 `turn/steer`、`turn/interrupt`。回执不明查原聊天，勿重派。网站确认停止且原生中断记录匹配时续用原线程，分支按官方轮次定位。按账号和聊天保存工作目录，每轮更新 `in`，停止后续聊和冷恢复可读 `in/000000.txt`。
- `activity` 展示公开事件、命令和输出，隐藏凭据，不传内部推理。浏览器快照用 `browser-preview.png`。模型与强度取自 `status.catalog`，失效须重选。
- 原版式预览由心跳唤醒独立队列，需本机 Word、Excel、PowerPoint。按版本缓存打印页，失败可切内容模式。分支共享不可变文件，最后一个引用删除才清理原件。

## 切换

1. 确认排队、运行、`workbench_token_holds` 均为零。Pages 从核准提交提取 `.assetsignore` 列出的静态文件及路由，带 Functions，保留绑定。PDF.js 6.5.438 两个脚本和许可来自 npm `pdfjs-dist`。
2. 仅更新网页无需停处理器。换处理器时趁心跳刚更新，用一条条件更新确认三项清零并置 `workbench_service.ready=0`。复核暂停和三项清零，随即停机，心跳可能恢复接单。
3. 停机后、启动前复核三项。若有新任务先恢复原服务核对，勿自动重派。旧目录 `-Uninstall`，从新目录安装并启动。核对唯一正式进程、自启、连续心跳、在线、非演示、8 路和 9 模型。保留旧版、数据和工作目录。

## 积分

[九模型倍率](functions/api/workbench/_pricing.js)以 GPT-6.2 Sol 1× 为基准，取[标准费率](https://help.openai.com/en/articles/11481834-chatgpt-rate-card-for-enterprise-and-edu-credit-based-pricing)普通输入、缓存输入、输出相对基准的中位数。`weekly_tokens` 存整点，`point_rate` 和 `point_units` 用百分之一点。

[每周额度](readme.md#每周额度)按提交时间分周。提交和领取查余额，不预扣。按官方各线程新增 Token 分模型计量，含子任务。进度与续租报累计值，按任务去重。失败、删聊和调额保留已报用量。并发可超额，回报不全须核对。

## 待办

- 网络资料工作器停机，每分钟任务禁用。上次扫码出现 461/471。人工确认官方网页版登录，再验两名用户独立扫码、核验和检索，通过后恢复定时任务。遇安全验证或拒绝立即停机，不复用旧共享会话。
- 教学诊断与辅助批改用火山方舟。诊断因果判断和验证标准需教师复核。正式站登录后的批改识图待验证，作业和点评不得入库。
