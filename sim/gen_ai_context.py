#!/usr/bin/env python3
"""生成第四宇宙世界观与机制速查 AI 上下文。

上下文收录生物学的完整设定、角色名单，并附机制速查：道纹、遗物、
法术与已实装地区各取名称与一行效果（外派 AI 不知道具体道纹与
遗物就会胡说八道）。速查不替代原文——精确数值、边界与结算规则仍按需查询。

AI_CONTEXT.md 是生成文件，不是新的规则事实源。修改来源后运行本脚本；使用 --check
只检查生成物与当前来源是否逐字一致。
"""
from __future__ import annotations

import argparse
import hashlib
import posixpath
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.document_sources import AI_CONTEXT_FILE, AI_CONTEXT_HTML_FILE  # noqa: E402

OUTPUT = ROOT / AI_CONTEXT_FILE
OUTPUT_HTML = ROOT / AI_CONTEXT_HTML_FILE

# 未实现 / 草案 / 占位字样：命中即视为未来规划，整条（标题或段落单元）剔除。
FUTURE_WORDS: tuple[str, ...] = ("草案", "未实现", "未接入", "尚未接入", "占位", "待补")

# 所有来源共用的禁用短语：生成链路、一致性测试与数据表字段说明，不属于文字内容。
GLOBAL_DROP_PHRASES: tuple[str, ...] = (
    "AI_CONTEXT",
    "gen_rules",
    "gen_ai_context",
    "gen_daowen_index",
    "data/rules",
    "一致性测试",
    "引擎解析",
    "阈值算法",
    "进度口径",
    "死因文案",
    "重新生成本文件",
    "可读性镜像",
)

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
NUMERAL_RE = re.compile(r"^[一二三四五六七八九十]+、.+$")
UNIT_START_RE = re.compile(
    r"^\s*(?:#{1,6}\s|[-*+]\s|\d+[.、)]|>|\||[一二三四五六七八九十]+、)"
)
# 未加反引号的代码标识符（如 use_daowen、targets）。单字母数学变量（R_i、T_i）属于规则公式，不算。
CODE_IDENTIFIER_RE = r"[a-z]{2,}_[a-z_]+"
LINK_RE = re.compile(r"\[([^\[\]\n]+)\]\(([^()\s\n]+)\)")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


@dataclass(frozen=True)
class ContextSource:
    """一个需要嵌入 AI_CONTEXT 的规范源（及其剔除规则）。"""

    role: str
    path: Path
    drop_headings: tuple[str, ...] = ()
    keep_headings: tuple[str, ...] | None = None
    drop_preamble: bool = False
    drop_phrases: tuple[str, ...] = ()

    @property
    def relative_path(self) -> str:
        return self.path.relative_to(ROOT).as_posix()


@dataclass(frozen=True)
class DigestSource:
    """机制速查来源：从既有索引摘取名称与一行效果，不打包原文全文。"""

    role: str
    path: str
    extractor: Callable[[Path, str], str]
    drop_phrases: tuple[str, ...] = ()
    count_label: str | None = None


def context_sources() -> list[ContextSource]:
    """嵌入生物学完整设定；其他机制按需查询或使用速查。

    完整规则、副本机制与战报不批量打包；机制速查见 digest_sources()。
    """
    return [
        ContextSource(
            "世界观正典",
            ROOT / "世界观.md",
            keep_headings=("《生物学》",),
            drop_headings=("收录规则", "待核查区", "正文区"),
            drop_phrases=("战报正文区", "待核查区", "独立性声明", "战报.md", "收录规则", "不随引擎数值调整"),
        ),
    ]

def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ==================== 机制速查：结构化摘取 ====================

_SECTION_RE = re.compile(r"^##\s+(.*\S)\s*$")
_SUBSECTION_RE = re.compile(r"^###\s+(.*\S)\s*$")
_RELIC_CHAPTERS = ("遗物池", "事件遗物", "怪物自带遗物", "血族遗物", "龙族遗物", "有耐久的遗物", "副本专属遗物")


