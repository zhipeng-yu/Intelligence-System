# 原生工作台与 Codex 桌面端同题对照

仅在本机离线准备和分析。生成清单与填表不会启动 Codex、提交任务或读取个人会话。真实两侧运行另需授权，可按已授权的题号取子集。旧版独立 App Server 的 turn 记录没有桌面端首段与真实操作记录，不计为桌面端样本。

## 准备

从仓库根目录运行。将 `$duel` 指向专用 `duel` 目录，`$run` 指向仓库外全新目录。不得将题干、书籍、原图、路径、回复、成品或带身份信息的记录提交 Git。两侧均使用独立干净工作区，模型只能看到当前题干和附件，不允许读取评测目录、其他会话或参考答案。

~~~powershell
python -B -X utf8 -m unittest tests.workbench_bench.native_test
python -B -X utf8 -m tests.workbench_bench.native_compare prepare $run --duel $duel
~~~

`tasks.json` 含实际输入、前序编号和输入指纹。原四题沿用专用测试资料并核对题干与附件指纹。各端均用 GPT-6.2 Sol 中档，交替先后顺序，一次跑一个聊天。一个完整样本每侧 25 轮，重复测量请另建目录。

| 编号 | 两侧使用相同的聊天安排 |
| --- | --- |
| 1–4 | 每题分别新建聊天，名著精读馆、两节《爱丽丝》导读、冬季数学、语文 S 班 |
| 51–53 | 新聊天制作 Word、两表 Excel、4 页 PPT、PDF，再连续改人数和地点，分别下载三版 |
| 54、55 | 各自新聊天，分别检查 Python 文件修改与命令执行、原生搜索与来源 |
| 56–57 | 新聊天生图，在原聊天用各自上轮成品改绘 |
| 58–71 | 新聊天连续 14 轮，第 70 轮结束后，桌面端重启客户端，工作台只重启隔离的测试处理器，两侧重新打开原聊天答第 71 题 |

跨 12 轮取回最早的信息可检查历史延续，长上下文压缩另须实际触发并取得事件。不能凭暗号答对推断恢复方式。连续修改和改绘两侧输入指令相同，前序模型成品可能不同，需要对照各自上一版。

## 采集

`desktop` 对应直接在 Codex 桌面端新建的对话，`native` 对应乐读本机隔离合成账号。依据可见界面和受控的测试回调，逐题将公开正文保存到 `<侧>/<编号>/回复.md`，交付附件保留原名同目录，填写生成好的 `done.json`。只给文件可省略正文。不要从会话文件、登录存储或浏览器内部抓取记录。

- `source` 填实际侧名。离线数据填 `fixture`。未跑保持 `missing`，实际终态按 `completed`、`failed`、`timeout`、`cancelled` 或 `driver_error` 填 `status`。
- `model`、`effort` 按显示确认后填 `gpt-6.2-sol`、`medium`。核对确实提交了同一原文、同名原件与顺序后，填对应 `inputSha256`。程序采集可对实际提交记录调用 `fingerprint(task)`。核实接续同一聊天后填 `previous`，重启恢复确认后第 71 题填 `restarted: true`。人工记录属于观察者确认。
- `files` 为下载清单，如 `[{"name":"活动.docx","size":38412}]`，按实际字节数填写。没有文件填空数组，交付缺失按实际情况记录。
- 计时从点击发送开始，到首段公开答复可见记 `firstVisibleMs`，到完成回复并下载全部交付记 `downloadedMs`，单位毫秒。阶段名和过程叙述不算首段。符合此口径填 `clock` 为 `submit-download`。正文缺失、无法观察或端点不明保留 null。
- `events` 仅保存核实的工具类型、状态和耗时。合成站可将空列表的 `append` 传给测试用 `observe` 回调。桌面端只依据可见工具记录填写。示例为 `[{"event":"tool_done","name":"commandExecution","elapsed":123,"status":"completed"}]`，其他常用类型含 `fileChange`、`webSearch`、`imageGeneration`、`imageView`。未观察到调用信息保留 null，完整观察且无调用才填空数组。禁止写入参数、命令、工具回包、私人标识或推理内容。无法确定某次命令是否运行 Python 时标为待核实。
- `ratings` 由实际评阅者填写，依据、内容、视觉、可直接使用各按 0 至 3 表示不可用、大改、小改、可直接使用。未评或不适用保留 null。另记缺陷位置和证据。两侧按相同标准检查。

## 固定回包演练

另用一个按上文准备的仓库外目录。第一个 PowerShell 窗口在仓库根目录执行以下命令。固定回包只演练本机通信、文件交付和记录流程，样本标为 `fixture`，不参与真实配对。

~~~powershell
$env:LEDU_PREVIEW_PORT = '8795'
$env:LEDU_BENCH_EVENTS = (New-Item -ItemType Directory -Path "$run\native\events").FullName
node tests/preview-server.mjs --workbench-demo --native-fixture --exit-on-stdin-close
~~~

第二个窗口指向同一个 `$run`，指定要执行的题号。第 1–4 题另传 `--duel $duel`，原始输入与指纹必须一致。

~~~powershell
python -B -X utf8 -m tests.workbench_bench.native_runner $run --port 8795 --fixture --ids 54 55
python -B -X utf8 -m tests.workbench_bench.native_runner $run --port 8795 --fixture --ids (58..70)
~~~

