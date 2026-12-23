# 工作台离线评测

[真实运行范围与结果](../../artifacts/workbench-upgrade/report.md)单独记录。续改任务需在同一聊天提交，采集器应将前序任务编号写入 done.json 的 previous。缺字段时自动检查保留 null，需要另外核对文件版本。

所有命令从仓库根目录用 Conda base 运行。这里的代码只读取本机专用测试样本或创建合成数据，不登录、调用模型或请求站点。将 $duel 指向已授权的原四题专用目录，$run 设为新的本机评测目录。含原件的目录保留在仓库外。

~~~powershell
python -B -X utf8 -m unittest tests/test_workbench_benchmark.py
python -B -X utf8 -m tests.workbench_bench export "$run\input-set" --duel $duel
python -B -X utf8 -m tests.workbench_bench probe --duel $duel --out "$run\brief.json"
python -B -X utf8 -m tests.workbench_bench score "$duel\ledu" --source baseline --duel $duel --out "$run\scores"
python -B -X utf8 -m tests.workbench_bench score "$duel\direct" --source codex --duel $duel --out "$run\scores"
python -B -X utf8 -m tests.workbench_bench.lesson_check "$run\new\2"
python -B -X utf8 -m tests.workbench_bench.unseen "$run\unseen"
python -B -X utf8 -m tests.workbench_bench score "$run\unseen" --source fixture --out "$run\scores"
~~~

省略 --duel 时，导出和需求识别只运行新题 5–50。给出 --duel 时，从 tasks.json 和 input 的限定文件读取原四题，核对预留指纹，不使用 JSON 提供的文件路径。首次生成输出请使用新目录，避免覆盖旧记录。

可选的 lesson_check 单独读取已完成的第 2 题，复查公开正文及清单中的 Markdown 和文本文件，分开列出原文、改写、原创标注和可识别题量。只有选项与答案明确对应才统计单选字母。无标注、格式未覆盖或无法核实的内容显示“未知”。命令只输出统计，不修改旧分数，不核对 PDF 原文，也不能替代语义检查。

## 收集

导出的 tasks.json 仅含 id、prompt、files，修订题还含 previous。不要将含评审要求的 cases.py 发给模型。第 48 题接在 43 后，49 接在 48 后，50 接在 44 后。独立新题使用各自新对话。原专用 harness 在乐读一侧复用同一个聊天，若复测原始速度请保持其上下文顺序，并说明是否完全相同。

每次运行用单独根目录。每题用编号建文件夹，保存 UTF-8 的 回复.md、实际交付的附件和 done.json。下列示例代表无真实模型的工具回放。

~~~json
{
  "id": 8,
  "source": "fixture",
  "status": "completed",
  "files": [],
  "events": []
}
~~~

实际采集器沿用原始 harness 的 model、effort、claimMs、firstVisibleMs、downloadedMs，events 可含 event 为 warm 的 hit 布尔值和 event 为 tool_done 的 name、elapsed 毫秒数。每个 files 元素包含 name 与字节 size。修订题在确认使用指定的上版后写入 previous。终态支持 completed、failed、timeout、cancelled、driver_error，失败也须落盘。缺少记录的题只计入未覆盖，缺少时间一律留空。独立 Codex 采用原有 turn.durationMs。未记录冷暖时不能推断为冷启动。

## 同条件比较与盲评

~~~powershell
python -B -X utf8 -m tests.workbench_bench score "$run\new" --source optimized --duel $duel --out "$run\scores"
python -B -X utf8 -m tests.workbench_bench compare "$run\scores\baseline.json" "$run\scores\optimized.json" --out "$run\delta.json"
python -B -X utf8 -m tests.workbench_bench blind "$duel\ledu" "$run\new" "$duel\direct" --duel $duel --out "$run\blind"
~~~

正式环境另标 --environment production，真实官网样本需 --source web --environment official，型号不明保留 unknown。来源标签由采集者核实。比较按同题和同环境配对，只有模型、档位、预热和计时口径已知且相同、双方完成时才报告优化版减原版的毫秒差。比较前另核实原始输入、上下文、模型资源选项及并发条件。非同条件样本单列。每次采集分开保存，至少多轮复测后再概括速度。

本机 blind 只取所有来源共同完成的题，逐题随机打乱，回复里替换已知附件名。来源顺序编号独立保存在 key.json。仅在本机 review 下查看题目、成品和空白评分表。文件属性或正文自述仍可能透露身份，外发前须另行核对与授权。先独立记录缺陷位置和可观察证据，再揭晓来源。依据、内容、视觉和可直接使用程度分别按 0、1、2、3 记为不可用、大改、小改、可直接使用，不适用或未评留空。未经人工审阅不得自动赋分。

自动检查覆盖文字特征、部分 Markdown 结构、页码、引文、题数、排版尺寸及 Office/PDF 实际内容。未知格式需复核，不能因关键词命中断定事实、插图对应、教学质量或版面合格。新题回放在本机给定参数，只有工具执行和附件检查可以据此判断。[实测范围和样本局限](../../artifacts/workbench-upgrade/benchmark/report.md)