def _read_raw(root: Path, relpath: str) -> str:
    """读取速查来源；目录来源按文件名排序拼接（跳过下划线开头的模板）。"""
    path = root / relpath
    if path.is_dir():
        files = sorted(p for p in path.glob("*.md") if not p.name.startswith("_"))
        return "\n\n".join(
            f"# {p.name}\n{p.read_text(encoding='utf-8')}" for p in files)
    return path.read_text(encoding="utf-8")


def _clean_extracted(text: str, drop_phrases: tuple[str, ...]) -> str:
    out: list[str] = []
    for line in text.splitlines():
        cleaned = _clean_unit(line, drop_phrases)
        if cleaned is not None:
            out.append(cleaned)
    return "\n".join(out)


def _table_rows(raw: str, chapter: str) -> list[list[str]]:
    match = re.search(
        rf"^##\s+{re.escape(chapter)}\s*$(?P<body>.*?)(?=^##\s|\Z)",
        raw, re.MULTILINE | re.DOTALL)
    if not match:
        return []
    rows: list[list[str]] = []
    for line in match.group("body").splitlines():
        text = line.strip()
        if not text.startswith("|"):
            continue
        cells = [cell.strip() for cell in text.strip("|").split("|")]
        if not cells or set(cells[0]) <= {"-", ":", " "}:
            continue
        rows.append(cells)
    return rows


def _extract_daowen(root: Path, relpath: str, xiantian: bool | None) -> str:
    """道纹速查：每条约「名称：一行效果」；未实现章节整体跳过。

    xiantian=True 只取先天道纹章，False 只取后天（通用与副本专属），None 取全部。
    """
    lines = _read_raw(root, relpath).splitlines()
    out: list[str] = []
    chapter = ""
    for index, line in enumerate(lines):
        section = _SECTION_RE.match(line)
        if section:
            chapter = section.group(1)
            continue
        heading = _SUBSECTION_RE.match(line)
        if not heading or any(word in chapter for word in FUTURE_WORDS):
            continue
        if xiantian is not None and xiantian != ("先天道纹" in chapter):
            continue
        j = index + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j >= len(lines):
            continue
        effect = lines[j].strip()
        meta = lines[j+1].strip() if j+1<len(lines) else ""
        if "执行状态：" in meta and any(word in meta for word in FUTURE_WORDS):
            continue
        name = heading.group(1)
        named = f"{name}X："
        if effect.startswith(f"{name} X："):
            out.append(effect)
        elif effect.startswith(named):
            # 现行索引条目以道纹名开头（「杀伐X：支付：…」），速查行沿用「名：效果」旧格式。
            out.append(f"{name}：{effect[len(named):]}")
        elif effect.startswith("X："):
            out.append(f"{name}：{effect[2:]}")
        elif effect.startswith("X（"):
            out.append(f"{name}：{effect[1:]}")
    return "\n".join(out)


def extract_daowen(root: Path, relpath: str) -> str:
    """全部道纹速查行（兼容旧调用）。"""
    return _extract_daowen(root, relpath, None)


def extract_daowen_xiantian(root: Path, relpath: str) -> str:
    """先天道纹速查行。"""
    return _extract_daowen(root, relpath, True)


def extract_daowen_houtian(root: Path, relpath: str) -> str:
    """后天道纹速查行（含通用核心与各副本专属）。"""
    return _extract_daowen(root, relpath, False)


# 《死者之书》「## 规则」节中收进 AI_CONTEXT 特殊事件单列的事件（书中顺序）：
# 致死三事件（迷失/癌变/凡庸）+ 非致死事件（雕塑/走马灯/还债/进化/最终的冠冕/救赎/初拥之夜）。
SPECIAL_EVENT_NAMES_ORDERED: tuple[str, ...] = (
    "迷失", "癌变", "凡庸", "雕塑", "走马灯", "还债", "进化", "最终的冠冕", "救赎", "初拥之夜",
)


