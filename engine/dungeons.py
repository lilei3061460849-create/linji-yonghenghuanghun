"""地区文档清单加载器（任务单一 2026-12-29：「副本」对玩家改名「地区」）。

``副本索引.md`` 标题已改为「全地区索引」，同时登记已实装地区和规则草案；
运行时只加载已实装地区，草案仅参与文档完整性校验。函数与字段名保持
dungeon 拼写以免波及调用方，仅解析格式与用户可见文案按地区口径。
"""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INDEX = ROOT / "副本索引.md"

# 已实装地区保留数值元数据，供现有运行时和面板审计使用。
# 2026-12-29（任务单一）：地区不再有阶级，表头为 | 地区 | 属性点 | 道纹数量 | 文档 |；
# 兼容历史格式（带阶级列 / 查看副本）继续可读。
IMPLEMENTED_ROW = re.compile(
    r"^\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|"
    r"\s*\[查看(?:地区|副本)\]\(([^)]+)\)\s*\|\s*$"
)
# 历史格式（带阶级列）：| 副本 | 阶级 | 属性点 | 道纹数量 | 文档 |（2026-09-17 曾删
# 「数量总值」列；旧格式的总值列仅为兼容历史索引行而允许存在）。
IMPLEMENTED_ROW_LEGACY = re.compile(
    r"^\|\s*([^|]+?)\s*\|\s*(一阶|二阶|三阶|四阶|五阶)?\s*\|?\s*(\d+)\s*\|\s*(\d+)\s*\|"
    r"(?:\s*(\d+)\s*\|)?\s*\[查看副本\]\(([^)]+)\)\s*\|\s*$"
)
# 草案的属性点和机制尚未定稿，只登记状态和文档位置。
DRAFT_ROW = re.compile(
    r"^\|\s*([^|]+?)\s*\|\s*(未实现)\s*\|"
    r"\s*\[查看草案\]\(([^)]+)\)\s*\|\s*$"
)
# 历史草案格式（带阶级列）：| 副本 | 阶级 | 状态 | 文档 |。
DRAFT_ROW_LEGACY = re.compile(
    r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*(未实现)\s*\|"
    r"\s*\[查看草案\]\(([^)]+)\)\s*\|\s*$"
)
# 向后兼容原调用方引用的正则名称。
ROW = IMPLEMENTED_ROW


@dataclass(frozen=True)
class DungeonDocument:
    """索引中的一个地区文档条目；属性点元数据不决定怪物面板（实战走点数公式）。"""

    name: str
    tier: str
    status: str
    path: Path
    attribute_points: int | None = None
    daowen_count: int | None = None


def load_dungeon_manifest(index_path: str | Path = DEFAULT_INDEX) -> list[DungeonDocument]:
    """读取并校验全部副本文档，包括未实现草案。"""
    index = Path(index_path)
    entries: list[DungeonDocument] = []

    for line in index.read_text(encoding="utf-8").splitlines():
        implemented = IMPLEMENTED_ROW.match(line)
        if implemented:
            # 新格式：地区不再登记阶级，运行时口径一律「一阶」兼容旧字段。
            name, budget, count, target = implemented.groups()
            entries.append(DungeonDocument(
                name=name,
                tier="一阶",
                status="已实现",
                path=index.parent / target,
                attribute_points=int(budget),
                daowen_count=int(count),
            ))
            continue
        legacy = IMPLEMENTED_ROW_LEGACY.match(line)
        if legacy:
            # 历史格式：阶级列/总值列已废止，只为兼容历史索引行而继续可读。
            name, _tier, budget, count, _total, target = legacy.groups()
            entries.append(DungeonDocument(
                name=name,
                tier="一阶",
                status="已实现",
                path=index.parent / target,
                attribute_points=int(budget),
                daowen_count=int(count),
            ))
            continue

        draft = DRAFT_ROW.match(line)
        if draft:
            name, status, target = draft.groups()
            entries.append(DungeonDocument(
                name=name,
                tier="一阶",
                status=status,
                path=index.parent / target,
            ))
            continue
        draft_legacy = DRAFT_ROW_LEGACY.match(line)
        if draft_legacy:
            name, _tier, status, target = draft_legacy.groups()
            entries.append(DungeonDocument(
                name=name,
                tier=_tier or "一阶",
                status=status,
                path=index.parent / target,
            ))

    if not entries:
        raise ValueError("地区索引未包含有效地区表格条目")

    names = [entry.name for entry in entries]
    paths = [entry.path.resolve() for entry in entries]
    if len(names) != len(set(names)):
        raise ValueError("地区索引包含重复地区名称")
    if len(paths) != len(set(paths)):
        raise ValueError("地区索引包含重复地区文件链接")

    for entry in entries:
        if not entry.path.is_file():
            raise ValueError(f"地区索引链接的文件不存在：{entry.path}")
        text = entry.path.read_text(encoding="utf-8")
        if not text.startswith(f"# {entry.name}\n"):
            raise ValueError(f"地区文档标题与索引不一致：{entry.path}")

    return entries


def load_dungeon_documents(index_path: str | Path = DEFAULT_INDEX) -> dict[str, str]:
    """返回运行时可用的 ``{地区名: 正文}``；未实装草案不会进入运行时。"""
    entries = [entry for entry in load_dungeon_manifest(index_path) if entry.status == "已实现"]
    if not entries:
        raise ValueError("地区索引未包含已实装地区")
    return {entry.name: entry.path.read_text(encoding="utf-8") for entry in entries}
