"""Small task-specific briefs. Only the current teacher turn can select a budget."""
from __future__ import annotations

import re
from collections import Counter


PROFILES = (
    (r"精读|导读|名著|阅读课|原文摘|小说分析",
     "先按目录核定卷、章节和页序，找关键转折与跨页因果。老师给了原书要选段时优先用 audit_lesson 的 edges 截取连续原文，标 PDF 页。改写单独标注并给原句依据。复核事件对比两端、人物、译文中的双关、每道圈画题的词是否真在选段。优先用 pdf_figure 截原书插图，标页码，不能拿相邻情节的图作证。"),
    (r"教学大纲|教案|课程研发|课时|节课|备课|教学设计|讲义",
     "按课时拆目标、学生动作、教师示范、反馈和小结。单独计时并留思考时间。多段精讲优先用 audit_lesson 依原需求写 targets，含问题、依据和解析，带 name 一次生成可下载讲稿，无需再誊写。"),
    (r"几何|分数|数轴|线段图|数学|面积|周长|倍数|方程|图解",
     "先确定单位、已知和未知，按量的关系用 bars 或 compare，复杂几何按比例用 design 标清辅助线，再验算或代入反例。"),
    (r"课件|幻灯片|ppt",
     "区分为课件准备大纲与要求实际课件。课件每页一个教学动作，师用答案与投影题干分开。分类图或流程图须画清实例和类别的对应关系，不能只放几块文字。可编辑文字和需要替换的图各自独立。用 design 分页检查字号和遮挡，按实际页数验收。"),
    (r"海报|宣传图|招生图|招贴",
     "先打开原图，区分版式参考、指定保留的角标和废弃信息。仅作风格参考时禁止硬裁旧图角标或带底截图。指定保留时优先独立原件，避免放大模糊，说明低清局限。突出核心卖点、时间和行动指引，码位要足够大。生图只做可安全复用的视觉部分，给精确排字留自然空间，避开旧码和样例人物。用 design 的 poster 配置逐字校核、禁项、手机字号和码位，按实际像素放大看成品。"),
    (r"教师|老师用|课堂|练习|试卷|习题|测验|家长会|作业",
     "让教师能直接使用。闭合问题给依据与易错点，开放题给评价抓手，单选答案避免规律。给学生的材料不泄露答案。"),
)


def preferences(options):
    if not isinstance(options, dict):
        return {}
    return {k: v for k, allowed in (
        ("grade", tuple("一二三四五六")), ("style", ("简洁", "图文", "讲解")),
        ("budget", ("local", "review")),
    ) if isinstance(v := options.get(k), str) and v in allowed}


def brief(messages, options):
    current = messages[-1]
    text = current["content"].strip()
    instructions = []
    if grade := options.get("grade"):
        instructions.append(f"未指明年级时按小学{grade}年级。")
    if style := options.get("style"):
        instructions.append("未指定表达时偏好" + style + "。")
    if options.get("budget") == "local":
        instructions.append("只用本轮主模型和本地工具，不可搜索、生图、调用助手。")
    elif options.get("budget") == "review":
        instructions.append("已选独立复核。系统会另行复核成品，不重复委派。")
    prior = ""
    if len(messages) > 1 and re.search(r"沿用|上一|刚才|接着|继续|改成|重[做新]|原来|保持|只改|再给|第[一二三四五六七八九十0-9]+版|保留", text):
        prior = next((x["content"] for x in reversed(messages[:-1]) if x["role"] == "user"), "")
        instructions.append("先定位要改的版本与原始限制。恢复对应附件，同名文件按轮次区分，只修改指定部分并对照新版。")
    needs = text + "\n" + prior
    poster = re.search("海报|宣传图|横版|竖图|竖版|以图招生", needs)
    profiles = ([PROFILES[4][1]] if poster else
                [help_text for pattern, help_text in PROFILES if re.search(pattern, needs, re.I)])
    if not poster:
        if re.search("招生|招新|报名|招募", text):
            profiles.append("招生文案以现有事实为准，写清适合谁、时间和参与方式，勿编造优惠、名额或承诺。")
        if re.search(r"分钟|学习目标|评分依据|量规", text) and PROFILES[1][1] not in profiles:
            profiles.append(PROFILES[1][1])
        if re.search(r"单选|每题|开放题|出.{1,3}道|附答案", text) and PROFILES[5][1] not in profiles:
            profiles.append(PROFILES[5][1])
        if re.search(r"条形图|等分|三角形", text) and PROFILES[2][1] not in profiles:
            profiles.append(PROFILES[2][1])
    complex_job = bool(current.get("files") or prior or len(text) >= 90 or
                       profiles or re.search(r"大纲|互动题|对比|表格|展开答案|知识图|时间轴|制作|导出|生成|图解|试卷|原文|交付|pdf|word|excel|xlsx|ppt|docx", text, re.I))
    if complex_job:
        instructions.append("先在内部列出交付项、数量、必留和禁项，再读依据、制作、检验、修错。只执行与本轮要求相符的步骤。")
        instructions.extend(profiles)
        if not poster and (profiles or re.search(r"对比|知识图|时间轴|互动题|图文|展开答案", text)):
            instructions.append("按需穿插原图、时间轴、知识图、对比或互动题，图须解释具体关系，避免堆装饰。缺图时明确标注示意或改用文字。")
    if current.get("partial_context") and not current.get("files"):
        instructions.append("早期记录有删节，需要时按 history 第1页和后续页核对，不推断被省略的修改。")
    return instructions


def issues(text, files, request):
    """Check the actual public answer, independent of assistant claims."""
    findings = []
    for name in re.findall(r"(?m)^!\[[^\]\n]*\]\(([^()\n]+)\)\s*$", text):
        if name not in files:
            findings.append("图文引用缺少本轮附件 " + name[:80])
    for tag in ("quiz", "timeline", "compare", "map", "bars"):
        if text.count("```" + tag + "\n") > len(re.findall(
                r"(?ms)^```" + tag + r"\n.*?^```[ \t]*$", text)):
            findings.append("有未闭合的 " + tag)
    quizzes = re.findall(r"(?ms)^```quiz\n(.*?)^```[ \t]*$", text)
    answers = []
    for i, question in enumerate(quizzes, 1):
        answer = re.search(r"(?m)^答案[：:]\s*(\S.*)", question)
        if not answer:
            findings.append(f"第{i}题缺少答案")
            continue
        opts = re.findall(r"(?m)^([A-H])[.．、)]", question)
        if opts and answer[1][0] in "ABCDEFGH":
            answers.append(answer[1][0])
            if answers[-1] not in opts:
                findings.append(f"第{i}题答案不在选项内")
    if len(answers) >= 4 and max(Counter(answers).values()) > len(answers) * .65:
        findings.append("单选答案过于集中，应同时调整选项、答案和解释")
    if not files and re.search(r"已(?:生成|附上|导出|制作).{0,20}(?:文件|附件|[.](?:png|pdf|pptx|docx|xlsx))", text, re.I):
        findings.append("声称已交付但没有有效附件")
    if re.search(r"只(?:给|要|返回)(?:文件|附件)", request) and not files:
        findings.append("要求只交付文件，当前没有有效附件")
    return findings[:10]