def extract_special_events(root: Path, relpath: str) -> str:
    """特殊事件单列：《死者之书》「## 规则」节 SPECIAL_EVENT_NAMES_ORDERED 十事件正文。"""
    raw = _read_raw(root, relpath)
    rule_match = re.search(r"^##\s+规则\s*$", raw, re.MULTILINE)
    if not rule_match:
        return ""
    section = raw[rule_match.end():]
    out: list[str] = []
    for name in SPECIAL_EVENT_NAMES_ORDERED:
        m = re.search(
            rf"^###\s+？？？·特殊事件·{re.escape(name)}\s*$"
            r"(?P<body>.*?)(?=^###\s|^##\s|\Z)",
            section, re.MULTILINE | re.DOTALL)
        if not m:
            continue
        body = "\n".join(
            line.strip() for line in m.group("body").splitlines() if line.strip())
        out.append(f"### ？？？·特殊事件·{name}\n{body}")
    return "\n\n".join(out)


def extract_actions(root: Path, relpath: str) -> str:
    """行动速查：整段照录《规则正文》「战斗行动」节。

    AI 上下文必须能回答「这一手怎么打」，不能只列道纹名。
    条文只有一处正文（规则正文·战斗行动），这里整段摘录，不另写一份口径。
    """
    raw = _read_raw(root, relpath)
    match = re.search(
        r"^###\s+战斗行动\s*$(?P<body>.*?)(?=^###\s|^##\s|\Z)",
        raw, re.MULTILINE | re.DOTALL)
    if not match:
        return ""
    return "\n".join(line.strip() for line in match.group("body").splitlines()
                     if line.strip())


def extract_relics(root: Path, relpath: str) -> str:
    """物品速查：遗物（含耐久与专属物品）；占位条目及分类标题跳过。"""
    lines = _read_raw(root, relpath).splitlines()
    out: list[str] = []
    chapter = ""
    for index, line in enumerate(lines):
        section = _SECTION_RE.match(line)
        if section:
            chapter = section.group(1)
            continue
        heading = _SUBSECTION_RE.match(line)
        if not heading or not any(key in chapter for key in _RELIC_CHAPTERS):
            continue
        name = heading.group(1)
        if name == "扭曲都市废墟设施工具库":
            continue
        if "?" in name or "占位" in name:
            continue
        parts: list[str] = []
        j = index + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        while j < len(lines) and len(parts) < 2:
            text = lines[j].strip()
            if not text or text.startswith("#") or text.startswith(">"):
                break
            parts.append(text)
            j += 1
        if parts:
            out.append(f"{name}：" + "".join(parts))
    return "\n".join(out)


def extract_spells(root: Path, relpath: str) -> str:
    """法术速查：法术大全表格 → 每式一行（所需道纹与生效流程）。"""
    rows = _table_rows(_read_raw(root, relpath), "三、法术大全")
    out = [
        f"{cells[0]}：所需道纹 {cells[1]}｜{cells[3]}"
        for cells in rows if len(cells) >= 4 and cells[0] != "法术"
    ]
    return "\n".join(out)


def extract_regions(root: Path, relpath: str) -> str:
    """地区速查：只列已实装地区（草案地区不进入游戏流程）。

    任务单一（2026-12-29）：地区不再登记阶级，表为
    ``| 地区 | 属性点 | 道纹数量 | 文档 |``；属性点只是地区元数据，
    实战怪物面板由点数公式决定。
    """
    rows = _table_rows(_read_raw(root, relpath), "已实装地区")
    out = [
        f"{cells[0]}（属性点{cells[1]}，道纹{cells[2]}）"
        for cells in rows if len(cells) >= 3 and cells[0] != "地区"
    ]
    return "\n".join(out)


def extract_roster(root: Path, relpath: str) -> str:
    """角色名单：只取每人记忆档的身份一行；完整记忆是独立文件，不在此汇总。"""
    directory = root / relpath
    if not directory.is_dir():
        return ""
    out: list[str] = []
    for path in sorted(directory.glob("*.md")):
        if path.name.startswith("_"):
            continue
        name = path.stem
        text = path.read_text(encoding="utf-8")
        identity = next(
            (line.split("：", 1)[1].strip()
             for line in text.splitlines()
             if line.startswith("- 身份：") and "：" in line),
            "")
        out.append(f"{name}：{identity}" if identity else f"{name}：身份待录")
    return "\n".join(out)


