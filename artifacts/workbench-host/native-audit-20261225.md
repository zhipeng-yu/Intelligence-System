# 乐读 AI 工作台原生能力复核与验收 · 2026-12-25

**结论范围**　对照当天《检查记录》和《硬性规则复核》记录的 `5f100ec`、处理器 `d3d198f`。四项基础优化和迁移 `0033` 已由独立发布完成，代码 `3d64df8`，记录 `476d6ad`。本轮保留这部分代码并重新验收，以下增量位于其上的本地工作区。**未将 0034 应用到生产，未切换正式处理器、发布或推送本轮改动。**

合成账号、回环固定回包、官方 Windows App Server、项目 Functions、SQLite 测试库和临时文件桶。另用 Wrangler 验证本地 D1。浏览器用 Chrome 和 playwright-core 1.56.1。仅用合成文件和测试线程，未调用真实模型。

[桌面交付](native-audit-20261225/1440.png) · [手机视口交付](native-audit-20261225/390.png) · [手机视口执行命令](native-audit-20261225/frame-390.png) · [选取的测试输出](native-audit-20261225/results.txt)

## 两轮检查逐项核对

| 项 | 原因与修复 | 验收与边界 |
|---|---|---|
| 1 启动 | 脚本原先把缺少开关解释成 Desktop。默认启动、单独安装、显式启动、自启和监督重启统一走 `NativeCurrentLogin`。正式域名的处理器默认用当前登录，旧 `--desktop`、`--native` 明确退出。 | [临时自启、重启和卸载](../../tests/test_workbench_start.py)及[正式域名入口](../../tests/test_workbench_current_login.py)通过。旧快捷方式只供识别和升级，外部快捷方式未被覆盖。没有替换真实自启。 |
| 2 上下文 | 老索引只有消息和文件。0033 在原聊天保存实际发送的追问答案与已接收追加，按写入顺序合并。网站与原生中断记录一致时续用官方线程。本轮修复已有分支线程缺失、短暂追问断网，以及同一轮已存第一组回执、下一组刚送达便异常退出时的遗漏。 | [原生续聊](../../tests/workbench_bench/parity.mjs)中官方请求和 PowerShell 读取的 `in/000000.txt` 都含 `ORIG01 → VALUE37 → ADD91 → TWO02`，各一次，新增 300 Token。[删除合成分支的官方线程](../../tests/test_workbench_branch.py)后仍能按该分支独立历史恢复。[租约丢失测试](../../tests/workbench-native.test.mjs)保留前后两组原话与中间追加。停止指令和未送达内容不重放。 |
| 3 网页说明 | 原来每轮在用户消息内追加交付要求。0033 用 `turn/start.additionalContext` 独立提供网页交付说明和已安装的官方 Work 表达段，保留原始用户输入。 | [新旧聊天各四轮](../../tests/test_workbench_current_login.py)，含冷启动。每轮 developer 各一份，用户新增零份，基础指令、文字输出配置、模型和强度相同。历史上已写入的旧消息未被改写。 |
| 4 多模态 | 原先只直送八张并共用 32 MiB，会缩图或重编码。0033 改为逐张 `localImage` 和 `detail=original`。本轮复现并移除辅助预览的 3200 万像素与 WebP 100 MiB 门槛对正式原件的误拦。 | Chrome 上传九张合计约 33.8 MiB 的 PNG，九个 `input_image` 顺序和 SHA-256 一致。[8100×4000 对照](../../tests/workbench_bench/protocol.py)原先在本地检查失败，修复后官方直接 localImage、内联和工作台三路输出相同的 4535×2240 PNG，工作目录原件逐字节保留。此次缩放发生在官方服务内。 |
| 5 公开进展 | 宽泛的关键词、网址和长数字规则误判普通内容。改用凭据字段、格式、已知处理器密钥和租约值识别。保留真实计划、说明、搜索、工具文字回执及命令输出，内部推理、原始协议包、私密子任务消息和授权材料不对外传。 | [公开投影测试](../../tests/test_workbench_current_login.py)核对 Token、10000000、key 的中英文释义、普通网址、`python -u`。认证头、带令牌的 URL、分包回显的测试密钥仍被遮蔽。官方未提供的搜索结果不补写。 |
| 6 实时回答 | 盘符匹配命中 `https://` 的 `s:/`，截断后面所有内容。现在区分路径边界，仅暂留尾部未完成的本地路径，撤掉处理器、传输及浏览器的长草稿截断。 | [固定 SSE 到 Chrome](../../tests/workbench_bench/public_events.mjs)逐次核对实时、完成、刷新，普通 HTTPS 与 Markdown 两个目标均正确，正文 60,050 个 UTF-16 单元逐字匹配，标签未追加域名。 |
| 7 多图交付 | 原来任一失败清空整轮结果。按官方图片任务 ID 维护有效图片，失败修订只撤回同 ID，单图读取、解码、写出与文件校验分别处理。 | [协议回归](../../tests/test_workbench_appserver.py)覆盖 A 成功、B 失败、C 损坏仍保留 A，同 ID 失败修订撤回旧图。[文件回归](../../tests/test_workbench_native_files.py)核对有效文件、坏链接与图片并存。使用合成图片回执。 |
| 8 公开历史 | 处理器和网页原来分别截取最近 64 个事件、48 项计划、64 个子任务、10 条操作及 48,000 个 UTF-16 单元。保留历次计划、全部操作与公开事件，分页读取记录。[0034](../../migrations/0034_workbench_event_parts.sql)将长事件和草稿分段，同批按租约和版本更新，过期清草稿，分支只复制公开历史。 | [Functions 测试](../../tests/workbench-native.test.mjs)覆盖 70 条事件、70 项计划、70 个子任务、31 万个表情的命令输出、21 条追加、旧版本迟到、跨账号、分支与源聊天删除。浏览器三阶段均保留 70 条完整进展。48,000 只决定是否分段。 |
| 9 回答原文 | 文件计数与结构化追问曾拼进正文。现将追问、交付事件和失败状态分开显示，纯文件或纯结构化追问允许空正文。保留首行缩进和来源，外链目的域名移到悬停提示。 | [空正文与来源](../../tests/workbench-native.test.mjs)、[结构追问和多段流](../../tests/test_workbench_appserver.py)通过。刷新后首行四空格仍在，来源能取到原件。分支来源解析至自己的下载 ID，删除即撤权。 |
| 10 长文与文件 | Python、UTF-16、D1 长度口径不同，单个无效文件会拖垮整轮。0033 按 Unicode 码点分段保存回答，补 SVG、来源和点名文件。进一步隔离单件失效和原生图片，交付异常单列。 | 60,001 个汉字、59,999 个汉字加 🙂 均经接口和刷新后 DOM 逐字比对。超过 30 万字的跨段检索、续聊、分支通过。同轮下载 TXT、SVG 和仅点名的 `final.txt`，缺失链接、损坏 PPTX 和未提及的草稿排除。无链接只接受本轮根目录或 `out` 直属、新增或变更且被完整点名的唯一成品，以及官方原生图片回执。 |
| 11 通信与长任务 | 旧 stdio 读取器在单条 96 MiB 或累计 512 MiB 时可能切断 JSON 行。本轮改为读取完整协议行，仍识别残缺帧、断连、主动停止、额度和租约失效。未发现正式 Codex 进程有同等资源上限。 | [真实读取器合成帧](../../tests/workbench_bench/protocol.py)共 53 条、最大 97 MiB、累计 513 MiB 通过。另做真实计时续租及公网下载。协议样本不代表生产已发生同等中断，也不证明平台能承载任意负载。 |
| 12 官方客户端请求 | 审查审批、权限、普通追问、MCP、客户端工具和凭据请求。修复混合追问被整组丢弃，保留非秘密字段。独立权限挑战、登录凭据、令牌刷新不由网站代答。未注册客户端工具不伪报成功。 | [真实 PowerShell 写读和本地 stdio MCP](../../tests/workbench_bench/protocol.py)均成功，工作台收到的审批类客户端请求为空。合成 MCP 表单由官方服务直接返回 `decline`，未到达工作台。未发现 `never` 下普通工具被项目拒绝，未自动放行独立授权请求。 |
| 13 全项目 | 复查启动、执行、网页、Functions、迁移、认证、配额、测试与文档。纠正旧启动操作和原图限制描述。区分正式当前登录、旧版隔离执行、回环演示和非工作台模块，未将旧执行器或辅助预览的限制套到正式 Codex。 | 下列八条按本地代码、回归及实测范围核对。发布与正式切换仍需按[运维交接](../../handoff.md)执行。 |

