# 工作台连续执行验收 · 2026-12-24

正式代码 `ff7b6fa`，Pages `2a34b461`，Windows 官方 CLI `0.180.0-alpha.5`。合成账号、临时目录、本机回环 Responses 固定回包。网页使用真实 Functions、SQLite 测试库和临时附件存储，本机工具由官方 App Server 执行。正式账号只读发现和空线程检查，无真实模型调用。

## 实测结果

| 范围 | 结果及边界 |
| --- | --- |
| 启动耗时 | 从合成聊天提交到回环服务收到首个请求，单位为毫秒。改前首轮 184、续聊 206/253/236/200/250，中位数 236。改后首轮 233、续聊 68/69/71/72/69，中位数 69。复测首轮 221、续聊 86/89/96/87/86，中位数 87。六轮同一 PID，每轮新增 150 Token。未观察到冷启动加速。数据不含线上排队、真实模型时延和正式插件负载。 |
| 工作目录与浏览器 | 首轮安装 playwright-core 1.56.1、建立 Python venv、写脚本并启动 Chrome。第二轮复用同一 App Server，第三轮关闭缓存再启动，均在同一目录运行原脚本和 venv。Chrome 持久配置重开页面后 localStorage 依次读到 0、1、2，每轮计 300 Token。未验证第三方登录态或始终存活的标签页。 |
| 过程与交互 | [桌面](frame-1440.png)和[手机视口](frame-390.png)在 Chrome 看到实际命令和任务导出的页面快照。刷新后两次追加及纠正均由固定回包服务核对。下一轮启动长命令，浏览器离线再联网，合成账号退出、重登并重新进入网站，停止命令后刷新，下一轮确认原 npm 依赖和冷恢复历史文件存在。三个回执各为 450、150、300 点，两端合计 1,800。未使用实体手机或正式登录凭据。 |
| 并行与计量 | 八个 App Server 同时抵达回环服务才放行，每路实际执行 PowerShell、CMD、Node、Python，共 2,400 点。另测父子任务连续两轮，每轮合计 600 Token，子任务 300，记录含独立工具及完成状态，未公开子任务正文。两个子任务并发、不同倍率增量使用协议事件测试。九模型、周限额、管理员批量开通、重复结果、租约过期、删除和中断结算回归通过。未对正式账号做并发推理压测或运行中强杀正式进程。 |
| 长任务 | 172.855 秒含等待追问 125.514 秒，6 次命令，1 次领取、12 次续租，最大间隔 20.013 秒。curl 与 Python 共下载 4 份 RFC 20，均为 18,504 字节且哈希一致。交付平方表，两行正确，1,350 点，待结算归零，跨账号 404。未实测多小时运行。 |
| 交付、预览与续改 | Chrome 1440×900 与 390×844 均上传 TXT、WAV，生成并下载 8 件成品，重开核对内容、公式、图片及 ZIP。页面读取 Word 正文、[Excel 单元格和公式](sheet-390.png)、PPT 页文字、[PDF](pdf-390.png)、PNG、WAV 和 H.264 MP4 元数据。两端实际移动聊天到项目、保存说明、查看 10 个文件、把历史 Word 加入草稿。另测同一聊天两版 XLSX 和 PNG、切模型、官方线程缺失重建与停机续聊。无页面错误或横向溢出。 |
| Skills 和 MCP | 正式空线程发现 131 个启用 Skills，MCP 6 个连接、1 个需认证、1 个禁用，返回 369 个工具。合成 Skill 进入官方请求，临时 stdio MCP 调用返回 MCP42。未逐个使用个人服务。 |
| 回归 | Python 327 项，Node 126 项，全部通过。桌面与手机端浏览器验收另行运行。 |

## 仍有差距

- 官方协议有 `turn/plan/updated`，本次固定回包环境未列出 `tools.update_plan`，直接调用 `update_plan` 返回 unsupported call。计划更新、网络搜索与文件变动标签只验证了事件处理，未验收真实模型自主规划和工具选择。没有事件时不补造步骤。
- 网页按约 750 毫秒轮询，保留最近 64 项工具与公开进展、最近 10 条轮内指令。无结束事件标为无回执。追加支持文字，附件留在下一轮。快照需任务写出 `browser-preview.png`，无系统桌面直播。原始命令、参数、输出、凭据及内部推理不作为过程日志发送。
- Office 为内容预览，按页或工作表阅读，表格显示前 150 行、每行最多 40 格，正文每页最多 1,000 段。原版式、图表和完整数据以下载件为准。PDF 和媒体依赖浏览器。Chrome 未解码 OpenCV 的 MP4V 样本，改用 FFmpeg 输出 H.264 后通过。未实测其他编码、实体手机或 Office 桌面应用。

## 生产核验

迁移前、停机前后及启动前，排队、运行和待结算均为零。D1 仅新增 `0027_workbench_live.sql`，共 25 项。17 条已分配教师额度有效，未重开账号。正式进程唯一，自启为 NativeCurrentLogin，连续心跳确认在线、非演示、8 路、9 模型。保留 DB、BUCKET、AI 和 10 项环境配置。正式首页 SHA-256 与提交一致，匿名状态、聊天、文件库、任务控制及领取接口均为 401。正式账号未发送验收消息。

## 复测

Windows 官方 CLI、Node 24、Conda、Chrome、imageio-ffmpeg。需要访问 npm 与 RFC Editor。浏览器验收在临时目录安装依赖。

```powershell
python -B -X utf8 -m unittest discover -s tests -p "test_workbench*.py"
node --test tests/workbench*.test.mjs
python -B -X utf8 -m tests.workbench_bench.continuity
node tests/workbench_bench/native_wallclock.mjs --lease --https
$dir = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
npm.cmd install --prefix $dir --no-audit --no-fund playwright-core@1.56.1
node tests/workbench_bench/host_delivery.mjs $dir --live
```

[上一版桌面交付](desktop.png) · [上一版手机交付](mobile.png)
