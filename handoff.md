# 乐读内部资料库运维交接

## 正式环境

以下为 2026-12-23 核对的[正式站](https://ledu-school-archive.pages.dev/)状态。

| 组件 | 已验证状态 |
| --- | --- |
| Pages Production/main | 部署 `4cd3437a`，源码 `1774bed`，已启用管理员批量开通 |
| D1 | 已登记 0001～0022 及 0024，共 23 项。0023 属于暂停任务，未应用 |
| Windows 处理器 | `ca5819e`，当前 Codex 登录，原生模式，登录自启 |
| 正式心跳 | `ready=1`、`demo=0`、`parallel=8`，9 个模型，默认 GPT-6.2 Sol · 中 |

心跳每 5 秒一次，20 秒未更新即停收。租约 90 秒，每 20 秒续租。交付状态不明时先查站内结果，禁止重派已开始推理的请求。

### 教师额度

按提交时间分周，北京时间周一零点重置。低、中、高档分别为每周 1,000 万、3,500 万、1 亿 token。提交和接单时都检查余额，不预扣。处理期间按官方回报的累计值之差记账，结束时去重结算。并行任务可能超额，失败、删除和调额均保留已上报消耗。上报不完整仅提示管理员。

**Pro 100 周占比尚未上线。** 目标低、中、高档为 2%、4%、6%。两次合成短请求的官方聊天用量均为 `unavailable`，本次真实验证次数已用完。须先验证可归属到单次任务的周占比，才可在空队列时切换网页、迁移 0025 和处理器。不得按 token 换算或拆分共享账号总用量。

## 处理器启停与回退

依赖 Conda base、pywin32、aiohttp、已签名的官方 Codex CLI 和 Primary Runtime。只从以下干净发布目录启动。

```powershell
Set-Location "$env:LOCALAPPDATA\LeduWorkbench\releases\ca5819e"
.\automation\start-workbench.ps1 -Status
```

- 登录自启模式应为 `NativeCurrentLogin`。唯一工作进程应含 `--native-current-login`，只读确认 `workbench_service.seen_ms` 持续更新、心跳字段符合上表。
- 上述脚本加 `-NativeCurrentLogin` 手动启动，用 `-Install -NativeCurrentLogin` 安装登录自启。临时停止用 `-Stop`。当前版本无参数会进入旧模式。
- 停机或换版前，确认 `workbench_jobs` 中 `queued` 和 `running` 均为零。切换目录时，在原目录用 `-Uninstall` 移除启动项并停止，确认退出后才从新目录安装和启动。核对唯一进程、启动项和连续心跳。
- 从当前正式版 `ca5819e` 回退时，只用 `%LOCALAPPDATA%\LeduWorkbench\releases\17484b8` 的计量版。按上述流程停旧进程，在回退目录用 `-Install` 安装，再无参数启动该版脚本。保留 0024、聊天、文件和用量。

## 原生联网和长任务（本机已实现，未上线）

新版无需迁移。另行获准发布后，从同一干净提交准备首页、Functions 和处理器。先验证运行时，等排队和运行均为零再成套切换。只换一端仍会遇到旧时限。从新版回退时也要等任务结束，再恢复表中网页和 `ca5819e` 原生处理器。

在新版干净目录、Conda base 中准备 [curl 官方 Windows 归档](https://curl.se/windows/dl-8.24.0_4/curl-8.24.0_4-win64-mingw.zip)。从已下载的 ZIP 安装，程序会核验归档与可执行文件的 SHA-256。

```powershell
python -B -X utf8 -m automation.workbench_egress .\curl-8.24.0_4-win64-mingw.zip
python -B -X utf8 -m unittest tests.test_workbench_egress
node tests/workbench_bench/native_wallclock.mjs --https
```

仅安装到当前用户的 `%LOCALAPPDATA%\LeduWorkbench\runtime`。本机已准备好。缺少核准的 curl、Primary Runtime 的 Git CA 包或任务专属套接字时，新处理器不得上线。公网 443 连接由客户端发起 TLS，命令和 Python 保留在隔离区内。更新依赖后按[验收报告](artifacts/workbench-egress/report.md)重测。

网页停止接新单时仍可回答已领取任务的有效追问。等待期间占用一个并发名额。只要租约、额度和官方执行环境有效，正常任务不受固定总时长限制。连续静默约 60 秒后查询官方环境状态，继续约 60 秒无响应则中断。工作器失去续租确认满 75 秒自行停止，站点在租约过期后回收，不自动重跑。

## 安全边界

- 官方进程自行认证。每个聊天用独立 LPAC 执行环境、工作区和末轮回执。执行器不得读取宿主登录、个人桌面、浏览器、其他聊天或其他板块。账号持有人可能看到工作台线程和图片，勿在桌面端续写。
- 保留官方基础指令、目录、原生工具、会话恢复和成品选择。不要设置 `instructions`，包括空字符串。个人 MCP 变更前，逐名核对 `automation/workbench_current_login.py` 的禁用清单。更新后重做空线程与隔离检查，失败时暂停接单。
- 仅指定管理员可进入工作台以外的四个模块。白名单和敏感操作还需管理密钥。使用「管理员入口（本机）」打开专用隐私窗口，结束后关闭所有该类窗口。不得提交或发布入口目录。完整手机号、凭据和会话均不得进入日志、截图或仓库。
- 工作台、网络资料、资料上传各用独立认证。工作台收发只用 `WORKBENCH_WORKER_KEY`。浏览器会话按安全 Cookie 校验，文件按所属账号和有效租约授权。

## 本机验证与发布

在干净的代码目录中使用 Node 24 和 Conda base。预览另需 PyMuPDF、Pillow、defusedxml。以下命令用合成账号和固定回复演练追问。

```powershell
node tests/preview-server.mjs --workbench-demo --native-fixture --fixture-question
```

另开 PowerShell 运行回归和全新本地迁移。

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