## 端到端验收

- 工作台 Python **357/357**，全项目 Node **236/236**。本地 Wrangler 4.164.0 构建 Functions 成功，空测试库依次应用 31 项迁移至 `0034`，`foreign_key_check` 零行，`quick_check` 返回 `ok`。
- 其他模块另跑 Python **22/22**。默认用户目录没有网络资料模块锁定的依赖。使用独立的测试目录和经项目原校验函数验证的 `afa96802` 副本、Python Playwright 1.56.0 与 Chrome，网络请求由测试在内存中响应。额外尝试该模块的 Edge 环境时，首个浏览器场景长时间未结束，已终止该次测试进程，未判定具体原因。未改变正式网络资料服务、依赖校验或登录配置。
- 8 个 App Server 同时实际运行 PowerShell、CMD、Node.js、Python，合计 2,400 点，无待结算。独立测试目录内新建 Python venv，安装 npm 依赖，Chrome 持久配置和本地脚本跨热续聊及关闭复用后的冷续聊均可用。
- 1440×900 和 390×844 两个视口各上传 2 件、下载核对 8 件。校验 Word 段落、Excel 数值与公式、PPT 标题、PDF 文字、图片、音频字节、MP4 和 ZIP 内容。验证本机 Office 原版式、浏览器快照、断网、重新登录、两次追加、停止与原聊天恢复。最后一轮双端累计 1,650 点，停止回执分别耗时 650、1,216 毫秒。两端编辑、分支续聊及手动重新生成各 3,600 点，源聊天保留。
- 最后一次长任务实际计时 174.204 秒，追问等待 125.481 秒。领取 1 次，续租 12 次，最大间隔 20.015 秒，命令 6 条，结算 1,350 点。curl 和 Python 取得 4 份 RFC 20，均为 18,504 字节且 SHA-256 一致，下载两行结果，跨账号访问 404。
- 额外复测发现首次添加草稿附件后立即刷新曾超时。此前选文件后才打开 IndexedDB，卡片显示时事务可能尚未提交。现在登录后预先打开库，操作排入事务后立即请求提交，不提前读取草稿。保留原即时刷新测试，连续两次通过，另验浏览器拒绝存储时仍可登录和使用内存草稿。桌面及手机视口的主题、模型、强度、输入法、重试、退出清理通过。另测 320、844 宽视口，跨浏览器阅读位置与归档、独立账号、文件版本、批量下载、预览和引用通过。

