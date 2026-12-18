"""道纹计算函数的显式注册契约。

`_registry` 仍保存“名字 → 计算函数”的兼容映射；这里只保存调用方需要的
元数据，不靠运行时函数签名推断 target 或额外输入。新增内容应通过
``DaoWenEngine.register_calculator`` 一次性声明这些字段。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


PER_CAST = "per_cast"
PER_HIT = "per_hit"
SELECTION_GRANULARITIES = frozenset({PER_CAST, PER_HIT})


@dataclass(frozen=True)
class DaoWenContract:
    """计算函数接收哪些输入，以及是否必须显式指定 [目标]。"""

    requires_target: bool = False
    inputs: tuple[str, ...] = ()
    selection: str = PER_CAST

    def __post_init__(self) -> None:
        if self.selection not in SELECTION_GRANULARITIES:
            raise ValueError(f"选中粒度必须是 per_cast/per_hit，收到：{self.selection!r}")

    def accepts(self, input_name: str) -> bool:
        return input_name in self.inputs


# 静态道纹的声明。derivatives/custom_resources 会在函数上附带同类
# ``__daowen_contract__``，因此这里不需要运行时 inspect.signature。
DECLARATIONS: dict[str, tuple[bool, tuple[str, ...]]] = {
    "杀伐": (True, ("target",)),
    "再生": (True, ("target",)),
    "庇护": (True, ("target",)),
    "脆弱": (True, ("target",)),
    "波及": (False, ()),
    "共罪": (False, ("targets",)),
    "血契": (True, ("target",)),
    "增殖": (True, ("target",)),
    "束缚": (True, ("target",)),
    "聚能": (False, ("caster", "attribute_points")),
    "召唤": (False, ("creation_mana_limit",)),
    "阴阳": (True, ("target", "hit_damages")),
    "化力": (True, ("target",)),
    "明灭": (True, ("target", "relic_names")),
    "操纵": (True, ("target",)),
    "饥饿": (True, ("target",)),
    "扭曲": (True, ("target",)),
    "淬火": (True, ("target",)),
    "炽热": (True, ("target",)),
    "熔化": (True, ("target",)),
    "锻造": (False, ()),
    "涌潮": (True, ("target",)),
    "迟滞": (True, ("target",)),
    "封印": (True, ("target",)),
    "怜悯": (True, ("target", "blocked_type")),
    "全力": (True, ("target",)),
    "强化": (True, ("target",)),
    "飞行": (False, ()),
    "唯一": (True, ("target",)),
    "净化": (True, ("target", "cost_choices")),
    "出土": (False, ()),
    "篡改": (True, ("target",)),
    "催化": (True, ("target",)),
    "不死": (True, ("target",)),
    "必中": (True, ("target",)),
    "弱化": (True, ("target",)),
    "破碎": (True, ("target",)),
    "逃离": (True, ("target", "enemy_top_mana_limit")),
    "压迫": (True, ("target",)),
    "变形": (True, ("target", "identity")),
    "超频": (False, ()),
    "萎缩": (True, ("target",)),
    "坏死": (True, ("target",)),
    "点金": (False, ()),
    "典当": (False, ()),
    "豪夺": (True, ("target",)),
    "烁金": (True, ("target",)),
    "交易": (False, ()),
    "假钞": (False, ()),
    "唤潮": (False, ()),
    "蜃景": (False, ()),
    "流动": (True, ("target",)),
    "遗忘": (True, ("target",)),
    "冰冻": (True, ("target",)),
    "大梦": (True, ("target",)),
    "沉溺": (True, ("target",)),
    "回响": (True, ("target", "status_index")),
    "凋零": (True, ("target",)),
    "勾魂": (True, ("target", "daowen_names")),
    "招魂": (False, ()),
    "真理": (True, ("target",)),
    "百炼": (True, ("target",)),
    "锈蚀": (True, ("target",)),
    "重铸": (True, ("target", "item_name")),
    "回炉": (True, ("target", "item_name")),
    "合体": (False, ()),
    "化尸": (True, ("target",)),
    "立冢": (True, ("target",)),
    "借尸": (True, ("target", "corpse_name")),
    "索取": (True, ("target", "resource_type")),
    "逆血": (True, ("target",)),
    "永生": (True, ("target",)),
    "初拥": (True, ("target",)),
    "感染": (True, ("target", "daowen_names")),
    "重演": (True, ("target", "replay_name")),
    "原初": (True, ("target",)),
    "病变": (True, ("target", "from_kind", "to_kind")),
    "断脉": (True, ("target",)),
    "自愈": (False, ()),
    "折年": (False, ()),
    "买命": (True, ("target",)),
    "疯长": (True, ("target",)),
    "冲击": (True, ("target",)),
    "连击": (True, ("target",)),
    "搏命": (False, ()),
    "呼唤": (False, ()),
    "燃命": (False, ()),
    "虚耗": (True, ("target",)),
}

CONTRACTS: dict[str, DaoWenContract] = {
    name: DaoWenContract(requires_target=declaration[0], inputs=declaration[1])
    for name, declaration in DECLARATIONS.items()
}


def contract_for(name: str, calculator: Callable[..., dict] | None = None) -> DaoWenContract | None:
    """读取显式契约；不推断函数签名，也不替未声明内容猜目标。"""
    attached = getattr(calculator, "__daowen_contract__", None) if calculator is not None else None
    if isinstance(attached, DaoWenContract):
        return attached
    return CONTRACTS.get(name)
