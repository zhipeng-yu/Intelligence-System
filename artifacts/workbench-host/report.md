# 工作台本机执行验收 · 2026-12-24

运行版本 `fc68fd0`，Windows 官方 Codex CLI `0.180.0-alpha.5`。推理请求全部使用本机回环 Responses 固定回包，合成账号、临时 Codex 目录和测试数据。当前登录的正式账号只做空线程、工具发现、模型目录和限额读取，未发起真实推理。测试经官方 App Server 调用真实本机工具。

## 实测

| 项目 | 结果 |
| --- | --- |
| 旧会话迁移 | 合成 LPAC 会话切到 local，保持原线程、历史与用量基线，续聊只计新增 150 Token。切模型、重启续聊、缺失线程重建、子线程清理测试通过。 |
| 命令和运行时 | 8 个独立聊天在固定回包服务同时到达后才放行，每个都执行 PowerShell、CMD、Node.js 和 Python。观察到 Node 24.19.0、Conda Python 3.13.9。 |
| 依赖与浏览器 | 官方工具在任务目录通过 npm 安装 playwright-core 1.56.1，启动本机 Chrome，点击测试按钮并读回 42。 |
| 公网和长任务 | curl 与 Python 分别两次下载 RFC 20，4 份均为 18,504 字节，SHA-256 一致。实耗 172.762 秒，等回答 125.448 秒，1 次领取、12 次续租，最大间隔 20.017 秒。6 次命令、追问和恢复后交付，结算 1,350 点，待结算、追问和进度记录归零。 |
| Office 和 PDF | 从上传的 18、24 生成文件。下载后分别用 python-docx、openpyxl、python-pptx 和 PyMuPDF 重开，核对正文 42、两个单元格及求和公式、幻灯片标题和 PDF 文本。未启动 Microsoft Office 桌面版。 |
| 图片和音视频 | PDF 渲染为 PNG 并经 Pillow 验证。OpenCV 写入、回读 10 帧无声 MP4，下载文件与 ZIP 内视频逐字节相同。SciPy 读取已有 44.1 kHz WAV 样本，回传与上传字节一致。其余新增音视频格式只测文件头及 ZIP 校验。 |
| 桌面和手机 | [桌面 1440×900](desktop.png) 与 [手机视口 390×844](mobile.png) 均在本机 Chrome 上传 TXT、WAV，发送，收到答复并逐项点击下载 8 个文件。无横向溢出或页面报错。手机采用触摸视口模拟，未使用实体手机。 |
| Skills 与 MCP | 正式账号空线程发现 130 个启用的 Skills，MCP 6 个连接、1 个需认证、1 个禁用。合成 Skill 出现在请求中，临时 stdio MCP 成功调用并返回 MCP42。未逐个操作个人服务。 |
| 计量与归属 | 8 路各 300 点，共 2,400 点，待结算为零。两轮父子任务各计 600 Token，子任务内容未进入公开正文。九模型、周重置、批量开通、余额耗尽、重复结算、历史文件、进度和断线恢复回归通过。跨账号访问合成文件返回 404。 |
| 回归 | Node 工作台测试 124 项通过。Python 工作台全套 325 项通过，随后新增的 MCP 集成测试单独通过。 |

固定回包验证协议和工具执行，无法证明真实模型会自主选择同一工具、达到同样的成品质量或时延。八路使用合成配置，未对带全部个人插件的正式账号做八路推理压测。Windows 权限、主机资源、官方限制、第三方服务登录与网络状况仍会影响结果。

## 上线核对

正式站 Pages `6fefd012`，首页 SHA-256 与提交一致，保留 DB、BUCKET、AI 和 10 项环境配置。切换前、旧程序停机后和新程序启动前，排队、运行、待结算均为 0。正式进程唯一，自启为 NativeCurrentLogin，心跳连续更新，在线、非演示、8 路、9 模型。17 条已分配教师额度有效，D1 迁移仍为 24 项。匿名访问状态、聊天、领取均为 401。未向正式账号发送测试任务。

## 复测

在干净工作树、Windows 官方 CLI、Node 24、Conda 和 Chrome 环境执行。浏览器验收会在临时目录安装依赖。联网验收需访问 npm 和 RFC Editor。

```powershell
python -B -X utf8 -m unittest discover -s tests -p "test_workbench*.py"
node --test tests/workbench*.test.mjs
node tests/workbench_bench/native_wallclock.mjs --lease --https
$dir = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
npm.cmd install --prefix $dir --no-audit --no-fund playwright-core@1.56.1
node tests/workbench_bench/host_delivery.mjs $dir
```