def digest_sources() -> list[DigestSource]:
    """机制速查与角色名单：只摘名称与一行效果，供外部 AI 避免凭空编造。"""
    return [
        DigestSource("机制速查·行动", "规则正文.md", extract_actions),
        DigestSource("机制速查·道纹·先天", "全道纹索引.md", extract_daowen_xiantian, count_label="条"),
        DigestSource("机制速查·道纹·后天", "全道纹索引.md", extract_daowen_houtian, count_label="条"),
        DigestSource("机制速查·物品", "物品索引.md", extract_relics, count_label="件"),
        DigestSource("机制速查·法术", "法术索引.md", extract_spells, count_label="式"),
        DigestSource("机制速查·副本", "副本索引.md", extract_regions, count_label="个"),
        DigestSource("角色名单（只列身份，不含记忆）", "角色记忆", extract_roster, count_label="人"),
        DigestSource("特殊事件（单列）", "死者之书.md", extract_special_events),
    ]


def context_blocks() -> list[tuple[str, str, str, str]]:
    """全部来源块：(角色, 相对路径, 过滤后正文, 原始文本哈希)。"""
    sources = context_sources()
    digests = digest_sources()
    included = frozenset([source.relative_path for source in sources] +
                         [digest.path for digest in digests])
    loaded: list[tuple[str, str, str, str]] = []
    for source in sources:
        raw = source.path.read_text(encoding="utf-8").rstrip()
        loaded.append((source.role, source.relative_path,
                       distill_source(source, included), _digest(raw)))
    for digest in digests:
        raw = _read_raw(ROOT, digest.path)
        body = _clean_extracted(digest.extractor(ROOT, digest.path), digest.drop_phrases)
        if not body:
            body = "（暂无）"
        elif digest.count_label:
            body = f"（共 {len(body.splitlines())} {digest.count_label}）\n{body}"
        loaded.append((digest.role, digest.path, body, _digest(raw)))
    return loaded


SPECIAL_EVENT_NAMES: tuple[str, ...] = SPECIAL_EVENT_NAMES_ORDERED


def build_glossary() -> dict[str, str]:
    """关键词 → 释义：道纹速查行、规则正文词条与特殊事件名。"""
    glossary: dict[str, str] = {}
    for line in extract_daowen(ROOT, "全道纹索引.md").splitlines():
        if "：" not in line:
            continue
        name, gloss = line.split("：", 1)
        name = name.strip().removesuffix("X").strip()
        if 2 <= len(name) <= 20 and name not in glossary:
            glossary[name] = gloss.strip()
    rules = _read_raw(ROOT, "规则正文.md")
    for match in re.finditer(r"\*\*([^*:\n]{1,20})\*\*[：:]\s*([^\n]*)", rules):
        name = match.group(1).strip()
        if name.endswith("X") and len(name) > 2:
            name = name[:-1]  # **法力X** 之类：键名去掉变量尾缀 X
        if 2 <= len(name) <= 20 and name != "X":
            glossary.setdefault(name, match.group(2).strip())
    for name in SPECIAL_EVENT_NAMES:
        glossary.setdefault(name, "特殊事件，正文见特殊事件单列。")
    return {k: v.replace("`", "").replace("\n", " ") for k, v in glossary.items()}


def _linkify(body: str, glossary: dict[str, str]) -> str:
    """把正文里的关键词包成站内释义链接：[名](#gloss-名)（标题行与已有链接行跳过）。"""
    keys = sorted((k for k in glossary if len(k) >= 2), key=len, reverse=True)
    if not keys or not body:
        return body
    pattern = re.compile("(" + "|".join(re.escape(k) for k in keys) + ")")

    def repl(match: re.Match[str]) -> str:
        return f"[{match.group(1)}](#gloss-{match.group(1)})"

    out: list[str] = []
    for line in body.splitlines():
        if line.lstrip().startswith("#") or "](" in line:
            out.append(line)
            continue
        out.append(pattern.sub(repl, line))
    return "\n".join(out)


