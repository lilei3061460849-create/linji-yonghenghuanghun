"""道纹计算函数的显式注册契约。

`_registry` 仍保存“名字 → 计算函数”的兼容映射；这里保存调用方需要的
元数据，不靠运行时函数签名推断 target 或额外输入。新增内容应通过
``DaoWenEngine.register_calculator`` 一次性声明这些字段。

`category` 是结算类别，只允许 ``伤害/直接失血/代价/回血/无``。它与
``custom_resources`` 声明JSON中的资源种类 ``category``（道纹/遗物）是两个
不同的字段；声明式资源使用 ``settlement_category`` 保存这里的值，避免两种
语义混用。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


PER_CAST = "per_cast"
PER_HIT = "per_hit"
SELECTION_GRANULARITIES = frozenset({PER_CAST, PER_HIT})

SETTLEMENT_CATEGORIES = frozenset({"伤害", "直接失血", "代价", "回血", "无"})
CATEGORY_LABELS = "伤害/直接失血/代价/回血/无"


def validate_settlement_category(category: str) -> str:
    """返回合法结算类别；缺失、非字符串及非法值都在注册 boundary 拒绝。"""
    if not isinstance(category, str) or category not in SETTLEMENT_CATEGORIES:
        raise ValueError(f"结算类别 category 必须是 {CATEGORY_LABELS}，收到：{category!r}")
    return category


@dataclass(frozen=True)
class DaoWenContract:
    """计算函数的必填结算类别、输入和选中粒度声明。"""

    # category 必须先声明为无默认值字段：省略它在构造注册契约时直接报错，
    # 不允许用运行时签名或空契约静默补齐。
    category: str
    requires_target: bool = False
    inputs: tuple[str, ...] = ()
    selection: str = PER_CAST

    def __post_init__(self) -> None:
        validate_settlement_category(self.category)
        if self.selection not in SELECTION_GRANULARITIES:
            raise ValueError(f"选中粒度必须是 per_cast/per_hit，收到：{self.selection!r}")

    def accepts(self, input_name: str) -> bool:
        return input_name in self.inputs


# 运行时契约缓存，不是第二份静态声明。DaoWenEngine.register_all 会清空并
# 重建它；静态计算器的函数 + 注册调用直接写在这里，衍生/自定义契约也同样写入。
# 保留这个名字是为了兼容读取方，不能再作为新增内容的独立 DECLARATIONS 表。
CONTRACTS: dict[str, DaoWenContract] = {}


def contract_for(name: str, calculator: Callable[..., dict] | None = None) -> DaoWenContract | None:
    """读取显式契约；不推断函数签名，也不替未声明内容猜目标或类别。"""
    if calculator is not None:
        attached = getattr(calculator, "__daowen_contract__", None)
        if attached is not None:
            if not isinstance(attached, DaoWenContract):
                raise TypeError(f"{name} 的 __daowen_contract__ 必须是 DaoWenContract")
            return attached
    # 静态计算器由 DaoWenEngine 的注册调用写入 CONTRACTS，衍生/自定义函数
    # 则优先使用函数上附带的契约。未注册内容返回 None，由调用方明确报错。
    return CONTRACTS.get(name)
