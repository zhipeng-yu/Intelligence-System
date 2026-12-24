# 乐读内部资料库运维交接

## 正式环境

2026-12-24 核对[正式站](https://ledu-school-archive.pages.dev/)。Pages `main` 部署 `3b2b6057`，首页与 `b1b070f` 一致，仅改倍率符号。匿名访问受保护接口返回 401。Windows 处理器仍为 `f144495`。D1 共 24 项（0001～0022、0024、0026），勿补跑跳过的迁移。

处理器 `ready=1`、`demo=0`、`parallel=8`，9 个模型，默认 GPT-6.2 Sol 1× · 中。心跳间隔 5 秒，中断 20 秒停收。租约 90 秒，每 20 秒续租。交付不明先查站内结果，禁止重派已开始推理的请求。

### 教师额度

- 费率见 [OpenAI Work / Codex 标准费率](https://help.openai.com/en/articles/11481834-chatgpt-rate-card-for-enterprise-and-edu-credit-based-pricing) 和 [定价表](functions/api/workbench/_pricing.js)。普通输入、缓存输入、输出分别除以 GPT-6.2 Sol（1×）的对应价，取三项比值的中位数。项目统一倍率不假设缓存命中率。新模型核价前不开放。
- 按提交时间分周，北京时间周一零点重置。低、中、高档每周 1,000 万、3,500 万、1 亿点。`weekly_tokens` 沿用原字段存整点，0 暂停。0026 将历史用量按 1× 转点，原始 Token、档位和自定义限额不变。
- 本轮按官方累计差值分模型计费，含子任务。`point_rate`、`point_units` 以百分之一点为单位。提交和接单查余额，不预扣。进度、续租报累计值，结束按任务去重结算。并发或分批回报可超额，余额最低为零。失败、删除和调额保留已报消耗，回报不完整提示管理员。

## 处理器启停与回退

依赖 Conda base、pywin32、aiohttp、签名的官方 Codex CLI 和 Primary Runtime。只从干净发布目录启动。

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\f144495"
.\automation\start-workbench.ps1 -Status
```

- 启停用上述脚本。手动启动带 `-NativeCurrentLogin`，登录自启用 `-Install -NativeCurrentLogin`，临时停机用 `-Stop`。无参数会进入旧模式。
- 停机或换版前确认 `queued`、`running` 和 `workbench_token_holds` 均为空。在原目录用 `-Uninstall`，确认退出后从新目录安装、启动。核对自启模式 `NativeCurrentLogin`、唯一正式进程的 `--native-current-login` 和 `workbench_service.seen_ms` 连续更新。
- 换版失败时停收，保留 0026 和已有数据。仅成对恢复支持点数的 Pages 和处理器，勿启动旧版等额计费程序。

## 原生联网和长任务

本机已安装隔离区专用 curl。换机时下载 [curl 官方 Windows 归档](https://curl.se/windows/dl-8.24.0_4/curl-8.24.0_4-win64-mingw.zip)，在含测试的干净源码目录用 Conda base 安装并验证。程序核验归档与可执行文件的 SHA-256。

```powershell
python -B -X utf8 -m automation.workbench_egress .\curl-8.24.0_4-win64-mingw.zip
python -B -X utf8 -m unittest tests.test_workbench_egress
node tests/workbench_bench/native_wallclock.mjs --https
```

运行时位于 `%LOCALAPPDATA%\LeduWorkbench\runtime`。缺少核准的 curl、Primary Runtime 的 Git CA 包或任务专属套接字时不得上线。公网 443 连接由客户端发起 TLS，命令和 Python 保留在隔离区内。更新依赖后按[验收报告](artifacts/workbench-egress/report.md)重测。

网页停止接新单时仍可回答已领取任务的有效追问。等待期间占用一个并发名额。只要租约、额度和官方执行环境有效，正常任务不受固定总时长限制。连续静默约 60 秒后查询官方环境状态，继续约 60 秒无响应则中断。工作器失去续租确认满 75 秒自行停止，站点在租约过期后回收，不自动重跑。

## 安全边界

- 官方进程自行认证。每个聊天用独立 LPAC 执行环境、工作区和末轮回执。执行器不得读取宿主登录、个人桌面、浏览器、其他聊天或其他板块。账号持有人可能看到工作台线程和图片，勿在桌面端续写。
- 保留官方基础指令、目录、原生工具、会话恢复和成品选择。不要设置 `instructions`，包括空字符串。个人 MCP 变更前，逐名核对 `automation/workbench_current_login.py` 的禁用清单。更新后重做空线程与隔离检查，失败时暂停接单。
- 仅指定管理员可进入工作台以外的四个模块。白名单和敏感操作还需管理密钥。使用「管理员入口（本机）」打开专用隐私窗口，结束后关闭所有该类窗口。不得提交或发布入口目录。完整手机号、凭据和会话均不得进入日志、截图或仓库。
- 工作台、网络资料、资料上传各用独立认证。工作台收发只用 `WORKBENCH_WORKER_KEY`。浏览器会话按安全 Cookie 校验，文件按所属账号和有效租约授权。

## 本机验证与发布

使用 Node 24 和 Conda base，预览另需 PyMuPDF、Pillow、defusedxml。用 `node tests/preview-server.mjs --workbench-demo --native-fixture --fixture-question` 演练合成账号和追问。另开 PowerShell 验证。

```powershell
node --test tests/workbench*.test.mjs
python -B -X utf8 -m unittest discover -s tests -p "test_workbench*.py"
npx.cmd wrangler pages functions build
$state = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
npx.cmd wrangler d1 migrations apply ledu-school-archive --local --persist-to $state
```

用内置浏览器检查桌面和 390px 宽度下的主导航、键盘焦点、主要流程和控制台。截图只用合成资料。真实模型调用需另行授权，勿向正式教师账号提交测试任务。

代码推送与生产发布分开授权。发布时只从核准提交提取首页、`_routes.json` 和 `functions/`，保留现有加密绑定。若涉及迁移，先检查空队列，逐项核对、应用并登记获准文件，复核外键和用量。核对正式首页与提交一致、匿名受保护接口返回 401、处理器在线。

## 待办

- 网络资料工作器保持停机，每分钟任务禁用。上次扫码出现 461/471。先由人工确认官方网页版登录，再验证两名用户独立扫码、核验和检索。通过后再恢复每分钟任务。遇到安全验证或拒绝立即停机，不复用旧共享会话。
- 教学诊断与辅助批改使用火山方舟。诊断的因果判断和验证标准需教师复核。正式站登录后的批改识图仍待验证，作业和点评不得入库。

[原生工作台实测](artifacts/workbench-native/report.md) · [环境准备与复测方法](tests/workbench_bench/native_compare.md)