第 70 题结束后工具会暂停。在第一个窗口输入 `restart` 并回车，空闲时会等旧处理器退出后启动新进程，保留测试站、聊天和附件。在第二个窗口单独执行第 71 题。

~~~powershell
python -B -X utf8 -m tests.workbench_bench.native_runner $run --port 8795 --fixture --ids 71 --restarted
~~~

每次发送前在 `native/.request-题号.json` 独占记录请求编号。重跑同一命令只查原请求，已完成题目会跳过。若原请求查不到，停止并检查本机站点，勿删除记录重发。仅限已单独获授权的题目在真实测试站使用 `--paid`，驱动会核对站点模式、处理器启动次数和合成账号。

`submit-api-download` 记录从开始提交（含上传）到进度接口或历史接口首次返回本轮公开正文，以及收到全部成品的时间。轮询间隔 250 毫秒。该口径不包含浏览器渲染，不与桌面端可见时间直接相减。中断续读时不推算缺失的时长。工具事件按请求编号从 `native/events` 读取，文件缺失保留 null，空文件记为空数组。

## 真实验收边界

只有用户单独授权的本机验收才可以把第一条命令的 `--native-fixture` 换成 `--native-paid`，客户端对应改为 `--paid`。测试端口和 `LEDU_BENCH_EVENTS` 使用本次专属目录。该入口默认使用独立预览登录。需要复用已登录桌面账号时，仅测试程序接受另加 `--desktop-login`，须在 `LEDU_DISABLE_MCP` 列出本机需屏蔽的 MCP 名称，逗号分隔。所有个人技能、插件和连接保持禁用，线程初始化时校验禁用状态。应用程序自己读取当前登录，测试启动的官方聊天可能保留在当前账号，不能将它用于教师流量。本次工具记录由该合成入口的 `recorder` 收集，缺少记录时不推断调用。

## 比较

~~~powershell
python -B -X utf8 -m tests.workbench_bench.native_compare report $run --duel $duel --out "$run\paired.json"
~~~

程序按题列出原始毫秒数、工具调用、文件检查、人工分项分数、复查重点和排除原因。相同输入、指定型号与档位、前序确认、终态完成且有交付记录才计入配对。仅对同计时口径的有效值计算乐读减桌面端的差值。缺测保留为空，程序拒绝覆盖已有结果。

若第 51 题交付失败，保留原目录。仅在授权范围内用另一空目录重跑完整办公文件链，比较时可加 `--office-recheck <复测目录>`。程序在第 51 项另列 `nativeFirstAttempt`，第 51～53 项全部取复测聊天，核验已记录的文件摘要。

配对数量只说明可比样本数。自动检查识别文件可读性、文字、表格、公式、图表部件和页面数量等。公式无缓存值、字体转曲或非标准排版时需复查。工具记录、搜索内容准确性、参考图保留情况、真实版式和教师评价要分开核实。

## Windows 本机 Word 预览校验

这一项独立于付费对照。仅在获准准备预览环境的机器上使用。当前电脑的独立目录是 `%LOCALAPPDATA%\LeduWorkbench\runtime\LibreOffice`，未改系统 PATH、Office 文件关联或个人设置。首次使用会核验完整目录摘要，同一处理器进程缓存结果。

- 使用 [LibreOffice 26.8.4 Windows x64](https://download.documentfoundation.org/libreoffice/stable/26.8.4/win/x86_64/LibreOffice_26.8.4_Win_x86-64.msi)，核对签名者 The Document Foundation 和 SHA-256 `ee44cbdb322e78eb730ccc4f6a3363443f71918b8ac7970dd3297a44da4588db`。本机只读打开 MSI 数据库，按 Directory、Component 和 File 表将嵌入 CAB 的 INSTALLLOCATION 子树解包到 `26.8.4`，不安装系统字体或系统组件。19,277 个文件的相对路径及内容摘要由 `workbench_office._digest` 核验。
- 仅向受限应用包组 `S-1-15-2-2` 开放独立目录本身的列目录、读取属性及同步权限，不继承给安装包。版本目录、程序及 `kit` 目录授权为只读和执行。不得授权访问上级目录或个人资料。
- 更新 Codex 运行时或兼容脚本后执行 `python -B -X utf8 -m automation.workbench_office`。该命令要求已完成上述解包，使用签名运行时随附的 pip 控制台启动器及 Python 构建本地 `kit/soffice.exe`，只实现预览需要的单文件 PDF 导出。渲染使用官方 LibreOfficeKit，原生 Windows 命令行入口在此隔离环境中会挂起。未改 Codex 的 `render_docx.py`。工作台只给隔离执行器设置 `PATH` 和 `PYTHONPATH`。Windows 拒绝 Python 在隔离容器里指定新的私有 ACL 时，`tempfile` 只在本次任务独占的 `.runtime` 内继承父目录权限。
- 执行 `python -B -X utf8 -m unittest -v tests.test_workbench_office tests.test_workbench_official_skills`。确认 `test_factory_renderer_exports_pages_and_rerenders_local_revision` 实际运行。它读取两页合成中文 Word，检查第一次导出的正文、第二页表格和两张页图，将表格从 17 改为 42 后重新预览，核对第二页文字与页图变化。未安装时该项跳过，不能报告预览通过。