def _safe_fence(text: str) -> str:
    """返回比正文任何连续反引号都长的 fenced-code 分隔符（保持区块完整）。"""
    longest = max((len(match.group(0)) for match in re.finditer(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _level(line: str) -> int | None:
    """标题层级：Markdown 标题为 # 数；中文序号行（「六、…」）视作二级边界。"""
    match = HEADING_RE.match(line)
    if match:
        return len(match.group(1))
    if NUMERAL_RE.match(line) and len(line) <= 40:
        return 2
    return None


def _title(line: str) -> str:
    match = HEADING_RE.match(line)
    return match.group(2).strip() if match else line.strip()


def _strip_fences(lines: list[str]) -> list[str]:
    out: list[str] = []
    fence: str | None = None
    for line in lines:
        match = FENCE_RE.match(line)
        if fence is None:
            if match:
                fence = match.group(1)
                continue
            out.append(line)
        elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
            fence = None
    return out


def _keep_sections(lines: list[str], titles: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        level = _level(lines[i])
        if level is not None and _title(lines[i]) in titles:
            j = i + 1
            while j < n and not (_level(lines[j]) is not None and _level(lines[j]) <= level):
                j += 1
            out.extend(lines[i:j])
            i = j
        else:
            i += 1
    return out


def _drop_sections(lines: list[str], titles: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        level = _level(lines[i])
        if level is not None and _title(lines[i]) in titles:
            j = i + 1
            while j < n and not (_level(lines[j]) is not None and _level(lines[j]) <= level):
                j += 1
            i = j
        else:
            out.append(lines[i])
            i += 1
    return out


def _drop_preamble(lines: list[str]) -> list[str]:
    first = next((i for i, line in enumerate(lines) if line.startswith("## ")), len(lines))
    head = [line for line in lines[:first] if line.startswith("# ")]
    return head + [""] + lines[first:] if head else lines[first:]


def _drop_future_leaf_blocks(lines: list[str]) -> list[str]:
    """三级及以下标题的条目若含未实现/草案/占位字样，整条（含标题）剔除。"""
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        match = HEADING_RE.match(lines[i])
        if match and len(match.group(1)) >= 3:
            j = i + 1
            while j < n and _level(lines[j]) is None:
                j += 1
            block = "\n".join(lines[i:j])
            if any(word in block for word in FUTURE_WORDS):
                i = j
                continue
        out.append(lines[i])
        i += 1
    return out


SENTENCE_END_RE = re.compile(r"[。！？；]\s*$")


def _group_units(lines: list[str]) -> list[list[str] | None]:
    """把行切成段落单元；空行记为 None（段落分隔）。

    单元在空行、列表/标题/表格起始行、以及句末标点（。！？；）之后断开，使一句含代码时
    只剔除该句，而不连带同段的其他规则句。
    """
    units: list[list[str] | None] = []
    current: list[str] | None = None
    for line in lines:
        if not line.strip():
            units.append(None)
            current = None
        elif current is None or UNIT_START_RE.match(line) or SENTENCE_END_RE.search(current[-1]):
            current = [line]
            units.append(current)
        else:
            current.append(line)
    return units


def _is_prose_span(span: str) -> bool:
    """纯中文/符号文字（无 ASCII 字母数字与代码符号）才算可保留的正文。"""
    return bool(span.strip()) and not re.search(r"[A-Za-z0-9_=<>{}\"'/\\|.+*#%@`]", span)


def _clean_unit(text: str, drop_phrases: tuple[str, ...]) -> str | None:
    """处理一个段落单元：含代码则整体剔除；纯文字行内代码去掉反引号；命中禁用词则剔除。"""

    def paren(match: re.Match[str]) -> str:
        return match.group(0) if _is_prose_span(match.group(1)) else ""

    if re.fullmatch(r"\s*>?\s*", text):
        return None
    text = re.sub(r"[（(]\s*`([^`\n]+)`\s*[）)]", paren, text)
    spans = re.findall(r"`([^`\n]+)`", text)
    if any(not _is_prose_span(span) for span in spans):
        return None
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    if re.search(CODE_IDENTIFIER_RE, text):
        return None
    if any(word in text for word in FUTURE_WORDS):
        return None
    if any(phrase in text for phrase in GLOBAL_DROP_PHRASES + drop_phrases):
        return None
    return text


def _resolve_links(text: str, source_rel: str, included: frozenset[str]) -> str:
    """指向已收录文件的链接保留；指向未收录文件（README、报告、被剔除的源）的降为文字。"""

    def repl(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        if re.match(r"^[a-z]+://", target):
            return match.group(0)
        path_part = target.split("#", 1)[0]
        if not path_part:
            return label
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_rel), path_part))
        return match.group(0) if resolved in included else label

    return LINK_RE.sub(repl, text)


def distill_source(source: ContextSource, included: frozenset[str]) -> str:
    """按 ContextSource 的规则生成过滤后的正文（纯函数，供生成与测试共用）。"""
    raw = source.path.read_text(encoding="utf-8").rstrip()
    lines = _strip_fences(raw.splitlines())
    if source.keep_headings is not None:
        lines = _keep_sections(lines, source.keep_headings)
    if source.drop_preamble:
        lines = _drop_preamble(lines)
    lines = _drop_sections(lines, source.drop_headings)
    lines = _drop_future_leaf_blocks(lines)

    out: list[str] = []
    for unit in _group_units(lines):
        if unit is None:
            if out and out[-1] != "":
                out.append("")
            continue
        cleaned = _clean_unit("\n".join(unit), source.drop_phrases)
        if cleaned is not None:
            out.extend(cleaned.split("\n"))

    text = "\n".join(out).strip()
    text = _resolve_links(text, source.relative_path, included)
    return re.sub(r"\n{3,}", "\n\n", text)


def render_context() -> str:
    """渲染全文；纯函数、无时间戳，保证 --check 可以逐字比较。"""
    for source in context_sources():
        if not source.path.is_file():
            raise FileNotFoundError(f"AI_CONTEXT 来源不存在：{source.relative_path}")
    loaded = context_blocks()

    lines = [
        "# 第四宇宙 · AI 上下文",
        "",
        "> **生成文件，禁止手改。** 源文件变更后运行 `python3 sim/gen_ai_context.py`；",
        "> 只检查一致性则运行 `python3 sim/gen_ai_context.py --check`。",
        ">",
        "> 此文件是世界观与机制速查上下文，供只抓取一个 raw URL 的外部 AI 使用。",
        "> 它提供生物学的完整世界观设定、角色名单，并附机制速查：战斗行动、道纹、遗物、法术与已实装地区。",
        "> 速查只保证名称与效果方向；精确数值、边界与结算规则仍以对应原文为准，按需查询。",
        "> 本文件不是新的规则事实源，也不改变角色记忆与规则正本之间的优先级。",
        "",
        "## 使用契约（先读）",
        "",
        "1. **设定优先级**：现行正式设定优先；涉及精确结算时，必须按需查询《规则正文》及对应机制原文，不得把本文件当作完整规则。",
                "2. **角色记忆不等于客观规则**：角色可能误解、遗漏或持有过时认知；记忆中的说法可作为叙事事实，但不能覆盖规则正本。",
        "3. **最小必要规则**：只把理解剧情所需的稳定原则放在这里。世界遵循因果而非宿命，选择会带来后果，力量与解法可能伴随代价；具体数值、触发条件、目标限制和时序按需查原文。",
        "4. **死者之书的遗言不是规则**：遗言可能属于具体角色且可能有真假；不能把角色遗言自动当成客观规则。",
        "5. **副本状态要区分**：故事中提到的副本、能力或线索不自动证明其机制已实现；涉及副本规则时，按需查询对应副本文档。",
        "",
        "## 单文件范围",
        "",
        f"- 已收录 {len(loaded)} 份来源：世界观正典、机制速查（行动/道纹·先天/道纹·后天/遗物/法术/副本）、特殊事件单列与角色名单。",
        "- 不整批收录：通用规则正文、完整推演规范、副本机制细节与怪物池、战报、代码和开发资料。",
        "- 来源区块附原始文件 SHA-256 指纹，便于判断内容是否过期；区块正文经过筛选，**不得**反写来源。",
        "",
        "## 来源目录与校验指纹",
        "",
        "| # | 角色 | 原始文件 | SHA-256 |",
        "| --- | --- | --- | --- |",
    ]
    for index, (role, relative_path, _, digest) in enumerate(loaded, 1):
        # 目录来源（角色名单）不生成 Markdown 链接：仓内校验器只校验文件级链接。
        target = (f"{relative_path}/（目录）" if (ROOT / relative_path).is_dir()
                  else f"[{relative_path}]({relative_path})")
        lines.append(f"| {index} | {role} | {target} | `{digest}` |")

    lines.extend(["", "## 目录（跳转）", ""])
    for index, (role, relative_path, _, _) in enumerate(loaded, 1):
        lines.append(f"- [来源 {index}：{role}](#src{index})（`{relative_path}`）")
    lines.extend([
        "",
        "## 打包正文",
        "",
        "> 每一块为来源文件经过滤后的文字；机制速查为结构化摘录，不是原文全文（战斗行动为整段照录）。",
        "> 正文中的关键词链接到文末「释义」节；目录可跳转到各来源块。",
    ])
    glossary = build_glossary()
    for index, (role, relative_path, body, digest) in enumerate(loaded, 1):
        lines.extend([
            "", f'<a id="src{index}"></a>', "", f"### 来源 {index}：{role}", "",
            f"- 路径：`{relative_path}`",
            f"- SHA-256：`{digest}`", "",
            _linkify(body, glossary),
        ])
    lines.extend(["", "## 释义", "", "关键词 → 释义（道纹、规则词条与特殊事件）。", ""])
    for name in sorted(glossary):
        lines.append(f'<a id="gloss-{name}"></a>')
        lines.append(f"- **{name}**：{glossary[name]}")
    return "\n".join(lines).rstrip() + "\n"


def _md_to_html_fragment(markdown_text: str, glossary: dict[str, str]) -> str:
    """极简 Markdown→HTML：标题、段落、无序列表、行内加粗/代码/链接。"""
    import html as _html

    linked = _linkify(markdown_text, glossary)

    def inline(s: str) -> str:
        esc = _html.escape(s, quote=False)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', esc)
        return esc

    out: list[str] = []
    in_list = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in linked.splitlines():
        line = raw.strip()
        if not line:
            close_list()
            continue
        head = re.match(r"^(#{1,6})\s+(.*)$", line)
        if head:
            close_list()
            lvl = min(len(head.group(1)) + 1, 6)
            title = head.group(2).strip()
            aid = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", title).strip("-") or "x"
            out.append(f'<h{lvl} id="{_html.escape(aid, quote=True)}">{inline(title)}</h{lvl}>')
            continue
        if line.startswith(("- ", "* ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(line[2:].strip())}</li>")
            continue
        close_list()
        out.append(f"<p>{inline(line)}</p>")
    close_list()
    return "\n".join(out)


def render_html() -> str:
    """网页首页：左侧目录（手机默认收起）、关键词点开释义弹窗；与 AI_CONTEXT.md 同源同脚本。"""
    import html as _html

    loaded = context_blocks()
    glossary = build_glossary()
    toc = "".join(
        f'<a href="#src{i}">{_html.escape(role)}</a>'
        for i, (role, _p, _b, _d) in enumerate(loaded, 1)
    ) + '<a href="#glossary">释义</a>'
    sections = []
    for i, (role, relative_path, body, _digest) in enumerate(loaded, 1):
        frag = _md_to_html_fragment(body, glossary)
        sections.append(
            f'<section id="src{i}"><h2>{_html.escape(role)}</h2>'
            f'<p class="src">来源：<code>{_html.escape(relative_path)}</code></p>{frag}</section>'
        )
    gloss_items = "".join(
        f'<div class="gloss" id="gloss-{_html.escape(name, quote=True)}">'
        f"<strong>{_html.escape(name)}</strong>：{_html.escape(gloss)}</div>"
        for name, gloss in sorted(glossary.items())
    )
    css = (
        ":root{color-scheme:light dark}"
        "*{box-sizing:border-box}"
        "body{margin:0;font:16px/1.7 system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif}"
        ".layout{display:flex;min-height:100vh}"
        "aside{width:230px;flex:0 0 230px;border-right:1px solid #8884;padding:16px;"
        "position:sticky;top:0;height:100vh;overflow:auto}"
        "aside a{display:block;padding:6px 8px;color:inherit;text-decoration:none;border-radius:6px}"
        "aside a:hover{background:#8882}"
        "main{flex:1;padding:20px 28px;min-width:0}"
        "section{margin:0 0 40px}.src{opacity:.7;font-size:.9em}"
        "a{color:#2563eb}code{background:#8882;padding:1px 5px;border-radius:4px}"
        ".gloss{display:none}"
        "dialog.gloss-dialog{border:1px solid #8888;border-radius:10px;max-width:560px;width:92vw;padding:18px 20px}"
        "dialog.gloss-dialog::backdrop{background:rgba(0,0,0,.45)}"
        "button{cursor:pointer}"
        "@media (max-width:760px){aside{display:none}"
        "aside.open{display:block;position:fixed;z-index:30;background:canvas;box-shadow:0 0 24px rgba(0,0,0,.3)}"
        "main{padding:16px}}"
    )
    js = (
        "document.querySelectorAll('a[href^=\"#gloss-\"]').forEach(a=>a.addEventListener('click',e=>{"
        "const id=a.getAttribute('href').slice(1);const el=document.getElementById(id);if(!el)return;"
        "e.preventDefault();"
        "document.getElementById('gloss-title').textContent=id.replace('gloss-','');"
        "document.getElementById('gloss-body').innerHTML=el.innerHTML;"
        "const dlg=document.getElementById('gloss-dialog');"
        "if(dlg.showModal)dlg.showModal();else dlg.setAttribute('open','');}));"
        "const m=document.getElementById('menu');"
        "if(m)m.addEventListener('click',()=>document.getElementById('toc').classList.toggle('open'));"
        "document.querySelectorAll('#toc a').forEach(a=>a.addEventListener('click',"
        "()=>document.getElementById('toc').classList.remove('open')));"
    )
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>通用规则 · 规则首页</title>\n"
        f"<style>{css}</style>\n</head>\n<body>\n"
        "<button id=\"menu\" type=\"button\">目录</button>\n"
        "<div class=\"layout\">\n"
        f"<aside id=\"toc\"><nav>{toc}</nav></aside>\n"
        "<main>\n<h1>通用规则</h1>\n"
        "<p>本页与 <code>AI_CONTEXT.md</code> 由同一脚本生成：改任一源头、重新生成后两份一起变。"
        "点关键词弹出释义；左侧目录在手机上默认收起，点「目录」打开。</p>\n"
        + "\n".join(sections) + "\n"
        "<section id=\"glossary\"><h2>释义</h2>"
        "<p>关键词 → 释义（道纹、规则词条与特殊事件）。</p>"
        f"{gloss_items}</section>\n"
        "</main>\n</div>\n"
        "<dialog id=\"gloss-dialog\" class=\"gloss-dialog\"><h3 id=\"gloss-title\"></h3>"
        "<div id=\"gloss-body\"></div>"
        "<form method=\"dialog\"><button>关闭</button></form></dialog>\n"
        f"<script>{js}</script>\n</body>\n</html>\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="检查生成物，不写文件")
    parser.add_argument("--output", default=None, help="Markdown 输出路径（默认 AI_CONTEXT.md）")
    parser.add_argument("--output-html", default=None, help="HTML 输出路径（默认 index.html）")
    args = parser.parse_args(argv)
    out_md = Path(args.output) if args.output else OUTPUT
    out_html = Path(args.output_html) if args.output_html else OUTPUT_HTML
    rendered = render_context()
    rendered_html = render_html()
    if args.check:
        stale = [
            str(p) for p, expected in ((out_md, rendered), (out_html, rendered_html))
            if not p.is_file() or p.read_text(encoding="utf-8") != expected
        ]
        if stale:
            print(f"与来源不一致：{'、'.join(stale)}，请运行 python3 sim/gen_ai_context.py", file=sys.stderr)
            return 1
        print("AI_CONTEXT.md 与 index.html is up to date")
        return 0
    out_md.write_text(rendered, encoding="utf-8")
    out_html.write_text(rendered_html, encoding="utf-8")
    print(f"written {out_md}: {len(rendered.encode('utf-8')):,} bytes")
    print(f"written {out_html}: {len(rendered_html.encode('utf-8')):,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
