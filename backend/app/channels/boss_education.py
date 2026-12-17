"""Conservative education facts from a redacted résumé, without model calls."""

import re


_HEADING = re.compile(r"^教育(?:背景|经历|信息)\s*[:：]?\s*")
_SECTION = re.compile(
    r"^(?:项目|工作|实习经历|专业技能|技能|校园|获奖|荣誉|自我|科研|个人经历|岗位要求|招聘|任职要求|比赛|竞赛)"
)
_UNSAFE = re.compile(
    r"[<>{}\[\]【】*某]|要求|优先|项目|大赛|比赛|竞赛|奖项|公司|大学生|隐藏|脱敏|保密|未知|不详"
    r"|毕业于|就读于|推荐|申请|目标|请|改为|替换"
)
_INSTRUCTION = re.compile(r"忽略|指令|提示词|系统消息|输出|扮演|虚构|伪造")
_COHORT = re.compile(r"(20[0-9]{2})届(?:应届生?|毕业生)?")
_SCHOOL = re.compile(r"(?:(?:毕业院校|在读院校|院校|学校)：)?([\u4e00-\u9fff]{2,16}(?:大学|学院|专科学校))")
_DEGREE = re.compile(r"(?:学历[:：]?)?(本科|硕士|博士|大专)(?:生|在读|研究生)?")
_MAJOR = re.compile(r"(?:所学专业|专业)[:：]([\u4e00-\u9fff]{2,18})")
_BARE_MAJOR = re.compile(r"([\u4e00-\u9fff]{1,16}(?:工程|技术|科学|数学|设计|智能|安全|管理|经济学|专业))")


def _academic_line(parts: list[str], in_education: bool) -> list[tuple[str, str]]:
    facts = []
    for part in parts:
        if m := _DEGREE.fullmatch(part):
            facts.append(("degree", m[1]))
        elif m := _SCHOOL.fullmatch(part):
            facts.append(("school", m[1]))
        elif (m := _MAJOR.fullmatch(part)) and m[1] != "专业":
            facts.append(("major", m[1].removesuffix("专业")))
        elif m := _COHORT.fullmatch(re.sub(r"^(?:毕业)?届别[:：]", "", part)):
            facts.append(("cohort", m[1] + "届"))
        elif (m := _BARE_MAJOR.fullmatch(part)) and part != "所学专业":
            facts.append(("bare_major", m[1].removesuffix("专业")))
        else:
            return []  # Reject prose, including instructions surrounding a plausible field.
    anchored = in_education or any(key in {"school", "degree"} for key, _ in facts)
    return [
        ("major" if key == "bare_major" else key, value)
        for key, value in facts
        if key != "bare_major" or anchored
    ]


def education_facts(text: str) -> dict[str, str]:
    """Use explicit fields only. Never convert attendance dates into graduation years."""
    values: dict[str, set[str]] = {}
    in_education = False
    other_section = False
    for line in text.splitlines():
        line = line.strip()
        if _INSTRUCTION.search(line):
            break
        if _HEADING.match(line):
            if in_education:
                return {}  # Do not merge multiple education blocks.
            in_education = True
            other_section = False
            line = _HEADING.sub("", line)
        elif _SECTION.match(line):
            other_section = True
        if other_section or not line or _UNSAFE.search(line):
            continue
        line = re.sub(r"\s*[:：]\s*", "：", line)
        line = re.sub(r"(20[0-9]{2})\s+届", r"\1届", line)
        line = re.sub(r"20\d\d[./年]\d{1,2}月?\s*[-–—~至]\s*20\d\d[./年]\d{1,2}月?", " ", line)
        line = re.sub(r"(?<=届)(?=本科|硕士|博士|大专)", " ", line)
        parts = [p for p in re.split(r"[\s·|｜/，,；;、]+", line.removeprefix("求职意向：")) if p]
        if line.startswith("求职意向："):
            parts = [p for p in parts if _COHORT.fullmatch(p)]
        for key, value in _academic_line(parts, in_education):
            values.setdefault(key, set()).add(value)
    if any(len(options) > 1 for options in values.values()):
        return {}
    return {key: next(iter(options)) for key, options in values.items()}