## 八条规则复核

| 规则 | 本轮结论 |
|---|---|
| 1 原生体验 | 符合。官方指令、Work 表达、原生详细度和自主选工具保留。未加入教学智能体、固定复检、重做、二次润色或自建记忆。 |
| 2 执行与呈现 | 所测路径符合。保留 D1 排队和独立处理器主动领取。公开回答、工具事件与网页状态分开，凭据脱敏，推理和私密子任务正文不公开。 |
| 3 权限 | 本地新版符合。新建、续聊和执行使用当前登录、`local`、`dangerFullAccess` 和 `approvalPolicy=never`，没有旧模式回退。线上旧版操作仍显式指定模式。 |
| 4 能力 | 所测路径符合。正式链路没有增加命令或网络过滤、代理、工具白名单、审批或执行资源上限。验证工具、Skills 发现、MCP、子任务、长任务、公网访问及本机软件。 |
| 5 认证与归属 | 符合。网站认证、白名单与批量开通、独立密钥、租约和逐账号聊天、附件、来源授权均保留。跨账号失败，原件随引用管理。 |
| 6 连续性与计量 | 符合。八路、停止、追加、追问、重连、续聊、编辑、分支和文件版本通过。[九模型倍率](../../functions/api/workbench/_pricing.js)和按新增 Token 去重结算含子任务的逻辑未改。默认 GPT-6.2 Sol · 中、1×，每周三档 1,000 万、3,500 万、1 亿点。 |
| 7 验收与切换 | 已按本地验收范围执行。真实模型未授权。未触发正式切换，今后切换仍需查排队、运行、待结算三项清零，切换后核对唯一正式进程、自启及心跳。 |
| 8 发布与推送 | 遵守授权范围。此前独立发布记录已同步，本轮代码留在工作区。获授权后按项目顺序先发布核验再推送，避免重复迁移 0033。 |

## 证据边界

- 已丢失且无可信回执的旧信息无法还原。官方线程存在但被外部改写时不混用，创建新分支需要可验证的原生切点。恢复仅提供原话、对应历史和授权文件，无法证明模型每轮都主动读取索引。
- Windows 辅助文件校验、解压、格式支持、预览、磁盘与网络故障仍可能影响个别文件。原有网页文件数和总量规则仍适用。Cloudflare 请求体、内存、数据库事务和网络服务存在实际容量边界，未对生产做极限压测。合成 513 MiB 在协议读取器内测量，没有将等量内容写到生产。
- 未测真实模型的回答质量、视觉识别率、推理时长、全部个人插件、实体手机、多小时连续在线和新版本正式站。凭据保护覆盖已知密钥和可识别格式，未验证所有第三方私有输出。未提交生产教师任务或读取教师正文。

## 复测方法

在项目根目录使用 Windows、已安装的官方 CLI、本机 Chrome、Office、Node、Python、imageio-ffmpeg 及项目依赖。以下命令只运行本机合成验收，公网下载包括 npm 和 RFC Editor。D1 使用新的独立目录。

```powershell
python -B -X utf8 -m unittest discover -s tests -p "test_workbench*.py"
node --test tests/*.test.mjs
python -B -X utf8 -m tests.workbench_bench.protocol
python -B -X utf8 -m tests.workbench_bench.continuity
node tests/workbench_bench/native_wallclock.mjs --lease --https
$dir = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
npm.cmd install --prefix $dir --no-audit --no-fund playwright-core@1.56.1
foreach ($name in 'parity','public_events','branch','composer','reply','conversation','navigation','file_preview') {
  node "tests/workbench_bench/$name.mjs" $dir
}
node tests/workbench_bench/host_delivery.mjs $dir --live
npx.cmd wrangler@4.164.0 d1 migrations apply DB --local --persist-to "$dir/d1"
npx.cmd wrangler@4.164.0 d1 execute DB --local --persist-to "$dir/d1" --command "SELECT count(*) FROM d1_migrations; PRAGMA foreign_key_check; PRAGMA quick_check;"
npx.cmd wrangler@4.164.0 pages functions build functions --outfile "$dir/functions.js"
```
