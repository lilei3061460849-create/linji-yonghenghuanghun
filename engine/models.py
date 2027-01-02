"""
核心数据模型
"""
from __future__ import annotations
from .rules_source import lethal_events
from dataclasses import dataclass, field
from typing import Optional, Any, Callable
import math
import json
import uuid

from .enums import (EffectPolarity, RACE_IDENTITIES, normalize_race,
                    normalize_sub_race, race_of)
from .effect_context import EffectContext, make_context, normalize_context
from .gamedata import BIRTH_DAOWEN, INNATE_DAOWEN, non_page_daowen
from .resolution import KIND_HEAL, note_delta, resolution_frame
from .combat_events import (CombatEvent, CombatEventType, engine_for_state,
                            get_combat_event_observer)
from .personality import export_for_ai as personality_export_for_ai
from .rule_engine import apply_final_life_loss_cap, validate_damage_amount
from .rule_engine import apply_final_life_loss_cap


# 只在旧实体/旧存档读入边界使用；新实体类型与新文案统一为“造物”。
LEGACY_ENTITY_TYPE_ALIASES = {"临时朋友": "造物"}


def normalize_entity_type(entity_type: str) -> str:
    return LEGACY_ENTITY_TYPE_ALIASES.get(entity_type, entity_type)


@dataclass
class DaoWen:
    """道纹定义"""
    name: str                    # 道纹名称（两字）
    formula: str                 # 公式描述
    cost_type: str               # 代价/消耗类型
    cost_formula: str            # 消耗公式
    effect_formula: str          # 效果公式
    trigger_timing: str = ""     # 触发时点
    is_monster_original: bool = False  # 是否原始怪物道纹
    is_monster_transform: bool = False  # 是否怪物转化道纹
    tags: list[str] = field(default_factory=list)

    def __post_init__(self):
        # 道纹改名只许在读入边界生效（2026-10-22：【血债】→【连击】，
        # 别名表单一出处 engine/daowen.py LEGACY_DAOWEN_ALIASES）：
        # 任何构造路径（旧面板/旧封存/旧档）拿到的定义名都归一为现名，
        # 引擎注册表与发动提交仍不收旧名。
        if self.name:
            # 别名表单一出处 engine/daowen.py LEGACY_DAOWEN_ALIASES（含 2026-11-09
            # 第二轮衍生改名）；函数内懒导入避免 models↔daowen 循环依赖。
            try:
                from engine.daowen import normalize_daowen_name
            except Exception:  # pragma: no cover - 仅在部分沙箱缺依赖时退化
                if self.name == "血债":
                    self.name = "连击"
            else:
                self.name = normalize_daowen_name(self.name)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "formula": self.formula,
            "cost_type": self.cost_type,
            "cost_formula": self.cost_formula,
            "effect_formula": self.effect_formula,
            "trigger_timing": self.trigger_timing,
            "is_monster_original": self.is_monster_original,
            "is_monster_transform": self.is_monster_transform,
            "tags": self.tags
        }


@dataclass
class DaoWenInstance:
    """道纹实例 - 角色持有的道纹"""
    dao_wen: DaoWen
    x_value: int = 0            # 当前X值（自由控X规则）
    # 面板不再写死 X，改由怪物 AI 在发动时自选，
    # 上限只受[法限]或代价限制。x_free=True 表示面板没写 X、X 待发动时自选；
    # x_free=False 表示面板写了固定 X（兼容旧面板，迁移期两种写法都必须能跑）。
    x_free: bool = False
    cooldown_remaining: int = 0 # 冷却剩余
    is_frozen: bool = False     # 旧封印冻结标记
    ice_frozen: bool = False    # 【冰冻】冻结；随持续∞状态在本场战终解除
    sha_qi: str = ""            # 旧存档兼容字段；附煞已删除，此字段不再参与运行时结算
    # 旧【唯一】代价字段 spent_unique 已删除：现行【唯一】是道纹效果（挂状态 +
    # 读 daowen_use_history），没有任何读取点会再看这个字段。
    # 时间的偏爱：将按战斗场数计的冷却改为逐回合递减。
    cooldown_rounds_remaining: int = 0

    def can_use(self) -> bool:
        return (not self.is_frozen and not getattr(self, "ice_frozen", False)
                and self.cooldown_remaining <= 0
                and getattr(self, "cooldown_rounds_remaining", 0) <= 0)


# 【死者之页】初始耐久与【死者之书】固定上限。
DEATH_PAGE_START = 3
DEATH_BOOK_CAPACITY = 10


@dataclass
class Spell:
    """法术定义"""
    name: str
    required_daowen: list[str]   # 所需道纹列表
    trigger_condition: str       # 触发条件（文本，保留以兼容旧存档/旧 API）
    effect_flow: str             # 生效流程
    rank: int = 1                # 阶级 = 所需道纹种数
    custom_conditions: list[str] = field(default_factory=list)
    automatic: bool = False      # 是否由引擎在触发时点自动提交，不占主动出手
    # lifecycle：instant（施完即弃）/ battle（[战终]清除）。跨战斗保留只走页书
    # 提前编程（Entity.page_spells，战始绑定成 battle 绑定）。
    lifecycle: str = "battle"
    # trigger 字段：spell_dsl 解析出的规范 trigger 名（"瞬发"/"受到伤害前"/...）。
    # 旧对象未传时由 trigger_condition 懒解析得到；不序列化强制要求，
    # 保持与旧存档 pickled Spell 兼容。
    trigger: Optional[str] = None
    # 法术完成时登记的全局单调序号。相同触发条件按此序号先来后到，
    # 不按阵营或当次提交顺序重排；0表示旧存档尚未迁移。
    completion_order: int = 0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "required_daowen": self.required_daowen,
            "trigger_condition": self.trigger_condition,
            "effect_flow": self.effect_flow,
            "rank": self.rank,
            "custom_conditions": self.custom_conditions,
            "automatic": self.automatic,
            "lifecycle": self.lifecycle,
            "trigger": self.trigger,
            "completion_order": int(getattr(self, "completion_order", 0) or 0),
        }


# ---- 35 件原无耐久被动改固定耐久（2026-12-21 用户裁定；2026-12-27 删【猩红果实】【苍白之花】两件后为 35 件）----
# 3/5/7 三档固定耐久：3 耐久 14 件、5 耐久 17 件、7 耐久 4 件，共 35 件。
# 万钧印（耐久 3）原已有耐久不在本表，但同样禁止手动使用；残韵核心、龙心、
# 扭曲工具库、翼类等原已有耐久的条目也不在本表。
PASSIVE_DURABILITY: dict[str, int] = {
    # 3 耐久（14 件）
    "守夜灯": 3,
    "忘忧香": 3,
    "帮派令": 3,
    "防弹插板": 3,
    "炉心坠": 3,
    "同魂笔": 3,
    "癫狂之脑": 3,
    "衰变沙漏": 3,
    "蚀界残钟": 3,
    "寂灭面具": 3,
    "窥隙法匣": 3,
    "狂热": 3,
    "痛苦的偏爱": 3,
    "焦黑发丝": 3,
    # 5 耐久（17 件）
    "缓厄沙漏": 5,
    "叠鳞甲": 5,
    "回锋刀": 5,
    "避风铃": 5,
    "承露盏": 5,
    "活血衣": 5,
    "增生药剂": 5,
    "灾厄轮盘": 5,
    "逆血龙鳞": 5,
    "蚀命刻尺": 5,
    "噬伤血囊": 5,
    "倍速齿轮": 5,
    "共生血囊": 5,
    "缄默面具": 5,
    "皮衣": 5,
    "负岳索": 5,
    "烙痕钉": 5,
    # 7 耐久（4 件）
    "血誓戒": 7,
    "无所求": 7,
    "千荆甲": 7,
    "沉重枷锁": 7,
}
assert len(PASSIVE_DURABILITY) == 35

# 遗物性格（存于 relic.personality，与 tags 无关）：
# "" ＝初始/出厂/怪物自带/血统自带的普通无性格状态；「猜疑」＝局内新获得的未定型状态。
RELIC_PERSONALITIES = ("偏执", "疯狂", "恐惧", "否认", "痴迷")
RELIC_SUSPECT = "猜疑"
# 【猜疑】定型场数（2026-12-27 用户裁定：5 场太长，改 1 场——一场打完就定型）。
SUSPICION_BATTLES_TO_SETTLE = 1
PARANOIA_EFFECT_TEXT = "该遗物无法丢弃，无论何处，只有你可以控制"


@dataclass(init=False)
class Relic:
    """遗物（E3 统一类别：原消耗品/法器并入遗物；耐久/用途是遗物属性，不是独立类别）。"""
    name: str
    effect: str
    tags: list[str]
    # 遗物持有数量不受死者之页限制；enabled=False 表示仍持有、但暂不生效。
    # 2026-12-10：启用槽上限已删除；状态由明灭等规则负责。旧档缺此键一律默认 True。
    enabled: bool
    # 【偏执】（2026-12-11 用户裁定）：别人对该遗物产生的一切操作或影响均受到限制；
    # 只有持有者本人可以操作自己的【偏执】遗物。正常使用/触发造成的耐久变化照常发生。
    # 旧名“永恒”；字段名 eternal 保留为兼容存储名。
    eternal: bool
    # 耐久/使用次数（原消耗品字段；普通无耐久遗物保持 None/不写入）。
    current_uses: Optional[int]
    max_uses: Optional[int]
    # kind: normal(普通) / sculpture(雕塑，1耐久=阴阳4伤害或20格挡)
    #       / dragon_heart(龙心谷"炼心"产出，耐久=可抵消的同类型代价点数)
    #       / artifact(原法器迁移标记)
    kind: str
    # dragon_heart 专用：可抵消的代价类型（生命/血限/速度）
    dragon_heart_type: str
    # 计数型消耗品的进度（如血翼累计失去血限换耐久）。
    progress: int
    # 【改造】并入的来源快照；未参与过改造时为空。
    merged_sources: list

    def __init__(self, name: str = "", effect: str = "", tags=None, enabled: bool = True,
                 eternal: bool = False, current_uses: Optional[int] = None,
                 max_uses: Optional[int] = None, kind: str = "normal",
                 dragon_heart_type: str = "", progress: int = 0,
                 merged_sources=None, personality: str = "",
                 paranoia_owner_id: Optional[str] = None,
                 personality_battles: int = 0, discard_locked: bool = False, **_ignored):
        self.name = name
        self.effect = effect
        self.tags = list(tags or [])
        self.enabled = bool(enabled)
        self.eternal = bool(eternal)
        self.current_uses = None if current_uses is None else int(current_uses)
        self.max_uses = None if max_uses is None else int(max_uses)
        self.kind = kind or "normal"
        self.dragon_heart_type = dragon_heart_type or ""
        self.progress = int(progress or 0)
        self.merged_sources = list(merged_sources or [])
        self.personality = personality if personality in ("", RELIC_SUSPECT, *RELIC_PERSONALITIES) else ""
        self.paranoia_owner_id = paranoia_owner_id
        self.personality_battles = max(0, int(personality_battles or 0))
        # 不可丢弃标记：写在该遗物自己身上（与性格是两件事，任何性格都可标）。
        self.discard_locked = bool(discard_locked)
        self.__post_init__()

    def __setstate__(self, state: dict) -> None:
        # 旧 pickle 存档没有性格三字段：先还原原字段再补默认。
        self.__dict__.update(state)
        self.__dict__.setdefault("personality", "")
        self.__dict__.setdefault("paranoia_owner_id", None)
        self.__dict__.setdefault("personality_battles", 0)
        self.__dict__.setdefault("discard_locked", False)

    def __post_init__(self):
        # 实体、本局遗物与死斗对手的旧档都会重新构造 Relic，描述统一随规则升级。
        if self.name == MONSTER_MANA_RELIC:
            self.effect = MONSTER_MANA_RELIC_EFFECT
        if self.name in PASSIVE_DURABILITY and self.personality != "痴迷":
            if self.max_uses is None:
                self.max_uses = PASSIVE_DURABILITY[self.name]
            if self.current_uses is None:
                self.current_uses = self.max_uses
        apply_relic_personality(self)

    @property
    def is_eternal(self) -> bool:
        """旧永恒标记 eternal；遗物偏执性格只由 personality 决定，不读 tags。"""
        return bool(getattr(self, "eternal", False))

    # ---- 耐久/可用性（兼容原 Consumable 语义） ----
    @property
    def has_durability(self) -> bool:
        return getattr(self, "max_uses", None) is not None

    @property
    def is_depleted(self) -> bool:
        if getattr(self, "personality", "") == "痴迷":
            return False
        uses = getattr(self, "current_uses", None)
        return uses is not None and int(uses) <= 0

    # 被动型效果来源：它们在持有期间自动生效，不能手动「使用」。
    PASSIVE_SOURCE_KINDS = ("dragon_heart",)
    PASSIVE_SOURCE_NAMES = ("万钧印",)

    def effect_sources(self) -> list:
        """本条目的全部效果来源（自身 ＋ 改造并入的来源）。"""
        merged = getattr(self, "merged_sources", None) or []
        if merged:
            return [dict(source) for source in merged]
        return [{"name": self.name, "effect": self.effect, "kind": self.kind,
                 "dragon_heart_type": getattr(self, "dragon_heart_type", "")}]

    def source_named(self, name: str) -> Optional[dict]:
        """按名称取一个已被并入（或自身）的效果来源。"""
        return next((source for source in self.effect_sources()
                     if source.get("name") == name), None)

    def affected_by_status(self, owner, name: str) -> bool:
        """偏执（新 personality 口径）只接受绑定主人施加的修正；旧 eternal=True 兼容原口径。"""
        if getattr(self, "personality", "") == "偏执":
            bound_id = (getattr(self, "paranoia_owner_id", None)
                        or getattr(owner, "runtime_id", None))
            return any(not s.is_expired and s.effect_data.get("operator_id") == bound_id
                       for s in owner.get_status_effects(name))
        return any(not s.is_expired and (not self.is_eternal or s.effect_data.get("operator_id") == owner.runtime_id)
                   for s in owner.get_status_effects(name))

    def is_passive_source(self) -> bool:
        """整条只承载被动效果（自身与全部来源都不需要手动使用）。"""
        sources = self.effect_sources()
        return all(self.source_is_passive(source) for source in sources)

    @classmethod
    def source_is_passive(cls, source: dict) -> bool:
        return (source.get("kind") in cls.PASSIVE_SOURCE_KINDS
                or source.get("name") in cls.PASSIVE_SOURCE_NAMES)

    def use(self) -> int:
        # 痴迷无耐久概念；37 被动也不会走到手动 use（relic_can_manual_use 已拦截）。
        if self.current_uses is None or getattr(self, "personality", "") == "痴迷":
            return -1
        if self.is_depleted:
            return 0
        self.current_uses -= 1
        return int(self.current_uses)

    def merge(self, other: "Relic") -> bool:
        """同名合并：当前耐久与耐久上限各自相加（2/3 加 3/3 等于 5/6）。

        改造并入过来源的条目、龙心类型不同、正文已改写（如黄符已刻印）、
        带【偏执】/【痴迷】绑定者不是同一件；无耐久件并成一件即可。
        """
        if self.name != other.name or self.effect != other.effect:
            return False
        if getattr(self, "kind", "normal") != getattr(other, "kind", "normal"):
            return False
        if getattr(self, "dragon_heart_type", "") != getattr(other, "dragon_heart_type", ""):
            return False
        if any(getattr(item, "personality", "") in ("偏执", "痴迷") for item in (self, other)):
            return False
        if getattr(self, "merged_sources", None) or getattr(other, "merged_sources", None):
            return False
        if self.current_uses is not None and other.current_uses is not None:
            self.current_uses = int(self.current_uses) + int(other.current_uses)
            self.max_uses = int(self.max_uses or 0) + int(other.max_uses or 0)
        if getattr(other, "discard_locked", False):
            self.discard_locked = True
        return True

    def to_dict(self) -> dict:
        # getattr 防旧 pickle 存档：旧对象没有新增字段时按默认值读。
        d = {"name": self.name, "effect": self.effect, "tags": list(getattr(self, "tags", []) or []),
             "enabled": getattr(self, "enabled", True)}
        personality = getattr(self, "personality", "") or ""
        if personality:
            d["personality"] = personality
        if getattr(self, "paranoia_owner_id", None) is not None:
            d["paranoia_owner_id"] = self.paranoia_owner_id
        if getattr(self, "personality_battles", 0):
            d["personality_battles"] = int(self.personality_battles or 0)
        if getattr(self, "discard_locked", False):
            d["discard_locked"] = True
        if self.is_eternal:
            d["eternal"] = True
        if personality == "痴迷":
            d["current_uses"] = None
            d["max_uses"] = None
            d["durability"] = "∞/∞"
            d["is_depleted"] = False
        elif getattr(self, "current_uses", None) is not None:
            d["current_uses"] = int(self.current_uses)
            d["max_uses"] = int(self.max_uses or 0)
            d["is_depleted"] = self.is_depleted
        kind = getattr(self, "kind", "normal")
        if kind and kind != "normal":
            d["kind"] = kind
        dragon_heart_type = getattr(self, "dragon_heart_type", "")
        if dragon_heart_type:
            d["dragon_heart_type"] = dragon_heart_type
        progress = int(getattr(self, "progress", 0) or 0)
        if progress:
            d["progress"] = progress
        merged = getattr(self, "merged_sources", None) or []
        if merged:
            d["merged_sources"] = [dict(source) for source in merged]
        return d


# 每只怪物出厂自带的遗物：[回始]获得法限等量的法力和异变。
# 定义在此而非 monsters.py：授予发生在 Entity.__post_init__，效果判定在 combat.py，
# 两侧都要引用，放 models 可避免 monsters ↔ combat 的循环导入。
MONSTER_MANA_RELIC = "痛苦的偏爱"
MONSTER_MANA_RELIC_EFFECT = "[回始]获得等同[法限]的法力和【异变】"

# 【血之诅咒】（2026-12-27 用户裁定）：赤族不是种族，而是「被血族尖牙收服、
# 因此随身带着这件遗物」的角色。它就是一件普通遗物：占 1 页、无耐久上限，
# 与其它遗物同栏，可被【明灭】【豪夺】【封印】照常影响。
# [回终]固定支付生命 20 的结算读本遗物持有判定（mechanisms/builtins.RED_CURSE），
# 不再读 entity_type——结算底层不为它加任何种族分支。
BLOOD_CURSE_RELIC = "血之诅咒"
BLOOD_CURSE_EFFECT = "[回终]支付生命20（生命不足20亦照扣至命零）"


class Consumable(Relic):
    """兼容旧名：原“消耗品”已并入遗物（E3）。新代码应使用 Relic。

    保留旧构造签名 Consumable(name, effect, current_uses=1, max_uses=1, kind="normal", ...)
    以兼容现有代码与旧存档反序列化。
    """

    def __init__(self, name: str = "", effect: str = "", current_uses: int = 1, max_uses: int = 1,
                 kind: str = "normal", dragon_heart_type: str = "", progress: int = 0,
                 merged_sources: list = None, **kwargs):
        # 容忍旧字典里的 is_depleted/未知键。
        tags = kwargs.pop("tags", []) or []
        enabled = kwargs.pop("enabled", True)
        eternal = kwargs.pop("eternal", False)
        kwargs.pop("is_depleted", None)
        # 允许全关键字构造（Consumable(**d)）。
        if "name" in kwargs:
            name = kwargs.pop("name")
        if "effect" in kwargs:
            effect = kwargs.pop("effect")
        if "current_uses" in kwargs:
            current_uses = kwargs.pop("current_uses")
        if "max_uses" in kwargs:
            max_uses = kwargs.pop("max_uses")
        if "kind" in kwargs:
            kind = kwargs.pop("kind")
        if "dragon_heart_type" in kwargs:
            dragon_heart_type = kwargs.pop("dragon_heart_type")
        if "progress" in kwargs:
            progress = kwargs.pop("progress")
        if "merged_sources" in kwargs:
            merged_sources = kwargs.pop("merged_sources")
        # 忽略其余未知旧字段，避免旧档阻塞。
        super().__init__(
            name=name, effect=effect, tags=list(tags), enabled=enabled, eternal=eternal,
            current_uses=int(current_uses) if current_uses is not None else None,
            max_uses=int(max_uses) if max_uses is not None else None,
            kind=kind or "normal", dragon_heart_type=dragon_heart_type or "",
            progress=int(progress or 0), merged_sources=list(merged_sources or []),
            personality=kwargs.pop("personality", "") or "",
            paranoia_owner_id=kwargs.pop("paranoia_owner_id", None),
            personality_battles=kwargs.pop("personality_battles", 0) or 0,
            discard_locked=kwargs.pop("discard_locked", False),
        )


def _coerce_relic(value) -> Relic:
    """旧存档/旧代码兼容：Consumable 或 dict -> Relic。"""
    if isinstance(value, Relic):
        return value
    if isinstance(value, dict):
        d = dict(value)
        fields = {k: v for k, v in d.items() if k in {
            "name", "effect", "tags", "enabled", "eternal", "current_uses", "max_uses",
            "kind", "dragon_heart_type", "progress", "merged_sources",
            "personality", "paranoia_owner_id", "personality_battles",
            "discard_locked",
        }}
        if d.get("name") in PASSIVE_DURABILITY:
            return Relic(**fields)
        # 旧消耗品字典（有 current_uses/max_uses）仍走 Consumable 构造以保留默认。
        if "current_uses" in d or "max_uses" in d or d.get("kind") in ("sculpture", "dragon_heart"):
            return Consumable(**{k: v for k, v in d.items() if k != "durability"})
        return Relic(**fields)
    raise TypeError(f"无法转换为遗物: {type(value)!r}")


# ---- 遗物性格与被动耐久公共助手（纯查询函数绝不扣耐久）----

def _state_for_entity(entity):
    eng = (entity.__dict__.get("_hp_engine_ref")
           or entity.__dict__.get("_hp_intercept_ref"))
    owner = eng() if eng is not None else None
    if owner is not None and hasattr(owner, "state"):
        return owner.state
    st_ref = entity.__dict__.get("_hp_state_ref")
    return st_ref() if st_ref is not None else None


def relic_passive_works(relic) -> bool:
    """该遗物实例的被动此刻是否生效（只读，不扣耐久）。

    - 性格「疯狂」被动途径全部失效；性格「恐惧」被动照常生效（但不扣耐久）；
    - enabled=False 不生效（性格「痴迷」强制 enabled=True）；
    - 37 固定耐久被动在耐久耗尽（current_uses<=0）后失效，条目仍保留不销毁。
    """
    if relic is None:
        return False
    personality = getattr(relic, "personality", "") or ""
    if personality == "疯狂":
        return False
    if not (getattr(relic, "enabled", True) or personality == "痴迷"):
        return False
    if getattr(relic, "name", "") in PASSIVE_DURABILITY and getattr(relic, "is_depleted", False):
        return False
    return True


def is_pure_passive_relic(relic) -> bool:
    """纯被动遗物（不可手动使用）：37 被动、万钧印本体、带 trigger 的自定义遗物。

    注意：
    - 不按 current_uses is None 推断纯被动，避免把迟铃等主动自定义遗物误判；
    - 改造合成的条目若带有其它主动来源仍按原合并规则手动结算（万钧印等来源跳过手动）；
    - 性格「疯狂」不会让纯被动遗物获得手动效果。
    """
    if relic is None:
        return False
    name = getattr(relic, "name", "")
    try:
        from . import custom_resources
        custom = custom_resources.get_relic(name)
    except Exception:
        custom = None
    if custom is not None:
        return bool(custom.spec.get("trigger"))
    if name in PASSIVE_DURABILITY:
        return True
    try:
        if relic.is_passive_source():
            return True
    except Exception:
        pass
    return False


def relic_can_manual_use(relic) -> bool:
    """能否作为主动遗物手动使用（不含参数合法性；好感/封印等由入口另判）。

    - 纯被动（37 被动、万钧印本体、触发式自定义）一律不可手动；
      「疯狂」性格保留其自身被动，也不会让纯被动获得手动效果。
    - 「恐惧」性格禁止手动使用。
    - 「偏执」不限制绑定主人手动使用；是否本人操作由 can_operate_relic 判断。
    """
    if relic is None:
        return False
    personality = getattr(relic, "personality", "") or ""
    try:
        from . import custom_resources
        custom = custom_resources.get_relic(getattr(relic, "name", ""))
    except Exception:
        custom = None
    if custom is not None:
        return not custom.spec.get("trigger") and personality != "恐惧"
    if is_pure_passive_relic(relic):
        return False
    if personality == "恐惧":
        return False
    if getattr(relic, "is_depleted", False):
        return False
    if not (getattr(relic, "enabled", True) or personality == "痴迷"):
        return False
    return True


def can_operate_relic(relic, operator, holder=None) -> bool:
    """能否对某遗物进行控制/外部操作（明灭、封印、豪夺、重铸、交易、使用等）。

    「偏执」文案：该遗物无法丢弃，无论何处，只有你可以控制。绑定主人是变偏执瞬间的持有者
    （paranoia_owner_id），转手不改绑；非绑定主人的操作一律拒绝。
    未写 paranoia_owner_id 的手造测试实例退回用当前 holder 判定；操作者未给（None）
    的被动外部操作视为非绑定主人。
    """
    if relic is None:
        return False
    personality = getattr(relic, "personality", "") or ""
    if personality == "偏执":
        if operator is None:
            return False
        bound_id = getattr(relic, "paranoia_owner_id", None)
        if bound_id is not None:
            return getattr(operator, "runtime_id", None) == bound_id
        return holder is not None and operator is holder
    if getattr(relic, "is_eternal", False):
        # 旧 eternal=True 永恒遗物兼容（tags 不参与偏执判定）：仅持有者本人可操作。
        return holder is not None and (operator is holder or (
            getattr(operator, "runtime_id", None) is not None
            and getattr(operator, "runtime_id", None) == getattr(holder, "runtime_id", None)))
    return True


def relic_discard_block_reason(relic, operator=None, holder=None) -> str:
    """遗物能否被丢弃；不能时返回给玩家的拒绝理由。

    【偏执】（2026-12-27 用户裁定）：连绑定主人本人也丢不掉——想丢也丢不掉，
    只能靠外部规则改变它（例如【明灭】停用、被【否认】销毁等既有途径）。
    其它性格不影响丢弃，是否本人操作仍由 can_operate_relic 判定。
    """
    if relic is None:
        return ""
    if (getattr(relic, "personality", "") or "") == "偏执":
        return (f"【偏执】遗物「{relic.name}」无法丢弃："
                + PARANOIA_EFFECT_TEXT)
    if getattr(relic, "discard_locked", False):
        return (f"遗物「{relic.name}」无法丢弃："
                "它被这条诅咒本质上锁在持有栏里，想丢也丢不掉")
    return ""


def apply_relic_personality(relic, holder=None, state=None) -> Relic:
    """按 relic.personality 同步其专属状态（幂等，可重复调用）。

    - 痴迷：强制 enabled=True、max_uses=current_uses=None（is_depleted 自然为 False）；
    - 切出痴迷的 37 被动若耐久字段为 None（刚切出）：恢复 37 表满耐久；
    - 偏执：尚无 paranoia_owner_id 且给了 holder 时绑定 holder.runtime_id（已有绑定不覆盖）；
      非偏执清掉 paranoia_owner_id；
    - 否认：传入 state 时立即按对象身份销毁移除；未传 state 只保留 personality='否认'。
    """
    if relic is None:
        return None
    personality = getattr(relic, "personality", "") or ""
    if personality == "痴迷":
        relic.enabled = True
        relic.max_uses = None
        relic.current_uses = None
        # C6 痴迷排他：定型瞬间／获得／回归进入持有栏时，丢弃其他遗物
        # （【偏执】保留、残韵核心不可丢弃保留），锁定由持有派生（见
        # GameState.relic_acquisition_locked）。被丢弃遗物即销毁。
        if holder is not None and state is not None and hasattr(state, "apply_obsession_exclusivity"):
            relic._obsession_discarded = state.apply_obsession_exclusivity(holder, relic)
    elif personality != "否认":
        # 切出痴迷（或其它原因使 37 上限为空）恢复满耐久；正常保留当前已扣耐久。
        if getattr(relic, "name", None) in PASSIVE_DURABILITY:
            if getattr(relic, "max_uses", None) is None and getattr(relic, "current_uses", None) is None:
                relic.max_uses = PASSIVE_DURABILITY[relic.name]
                relic.current_uses = relic.max_uses
    if personality == "偏执":
        if not getattr(relic, "paranoia_owner_id", None) and holder is not None:
            relic.paranoia_owner_id = holder.runtime_id
    else:
        relic.paranoia_owner_id = None
    if personality == "否认" and state is not None:
        destroy_relic_everywhere(state, relic)
    return relic


def set_relic_personality(relic, personality: str, holder=None, state=None) -> Relic:
    """改换遗物性格并立即落实性格效果（转换入口与测试统一调用）。

    变成【否认】或获得时为【否认】者由本函数立即销毁；销毁需传 state。
    """
    if relic is None:
        return None
    old = getattr(relic, "personality", "") or ""
    relic.personality = personality if personality in ("", RELIC_SUSPECT, *RELIC_PERSONALITIES) else ""
    if old != relic.personality or relic.personality != RELIC_SUSPECT:
        relic.personality_battles = 0
    apply_relic_personality(relic, holder=holder, state=state)
    return relic


def destroy_relic_everywhere(state, relic) -> list[str]:
    """按对象身份（is）把指定遗物从 state 与所有在场实体的遗物/消耗品容器移除。"""
    if state is None or relic is None:
        return []
    removed: list[str] = []

    def _drop(lst) -> None:
        if isinstance(lst, list):
            kept = [x for x in lst if x is not relic]
            if len(kept) != len(lst):
                removed.append(getattr(relic, "name", ""))
                lst[:] = kept

    for attr in ("relics", "consumables", "opponent_relics"):
        _drop(getattr(state, attr, None))
    containers = []
    for attr in ("player", "friends", "employees", "temp_friends", "enemies",
                 "merchant", "world_enemy_reserve", "world_encounter_entities"):
        val = getattr(state, attr, None)
        if isinstance(val, list):
            containers.extend(val)
        elif val is not None:
            containers.append(val)
    seen: set[int] = set()
    for entity in containers:
        if entity is None or id(entity) in seen:
            continue
        seen.add(id(entity))
        for attr in ("relics", "consumables"):
            _drop(getattr(entity, attr, None))
    return removed


def consume_passive_durability(relic) -> bool:
    """37 被动每次真实触发结算后扣该遗物 1 点耐久；返回是否真实扣了 1 点。

    - 仅作用于 PASSIVE_DURABILITY（37 件）；
    - 性格「恐惧」「痴迷」不扣被动耐久（恐惧被动仍生效；痴迷本就不耗尽）；
    - 耗尽（current_uses 到 0）后不销毁、不改 enabled；只改整数不回调属性。
    """
    if relic is None:
        return False
    if getattr(relic, "name", None) not in PASSIVE_DURABILITY:
        return False
    if getattr(relic, "personality", "") in ("恐惧", "痴迷"):
        return False
    uses = getattr(relic, "current_uses", None)
    if uses is None or int(uses) <= 0:
        return False
    relic.current_uses = max(0, int(uses) - 1)
    return True


def _owner_relic_lists(holder, state=None) -> list[list]:
    """持有者的遗物存放列表（与 side_has 归属口径一致；敌方轮回者只认 opponent_relics）。"""
    lists: list[list] = []
    if holder is None:
        return lists
    if state is not None and hasattr(state, "_relic_pool_for"):
        is_enemy_reincarnator = (
            holder is not getattr(state, "player", None)
            and getattr(holder, "base_entity_type", "") == "轮回者"
            and state.on_enemy_side(holder))
        if is_enemy_reincarnator:
            pool = getattr(state, "opponent_relics", None)
            return [pool] if isinstance(pool, list) else []
        try:
            pool = state._relic_pool_for(holder)
        except Exception:
            pool = None
        if isinstance(pool, list):
            lists.append(pool)
        if holder is getattr(state, "player", None):
            st_list = getattr(state, "relics", None)
            if isinstance(st_list, list) and st_list not in lists:
                lists.append(st_list)
    own = getattr(holder, "relics", None)
    if isinstance(own, list) and own not in lists:
        lists.append(own)
    return lists


def passive_relic_instances(holder, name: str, state=None) -> list:
    """持有者名下当前被动生效（relic_passive_works）的名为 name 的遗物实例（按身份去重）。"""
    result, seen = [], set()
    for lst in _owner_relic_lists(holder, state):
        for r in lst:
            if id(r) in seen or getattr(r, "name", None) != name:
                continue
            seen.add(id(r))
            if relic_passive_works(r):
                result.append(r)
    return result


def consume_holder_passive_durability(holder, name: str, state=None, count: int = 1) -> int:
    """被动真实触发后对持有者名下该名有效遗物扣耐久（默认只扣 1 件各 1 点），返回扣了几件。"""
    if count <= 0:
        return 0
    items = passive_relic_instances(holder, name, state=state)
    used = 0
    for r in items[:count]:
        if consume_passive_durability(r):
            used += 1
    return used


def find_relic_holder(state, relic):
    """按对象身份在 state 与在场实体里找 relic 的持有实体（state.relics 视为 state.player 持有）。"""
    if state is None or relic is None:
        return None
    player = getattr(state, "player", None)
    for entity in [player] + [e for attr in ("friends", "employees", "temp_friends", "enemies",
                                            "world_enemy_reserve", "world_encounter_entities")
                              for e in (getattr(state, attr, None) or []) if e is not None]:
        if entity is None:
            continue
        for attr in ("relics", "consumables"):
            if any(x is relic for x in (getattr(entity, attr, None) or ())):
                return entity
    if player is not None:
        return player
    return None


def held_relic_containers(state) -> list[tuple[object, list]]:
    """实际持有容器；保留尚未绑定实体的对垒遗物栏。"""
    containers: list[tuple[object, list]] = []
    player = getattr(state, "player", None)
    for attr in ("relics", "opponent_relics"):
        lst = getattr(state, attr, None)
        if isinstance(lst, list):
            opp_owner = None
            if attr == "opponent_relics":
                opp_owner = next(
                    (e for e in (getattr(state, "enemies", None) or [])
                     if getattr(e, "base_entity_type", "") == "轮回者"
                     and (not hasattr(state, "on_enemy_side") or state.on_enemy_side(e))),
                    None)
            containers.append((player if attr == "relics" else opp_owner, lst))
    st_c = getattr(state, "consumables", None)
    if isinstance(st_c, list):
        containers.append((player, st_c))
    entities = []
    for attr in ("player", "friends", "employees", "temp_friends", "enemies",
                 "merchant", "world_enemy_reserve", "world_encounter_entities"):
        val = getattr(state, attr, None)
        if isinstance(val, list):
            entities.extend(val)
        elif val is not None:
            entities.append(val)
    seen_e = set()
    for entity in entities:
        if entity is None or id(entity) in seen_e:
            continue
        seen_e.add(id(entity))
        for attr in ("relics", "consumables"):
            lst = getattr(entity, attr, None)
            if isinstance(lst, list):
                containers.append((entity, lst))
    return containers


def iter_held_relic_pairs(state) -> list:
    """枚举 state 内所有（持有者 Entity 或 None, 遗物实例）对，按遗物对象身份去重。"""
    pairs, seen = [], set()
    for holder, lst in held_relic_containers(state):
        for item in lst:
            if id(item) in seen:
                continue
            seen.add(id(item))
            h = holder if holder is not None else find_relic_holder(state, item)
            pairs.append((h, item))
    return pairs


def settle_suspicion_battles(state, roll_personality) -> list[dict]:
    """战末结算【猜疑】：持有者名下仍为猜疑的遗物每场 personality_battles+1，满 SUSPICION_BATTLES_TO_SETTLE 场清零并随机蜕变。

    roll_personality(relic, holder) -> 新的性格名（偏执/疯狂/恐惧/否认/痴迷）。
    返回发生性格转变的日志摘要列表。
    """
    logs: list[dict] = []
    for holder, item in iter_held_relic_pairs(state):
        if getattr(item, "personality", "") != RELIC_SUSPECT:
            continue
        battles = int(getattr(item, "personality_battles", 0) or 0) + 1
        item.personality_battles = battles
        if battles >= SUSPICION_BATTLES_TO_SETTLE:
            item.personality_battles = 0
            new_p = roll_personality(item, holder)
            set_relic_personality(item, new_p, holder=holder, state=state)
            log = {
                "type": "relic_personality_awakened",
                "item": getattr(item, "name", ""),
                "personality": new_p,
                "holder": getattr(holder, "name", None),
            }
            # C6：蜕变为【痴迷】时定型瞬间丢弃（销毁）的其他遗物。
            discarded = getattr(item, "_obsession_discarded", None) or []
            if discarded:
                log["discarded_relics"] = [getattr(d, "name", "") for d in discarded]
            logs.append(log)
    return logs


def held_relic_entries_for(state, owner) -> list:
    """列出 owner 持有栏中全部（遗物/消耗品实例, 持有者 Entity）对（按身份去重）。"""
    out, seen = [], set()
    if state is None or owner is None:
        return out
    is_player = owner is getattr(state, "player", None)
    pools = []
    if is_player:
        pools.append((getattr(state, "consumables", None), owner))
        pools.append((getattr(state, "relics", None), owner))
        pools.append((getattr(owner, "relics", None), owner))
    elif (getattr(owner, "base_entity_type", "") == "轮回者"
          and hasattr(state, "on_enemy_side") and state.on_enemy_side(owner)):
        pools.append((getattr(state, "opponent_relics", None), owner))
        pools.append((getattr(owner, "relics", None), owner))
    else:
        pools.append((getattr(owner, "consumables", None), owner))
        pools.append((getattr(owner, "relics", None), owner))
    # 再兜一遍 owner.consumables，保证不遗漏旧档耐久条目
    pools.append((getattr(owner, "consumables", None), owner))
    for lst, holder in pools:
        for it in (lst or ()):
            if it is None or id(it) in seen:
                continue
            seen.add(id(it))
            out.append((it, holder if holder is not None else owner))
    return out

# 兼容旧代码引用 Consumable.PASSIVE_SOURCE_*/source_is_passive（Relic 已承载）。



# 残韵核心：三种残韵（转换/反转/曲解）合并为**一件有耐久遗物**。
# 唯一事实源＝持有者遗物池里【残韵核心】的 current_uses（0..3），不再有独立
# dict/货币。事件奖励改为回复耐久；使用/衍生各消耗 1 点耐久。
RESONANCE_CORE_NAME = "残韵核心"
RESONANCE_CORE_MAX_USES = 3
RESONANCE_TYPES = ("转换", "反转", "曲解")


def resonance_core_relic() -> Relic:
    """残韵核心的标准遗物件（满耐久 3/3）。"""
    return Relic(
        name=RESONANCE_CORE_NAME,
        effect=("残韵核心：经【使用残韵】行动选择一种转化方向（转换/反转/曲解）与目标，"
                "生效后消耗1点耐久，未生效不消耗；耐久可被事件奖励回复（规则正文·残韵作用）。"),
        tags=["残韵"],
        current_uses=RESONANCE_CORE_MAX_USES,
        max_uses=RESONANCE_CORE_MAX_USES,
    )


def _resonance_core_object(owner) -> Optional[Relic]:
    pool = getattr(owner, "relics", None)
    if pool is None:
        return None
    return next((r for r in pool if r.name == RESONANCE_CORE_NAME), None)


def _resonance_core_cap(relic: Relic) -> int:
    """残韵核心的封顶＝当前耐久上限（同名合并会抬高上限）。"""
    return int(relic.max_uses or RESONANCE_CORE_MAX_USES)


def resonance_core_cap(owner) -> int:
    """残韵核心的耐久上限；没有该遗物时按出厂上限。"""
    relic = _resonance_core_object(owner)
    return _resonance_core_cap(relic) if relic is not None else RESONANCE_CORE_MAX_USES


def get_resonance_core(owner) -> int:
    """残韵核心当前耐久（0..耐久上限）；没有该遗物时返回 0。"""
    relic = _resonance_core_object(owner)
    if relic is None or relic.current_uses is None:
        return 0
    return max(0, min(_resonance_core_cap(relic), int(relic.current_uses)))


def set_resonance_core(owner, value: int) -> int:
    """设置残韵核心耐久（封顶＝耐久上限、不为负）；必要时创建该遗物件。返回设置后的耐久。"""
    pool = getattr(owner, "relics", None)
    if pool is None:
        pool = []
        setattr(owner, "relics", pool)
    relic = next((r for r in pool if r.name == RESONANCE_CORE_NAME), None)
    if relic is None:
        relic = resonance_core_relic()
        pool.append(relic)
    relic.current_uses = max(0, min(_resonance_core_cap(relic), int(value)))
    return relic.current_uses


def gain_resonance_core(owner, amount: int = 1) -> int:
    """回复残韵核心耐久（封顶＝耐久上限），返回回复后的耐久。"""
    return set_resonance_core(owner, get_resonance_core(owner) + max(0, int(amount)))


# ============================================================================
# 种族 ⇄ 先天遗物（2026-12-28 定版）
#
# **持有何种先天遗物＝何种族**，这是唯一口径：
#   微光者＝残韵核心｜怪物＝随机偏爱（偏好池）｜鲛族＝鲛族血脉
#   血族＝血族血脉｜龙族＝龙族血脉｜NPC＝无（默认只有出生自带的【阴阳】）
# 赤族＝血族＋【血之诅咒】（血之诅咒是普通遗物，由血族尖牙附加，不是先天件）。
#
# 换种族一律走 `swap_innate_relics`：先失去原种族的先天件，再得到新种族的先天件。
# 变形到期、初拥、真龙之心、迷失、救赎都调它，不各写一份加减逻辑。
# ============================================================================
PREFERENCE_RELICS: tuple[str, ...] = (
    "痛苦的偏爱", "贪婪的偏爱", "永恒的偏爱", "饥荒的偏爱", "时间的偏爱",
)
PREFERENCE_RELIC_EFFECTS: dict[str, str] = {
    "痛苦的偏爱": MONSTER_MANA_RELIC_EFFECT,
    "贪婪的偏爱": "你获得[回复]时额外获得等量[回复]的一半（见【贪婪的偏爱】判定）",
    "永恒的偏爱": "你施加的持续状态额外延长1回合（见【永恒的偏爱】判定）",
    "饥荒的偏爱": "你造成实际伤害后，削减目标等量[法限]（见【饥荒的偏爱】判定）",
    "时间的偏爱": "你的道纹冷却按回合递减，不按战斗场数（见【时间的偏爱】判定）",
}

# 免疫间隔与【迷失】的实时阈值独立，只有当前种族为怪物时可累积免疫。
MUTATION_IMMUNITY_INTERVAL = lethal_events.by_id("mishi")["mutation_immunity_interval"]
MUTATION_IMMUNITY_POOL = tuple(lethal_events.by_id("mishi")["mutation_immunity_events"])


def mutation_immunity_pool_for(entity) -> tuple[str, ...]:
    """仅怪物按异变层数抽取特殊事件免疫。"""
    return MUTATION_IMMUNITY_POOL if entity.race == "怪物" else ()


def grant_mutation_immunities(entity, roll, *, roll_key: str = "") -> dict:
    """出生与后续叠层共用同一个发放入口；已授予的免疫不会因扣层而收回。"""
    pool = mutation_immunity_pool_for(entity) if entity.is_alive else ()
    if not pool:
        return {"granted": [], "entity": entity.name}
    immunities = list(entity.mutation_immunities or ())
    remaining = [name for name in pool if name not in immunities]
    earned = entity.mutation_count // MUTATION_IMMUNITY_INTERVAL
    granted = []
    while len(pool) - len(remaining) < earned and remaining:
        picked = roll(
            f"mutation_immunity_{roll_key or entity.runtime_id}_{len(immunities) + 1}",
            remaining, context=f"{entity.name}每满{MUTATION_IMMUNITY_INTERVAL}层异变随机免疫一种特殊事件",
        )["selected"]
        granted.append(picked)
        immunities.append(picked)
        remaining.remove(picked)
    if granted:
        entity.mutation_immunities = immunities
    return {"granted": granted, "entity": entity.name, "immunities": immunities,
            "exhausted": not remaining,
            "note": f"{entity.name}获得异变免疫：{'、'.join(granted)}" if granted else ""}


# 【长明芯】（2026-12-28 §6）：造物召唤时授予的功能遗物——常驻被动、无耐久、按普通
# 遗物可被【豪夺】/【封印】/【明灭】。持有者的【阴阳】免扣法力但仍受当前法力封顶，
# 并在[回终]自动对随机敌方发动一次阴阳X（X＝法限，受当前法力封顶）。
# 故意不加防盗：别人抢到芯就能免费打阴阳，这是设计内的战术。
LONG_MING_XIN = "长明芯"
# 条文不写 X 变量（遗物一律无 X，见 tests/test_resource_design_standard.py）：
# 「次数」就是引擎里的 X。
LONG_MING_XIN_EFFECT = (
    "你的【阴阳】不消耗法力（次数仍不能超过你的当前法力）；"
    "[回终]对随机敌方发动一次【阴阳】，次数取你的[法限]（受当前法力封顶），指挥者可指定目标"
)

MERFOLK_BLOOD_RELIC = "鲛族血脉"
MERFOLK_BLOOD_EFFECT = "鲛族血脉：鲛族的先天遗物（耐久∞）"
BLOOD_CLAN_RELIC = "血族血脉"
BLOOD_CLAN_EFFECT = "[回终]若本回合造成伤害则获得等量[回复]，否则支付生命20"
DRAGON_BLOOD_RELIC = "龙族血脉"
DRAGON_BLOOD_EFFECT = "对怪物造成伤害后，直接死亡"

# 血脉件 → 种族（血脉优先于身份标签；七：鲛族只认【鲛族血脉】）
BLOODLINE_RELIC_RACES: dict[str, str] = {
    MERFOLK_BLOOD_RELIC: "鲛族",
    BLOOD_CLAN_RELIC: "血族",
    DRAGON_BLOOD_RELIC: "龙族",
}

# 每个种族的先天件（怪物是偏好池里的一件，逐个实体不同）
RACE_INNATE_RELICS: dict[str, tuple[str, ...]] = {
    "微光者": (RESONANCE_CORE_NAME,),
    "怪物": PREFERENCE_RELICS,
    "鲛族": (MERFOLK_BLOOD_RELIC,),
    "血族": (BLOOD_CLAN_RELIC,),
    "龙族": (DRAGON_BLOOD_RELIC,),
    "NPC": (),
}

# 先天件的全集：换种族时要整组清掉，普通遗物（含【血之诅咒】）不动。
INNATE_RELIC_NAMES = frozenset(
    {RESONANCE_CORE_NAME, *PREFERENCE_RELICS, *BLOODLINE_RELIC_RACES}
)


def label_race(entity) -> str:
    """只按身份标签推种族（不读遗物、不读变形状态），用于构造期与互换判定。"""
    return race_of(getattr(entity, "base_entity_type", "") or "")


def held_innate_relics(entity) -> set[str]:
    return {getattr(relic, "name", "") for relic in (getattr(entity, "relics", None) or ())
            if getattr(relic, "name", "") in INNATE_RELIC_NAMES}


def race_from_innate_relics(entity) -> str:
    """血脉件 → 种族；没有血脉件时返回空串（由调用方回退到身份标签）。

    只有血脉件（鲛族／血族／龙族）用于在种族尚未固定（innate_race 为空）时
    按出生自带件推定种族；此后易手不再改变种族。偏爱件是怪物的先天件，不反过来
    定义种族：随便拿到一枚【痛苦的偏爱】（例如被【豪夺】）不该把人变成怪物。
    """
    held = held_innate_relics(entity)
    for relic, race in BLOODLINE_RELIC_RACES.items():
        if relic in held:
            return race
    return ""


def innate_relic_objects(race: str, preferences=None) -> list[Relic]:
    """按种族给出该补齐的先天件（怪物按偏好池，未指定时用【痛苦的偏爱】）。"""
    if race == "微光者":
        return [resonance_core_relic()]
    if race == "怪物":
        names = [p for p in (preferences or []) if p in PREFERENCE_RELICS]
        if not names:
            names = [MONSTER_MANA_RELIC]
        return [Relic(name=name, effect=PREFERENCE_RELIC_EFFECTS.get(name, ""),
                      tags=["怪物偏爱"])
                for name in dict.fromkeys(names)]
    if race == "鲛族":
        return [Relic(name=MERFOLK_BLOOD_RELIC, effect=MERFOLK_BLOOD_EFFECT,
                      tags=["先天", "鲛族"])]
    if race == "血族":
        return [Relic(name=BLOOD_CLAN_RELIC, effect=BLOOD_CLAN_EFFECT,
                      tags=["先天", "血族"])]
    if race == "龙族":
        return [Relic(name=DRAGON_BLOOD_RELIC, effect=DRAGON_BLOOD_EFFECT,
                      tags=["先天", "龙族"])]
    return []


def swap_innate_relics(entity, race: str, *, preferences=None, add: bool = True,
                       permanent: bool = True) -> dict:
    """换种族＝交换先天遗物：先失去原种族全部先天件，再补齐新种族的先天件。

    普通遗物（含【血之诅咒】、龙心、工具库等）不受影响。
    返回 {"race", "removed", "added"}，供调用方写日志或回滚。
    """
    pool = getattr(entity, "relics", None)
    if pool is None:
        pool = []
        setattr(entity, "relics", pool)
    removed: list[str] = []
    kept = []
    for relic in pool:
        name = getattr(relic, "name", "")
        if name in INNATE_RELIC_NAMES:
            removed.append(name)
            continue
        kept.append(relic)
    pool[:] = kept
    added: list[str] = []
    # add=False：只失去、不补发——用于「变形前本来就没有先天件」的复原。
    for relic in (innate_relic_objects(race, preferences) if add else ()):
        if any(getattr(existing, "name", "") == relic.name for existing in pool):
            continue
        pool.append(relic)
        added.append(relic.name)
    if permanent and hasattr(entity, "innate_race"):
        entity.innate_race = race
    return {"race": race, "removed": removed, "added": added}


def sync_preference_relics(entity, preferences=None) -> None:
    """让怪物的先天件与其偏好池一一对应（非怪物不补）。"""
    if label_race(entity) != "怪物":
        return
    wanted = [p for p in (preferences if preferences is not None
                          else getattr(entity, "preferences", []) or [])
              if p in PREFERENCE_RELICS] or [MONSTER_MANA_RELIC]
    pool = getattr(entity, "relics", None)
    if pool is None:
        pool = []
        entity.relics = pool
    for relic in [r for r in pool if getattr(r, "name", "") in PREFERENCE_RELICS
                  and getattr(r, "name", "") not in wanted]:
        pool.remove(relic)
    for name in dict.fromkeys(wanted):
        if not any(getattr(r, "name", "") == name for r in pool):
            pool.append(Relic(name=name, effect=PREFERENCE_RELIC_EFFECTS.get(name, ""),
                              tags=["怪物偏爱"]))


class ResonanceView(dict):
    """残韵核心的**兼容视图**（旧调用按类型键读写）。

    事实源＝owner.relics 里【残韵核心】的 current_uses（唯一一份耐久）。三种残韵
    合并后不再各自计数，本视图把同一份耐久镜像到 转换/反转/曲解 三个键上：
      - 读任一类型键＝核心耐久；写任一类型键＝设置核心耐久（封顶＝耐久上限）；
      - 核心耐久为 0 时视图为空（``in`` / ``bool`` 均为假）。
    新代码请直接用 ``owner.resonance_core``（整数耐久）。
    """

    def __init__(self, owner):
        super().__init__()
        self._owner = owner
        self._mirror()

    def _mirror(self) -> None:
        dict.clear(self)
        durability = get_resonance_core(self._owner)
        if durability > 0:
            for rtype in RESONANCE_TYPES:
                dict.__setitem__(self, rtype, durability)

    def __setitem__(self, rtype, count) -> None:
        set_resonance_core(self._owner, int(count))
        self._mirror()

    def __delitem__(self, rtype) -> None:
        self[str(rtype)] = 0

    def pop(self, rtype, *default):
        if rtype in self:
            value = self[rtype]
            del self[rtype]
            return value
        if default:
            return default[0]
        raise KeyError(rtype)

    def clear(self) -> None:
        set_resonance_core(self._owner, 0)
        dict.clear(self)

    def update(self, *args, **kwargs) -> None:
        incoming = dict(*args, **kwargs)
        if not incoming:
            return
        # 旧调用按类型写入；合并后取最大数量作为核心耐久（兼容旧档多类型各1）。
        values = [int(v) for v in incoming.values()]
        set_resonance_core(self._owner, max(values) if values else 0)
        self._mirror()

    def setdefault(self, rtype, default=0):
        if rtype not in self:
            self[rtype] = default
        return self[rtype]

    def __ior__(self, other):
        self.update(other)
        return self


# 代价后果标记名：战终不清除（公理·代价不可逆）。状态生命周期由持续标注决定，
# 不再使用作用域枚举（2026-12-24 E：删 EffectScope 与局内增益账本，面板变化直写）。
COST_MARKER_NAMES = frozenset({"生命", "血限", "枯竭", "法限", "异变", "迷失"})


@dataclass
class StatusEffect:
    """持续效果及其来源道纹的序列位置。

    同时结算一律按生效先后（2026-12-27 B6 统一裁定）：排序键只看生效戳
    ``effect_sequence``（add_status 施加时由实体时钟盖戳，越小越先生效）；
    X 值、道纹序列位置（``daowen_order``，旧字段仅兼容存档）不参与排序。
    没有盖戳的状态（旧档/直写）排在已盖戳之后并保持原有列表顺序。
    """
    name: str
    remaining_rounds: int        # 剩余回合（-1=∞；仍只代表本场战斗内的无限）
    value: int = 0               # 效果数值
    source: str = ""             # 来源
    polarity: str = EffectPolarity.NEUTRAL.value
    activation_x: Optional[int] = None  # 旧版兼容字段，不参与排序
    application_sequence: int = 0  # 旧版兼容字段，不生成新排序序号
    daowen_order: Optional[int] = None  # 旧兼容字段（道纹序列位置），不再参与排序（B6）
    effect_sequence: int = 0  # 生效戳：add_status 施加时盖戳，同时结算按它升序（B6 统一）
    effect_data: dict = field(default_factory=dict)  # 明确约束所需快照；非历史状态回滚
    # 选择权持有者（稳定身份而非名字）：【篡改】用它改写目标选择，
    # 【操纵】用它表示「下次选中时由谁决定目标」。两者是同一语义
    # 「这个状态把某次选择权交给了谁」，故共用字段，不另造平行机制。
    controller_runtime_id: Optional[str] = None
    
    def __setstate__(self, state):
        self.__dict__.update(state)
        self.__dict__.setdefault("effect_data", {})
        self.__dict__.setdefault("effect_sequence", 0)
        self.__dict__.setdefault("controller_runtime_id", None)


    @property
    def ordering_key(self) -> tuple[int, int]:
        """同时结算按生效先后：生效戳小者先；未盖戳排在已盖戳之后（稳定保持列表序）。"""
        seq = int(getattr(self, "effect_sequence", 0) or 0)
        if seq > 0:
            return (0, seq)
        return (1, 0)

    def refresh_order_from(self, other: 'StatusEffect') -> None:
        """刷新状态来源与生效戳（同名合并保留首次生效戳）；X 与序列位置不影响结算顺序。"""
        self.effect_sequence = getattr(other, "effect_sequence", 0)
        self.effect_data = dict(getattr(other, "effect_data", {}))
        self.daowen_order = other.daowen_order
        self.source = other.source

    @property
    def is_permanent(self) -> bool:
        return self.remaining_rounds == -1
    
    @property
    def is_expired(self) -> bool:
        return not self.is_permanent and self.remaining_rounds <= 0
    
    def tick(self) -> bool:
        """回合递减，返回是否仍有效"""
        if self.is_permanent:
            return True
        self.remaining_rounds -= 1
        return self.remaining_rounds > 0
    
    def merge_with(self, other: 'StatusEffect') -> bool:
        """合并同名效果，并按最后一次施加刷新来源及统一排序锚点。"""
        if self.name != other.name:
            return False
        if self.name == "化力":
            # 化力层数同名叠加（纯计数），持续∞，重复施加不缩短为有限回合。
            self.remaining_rounds = -1
            self.value += other.value
            self.refresh_order_from(other)
            return True
        elif self.is_permanent or other.is_permanent:
            self.remaining_rounds = -1
        else:
            self.remaining_rounds += other.remaining_rounds
        self.value += other.value
        # 同名持续状态重施/合并时，来源道纹位置随最新来源更新；X 和施加时间不参与排序。
        self.refresh_order_from(other)
        return True


@dataclass
class LongJiXin:
    """龙心（消耗品）"""
    cost_type: str               # 代价类型（生命/血限/枯竭/法限）
    current_durability: int
    max_durability: int
    
    def consume(self, amount: int) -> int:
        """消耗耐久，返回实际抵消的代价"""
        actual = min(amount, self.current_durability)
        self.current_durability -= actual
        return actual
    
    @property
    def is_depleted(self) -> bool:
        return self.current_durability <= 0
    
    def to_dict(self) -> dict:
        return {
            "cost_type": self.cost_type,
            "current_durability": self.current_durability,
            "max_durability": self.max_durability
        }


class _EntityIdentity:
    """实体保留原身份；变形的生效、暂停、转移和清除跟随状态本身。"""

    def __get__(self, entity, owner=None):
        if entity is None:
            raise AttributeError("entity_type")  # dataclass 必填字段，没有默认值
        for status in reversed(entity.__dict__.get("status_effects", ())):
            if not (status.name == "变形" and not status.is_expired):
                continue
            identity = status.effect_data.get("identity")
            if not identity:
                continue
            # 只认 6 个种族值：亚种标签（旧档里的「赤族」「造物」等）不覆盖种族栏，
            # 否则一个不是种族的值会漏进 entity_type，让所有按种族分流的地方跟着歪。
            identity = normalize_race(identity)
            if identity in RACE_IDENTITIES:
                return identity
        return entity.base_entity_type

    def __set__(self, entity, value):
        # 仍以旧键保存，兼容旧档和战斗快照。
        entity.__dict__["entity_type"] = normalize_entity_type(value)


@dataclass
class Entity:
    """游戏实体（轮回者/怪物/朋友/员工通用基础）"""
    name: str
    entity_type: str = _EntityIdentity()

    @property
    def base_entity_type(self) -> str:
        return self.__dict__["entity_type"]

    @property
    def race(self) -> str:
        """当前种族（6 值之一）：变形状态优先 → 先天遗物 → 身份标签。"""
        morphs = self.active_race_morphs()
        if morphs:
            return normalize_race(morphs[-1].effect_data["identity"])
        if self.innate_race:
            return self.innate_race
        from_relic = race_from_innate_relics(self)
        if from_relic:
            return from_relic
        return race_of(self.base_entity_type)

    def pin_race(self) -> None:
        """遗物易手前固定种族：种族由出生、变形与交换决定，夺走或失去先天遗物不改变它。"""
        if not self.innate_race:
            self.innate_race = race_from_innate_relics(self) or race_of(self.base_entity_type)

    @property
    def identity(self) -> str:
        """亚种/身份标签：由当前种族＋名单事实派生；变形期间跟着种族走。

        朋友／员工／轮回者是微光者的亚种，妖怪是怪物的亚种，造物是 NPC 的亚种。
        """
        race = self.race
        base = normalize_sub_race(self.base_entity_type)
        if race == "怪物":
            return "妖怪" if getattr(self, "is_created_being", False) else "怪物"
        if race == "血族":
            return "赤族" if any(getattr(relic, "name", "") == BLOOD_CURSE_RELIC
                                 for relic in (self.relics or ())) else "血族"
        if race == "NPC":
            if base == "造物":
                return "造物"
            return "特殊角色" if base in ("特殊角色", "商人") else "NPC"
        if race == "微光者":
            return base if base in ("轮回者", "朋友", "员工") else "微光者"
        return race

    @property
    def is_yaoguai(self) -> bool:
        """妖怪＝由【造生】创造、归宿在《煌妖幡》的怪物；只认它自己，不扩散到其他怪物。"""
        return bool(getattr(self, "is_created_being", False))

    runtime_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # 呼唤造物的创建者身份；供遗物被动追踪归属，不依赖可能重名的实体名称。
    copy_creator_runtime_id: str = ""
    # 开放世界位置字段：所有角色共用；地图系统尚未分配位置时为None。
    world_region: str = ""
    world_x: Optional[int] = None
    world_y: Optional[int] = None
    is_neutral: bool = False  # 中立特殊角色不会自动进入任一战斗阵营
    # 参战单位：false＝旁观者（不占出手权、不进入任何合法目标）。这是通用属性，
    # 任何场景（养蛊场观众、观战NPC）都靠它表达「不在场上」，引擎不按模式分支。
    in_combat: bool = True
    # 阵营标识：空字符串＝按二元敌我（player_side/opponent_side）推导。
    # 敌对关系一律按「阵营不同即敌对」判定；多阵营场景（如养蛊场每只怪物自成一营）
    # 只需给实体填不同的 camp，不需要额外的模式开关。
    camp: str = ""
    # 怪物/妖怪共用的固有偏爱；每种偏爱在同一实体上最多出现一次。
    preferences: list[str] = field(default_factory=list)
    # 【造生】的妖怪是具有专属身份的朋友，不是【召唤】系道纹产生的造物。
    # 字段名保留 created_being 以兼容既有存档与开放世界记录。
    is_created_being: bool = False
    # 怪物因异变叠层获得的特殊事件免疫（不重复、可累加；见 MUTATION_IMMUNITY_POOL）。
    mutation_immunities: list[str] = field(default_factory=list)
    created_by_runtime_id: str = ""
    # 妖怪视野范围随存档保存；旧档可能带有历史成长值，现行造生不再提供培养。
    created_being_vision_range: int = 1
    # 妖怪只有在主人明确召唤时才加入战斗；世界地图上的独立行动不因此中断。
    is_summoned: bool = False
    # 命零后休眠：不是普通死亡；恢复生命不会自动唤醒，须由主人主动唤醒。
    is_dormant: bool = False

    # 基础属性：战斗角色只保留血限与法限两个属性上限。
    blood_limit: int = 0         # 血限
    current_hp: int = 0          # 当前生命
    mana_limit: int = 0          # 法限
    current_mana: int = 0        # 当前法力
    
    deferred_damage: list[dict] = field(default_factory=list)  # 缓厄沙漏：下回合要造成的普通伤害；没有禁止再次延期的特殊结算。
    # 【枯竭】待结算额度：支付时不改当前法力/法限，在下一次[战始]从当前法力扣除。
    pending_exhaust_mana: int = 0
    death_page_count: int = 3  # 【死者之页】当前耐久＝承载与法术阶数上限（3/3起）。
    death_book: bool = False  # 已合订为【死者之书】（低于10或为0仍记作书）。
    page_spells: list = field(default_factory=list)  # 页书提前编程的法术定义，战始绑定。
    artifacts: list[str] = field(default_factory=list)

    # 道纹与法术
    dao_wen: dict[str, DaoWenInstance] = field(default_factory=dict)
    # 已成功发动过的道纹名；不限普通、法术、怪物、催化等方式。旧档缺省为空。
    daowen_use_history: set[str] = field(default_factory=set)
    spells: list[Spell] = field(default_factory=list)
    # 旧存档兼容字段：现行法术系统不读取该字段，法术统一存入 spells。
    armed_spells: list[str] = field(default_factory=list)
    # 残韵核心＝本角色遗物池中【残韵核心】的耐久（唯一事实源）。挑战者（State）
    # 与守擂者（实体级）共用同一套机制，绝不互相借库存。
    @property
    def resonance_core(self) -> int:
        return get_resonance_core(self)

    @resonance_core.setter
    def resonance_core(self, value: int) -> None:
        set_resonance_core(self, value)

    # 兼容视图：旧调用按类型键读写，内部映射到同一份核心耐久（见 ResonanceView）。
    @property
    def resonance(self) -> "ResonanceView":
        return ResonanceView(self)

    @resonance.setter
    def resonance(self, mapping) -> None:
        # 旧调用：类型→数量。合并后按总量折算成核心耐久。
        try:
            total = sum(int(v) for v in dict(mapping or {}).values())
        except (TypeError, ValueError):
            total = 0
        set_resonance_core(self, total)
    consumables: list[Consumable] = field(default_factory=list)  # 死者之页承载的消耗品持有记录；不新增容量规则。
    relics: list[Relic] = field(default_factory=list)  # 由正文明确授予该角色的随身物品（如防弹插板）
    # 统一 AI 的当前轮回记忆：只属于活着的实体；命零前压缩成遗言后清空。
    # 这是主观叙事，不是规则事实，不能改变引擎数值或合法性。
    ai_memory: dict = field(default_factory=dict)
    
    # 状态
    shield: int = 0              # 格挡
    status_effects: list[StatusEffect] = field(default_factory=list)
    # 【冰冻】暂停的既有持续状态；不参与任何生效/计时，解除后恢复。
    paused_status_effects: list[StatusEffect] = field(default_factory=list)
    is_flying: bool = False      # 飞行状态

    # 非击杀永久离场标记（雕塑/癌变/还债/逃跑等；【封印】暂离不使用此标记）
    removed_without_kill: bool = False
    # 统一【离场】标记：永久使角色脱离本场战斗的特殊事件
    # （雕塑/癌变/还债/救赎/逃跑及未来新增）一律经 depart_battle() 置位。
    # 【封印】是暂离回场，不使用此标记；战斗胜利另由暂离队列门禁处理。
    is_departed: bool = False
    departure_reason: str = ""   # 离场原因（雕塑/癌变/还债/救赎/逃跑/...）
    hp_lost_this_round: int = 0   # 本回合累计失去的生命（回始归零）
    actions_used_this_round: int = 0  # 本回合已消耗的出手次数（回始归零，用于出手预算校验）
    # 跳过结转分为两拍，避免「保存下一回合」立即扩大当前回合预算：
    # actions_carried_this_round 已进入本回合有效预算；actions_carried_next_round
    # 只在下一次回始升格，升格时替换而不是叠加，已消耗的出手不会重复结转。
    actions_carried_this_round: int = 0
    actions_carried_next_round: int = 0
    # 【沉重枷锁】只扣当前回合尚未使用的出手；回始归零，不累积到下回合。
    heavy_shackles_action_penalty: int = 0
    # 本场曾以该角色为目标的敌方 runtime_id；供沉重枷锁跳过触发查询。
    hostile_targeters_this_battle: set[str] = field(default_factory=set)
    # ---- 蓄锐：消耗1出手换取下回合+1出手 ----
    # 用 Entity.field 方式声明：
    _xurui_pending: int = field(default=0)
    # 旧版招架的存档兼容字段；【招架】已从现行规则删除。这些字段不参与规则结算，
    # 只为旧存档读入保留。
    parrying_this_round: bool = False
    parry_uses_remaining_this_round: int = 0
    parry_locked_this_round: bool = False
    # ---- 承露盏（遗物）：每累计失去10生命获得1法力，每场战斗累计 ----
    hp_lost_this_battle: int = 0   # 本场累计失去的生命（战始归零）
    chenglu_paid: int = 0       # 本场已按此兑换过的生命总额（每10一档，战始归零）

    # 多路径胜利追踪
    attribute_points_peak: int = 0          # 本局历史最高真实属性点余额 M，只升不降
    attribute_points: int = 0              # 怪物自带属性点（罪孽都市）/ 负值表示负债（还债）
    fake_attribute_points: int = 0         # 假属性点（罪孽都市：假钞产出；战斗中失去属性点时优先失去假属性点）
    total_healed: int = 0        # 累计受到的恢复量（进度参考；癌变判定看单次实际生命增加量 last_healed_delta）
    last_healed_delta: int = 0   # 上一次生命增加的实际判定量（癌变最近一次）
    _cancer_next_doublings: int = 0  # 扭曲登记的下一次生命增加量翻倍次数（结算后复核）
    _shield_turns_left = None    # 兼容镜像：当前最早到期批次的剩余回合（无批次=None）
    _shield_batches = None       # 格挡批次 [[量, 剩余目标回合, 是否限时格挡], ...]（Q01分批计时）
    _shield_effect_sequence = None  # 格挡段生效戳（与状态共用 _effect_sequence 时钟；None=无戳/直写盾）
    is_sculptured: bool = False  # 已化为雕塑（连续两个回终法力为0）
    is_proliferated: bool = False  # 已被癌变吸收进死者之书（旧名 增生，已统一为 癌变；保留字段名兼容）
    is_debt_bound: bool = False  # 已因还债成为员工

    # 抵扣（旧）：被封印的遗物 {遗物名: 剩余回合}，[回终]-1，归零解封
    sealed_relics: dict = field(default_factory=dict)
    # 豪夺：从他人处夺取的遗物临时持有
    # 结构：{遗物名: {"remaining": int, "from_side": "player"|"enemy", "from_entity_name": str}}
    # 夺取期间归夺取方（caster）持有并触发被动；[回终] -1，归零归还原持有者。
    stolen_relics: dict = field(default_factory=dict)

    def lose_attribute_points(self, amount: int) -> int:
        """失去属性点（假属性点优先，余额不足则不足额损失）。返回实际失去的真属性点数。"""
        amount = max(0, amount)
        use_fake = min(self.fake_attribute_points, amount)
        self.fake_attribute_points -= use_fake
        real = amount - use_fake
        self.attribute_points -= real
        return real

    def depart_battle(self, reason: str):
        """统一【离场】入口：任何使角色脱离本场战斗的特殊事件都必须调用此方法。

        离场不是击杀：is_alive 置 False 仅表示脱离战场，不产生[属性点]奖励；
        奖励与分类逻辑可读取 departure_reason。新增特殊事件只需调用本方法，
        无须改动任何战斗胜利判定。
        """
        self.is_departed = True
        self.departure_reason = reason
        self.is_alive = False
        self.removed_without_kill = True  # 兼容旧字段：离场一律不视为击杀
        self._fire_departure(reason)

    def _fire_departure(self, reason: str) -> None:
        """离场通知（【送别】等以「死亡或离场」为口径的遗物在此结算）。

        与 `_fire_hp_loss` 同一弱引用口径：只对本引擎自有的战斗实体上报，
        模型层/深拷贝快照不触发。
        """
        eng = (self.__dict__.get("_hp_engine_ref")
               or self.__dict__.get("_hp_intercept_ref"))
        owner = eng() if eng is not None else None
        if owner is None:
            return
        handler = getattr(owner, "_on_entity_departed", None)
        if handler is not None:
            handler(self, reason)

    # 【逃离】层数（2026-12-07 用户裁定）：达到「敌方法限−自身法限」即脱离本场战斗。
    # 未达门槛时保留并累计，不随回合清空；脱离后不再使用。
    escape_layers: int = 0

    # 兼容：is_proliferated 旧名（增生）→ 现名 癌变，is_cancer 为别名
    @property
    def is_cancer(self) -> bool:
        return self.is_proliferated

    @is_cancer.setter
    def is_cancer(self, value: bool):
        self.is_proliferated = value

    # 异变计数：非怪物达动态迷失阈值交战斗层；怪物每满50层发一份特殊事件免疫。
    forgotten_cost_daowen: list[DaoWenInstance] = field(default_factory=list)
    reversible_cost_layers: dict[str, int] = field(default_factory=dict)
    mutation_count: int = 0

    def forget_for_cost(self, name: str):
        """Only amnesia payments are refundable; resonance/removal is not amnesia."""
        inst = self.dao_wen.pop(name, None)
        if inst is not None:
            if not hasattr(self, "forgotten_cost_daowen"):
                self.forgotten_cost_daowen = []
            self.forgotten_cost_daowen.append(inst)
        return inst

    def forgotten_daowen_names(self) -> set[str]:
        return {inst.dao_wen.name for inst in getattr(self, "forgotten_cost_daowen", ())}

    def refundable_daowen(self):
        # Do not duplicate an independently reacquired rune or reset its cooldown.
        return [inst for inst in getattr(self, "forgotten_cost_daowen", [])
                if inst.dao_wen.name not in self.dao_wen]

    # 存活
    is_alive: bool = True

    # 出战支援（罪孽都市专属机制1，全局对所有[员工]生效）：
    # [员工]默认待命不占场；is_deployed=True 才计入战场与工资结算。
    # 玩家/怪物/[朋友]/[造物]与"还债"转化来的[员工]默认直接为True，保持既有行为不变。
    is_deployed: bool = True
    deployed_at_round: int = 0  # 派遣时 state.current_round 的原始值（用于结算"实际出场回合数"）

    # [员工]**出场**（is_deployed 参战）并**存活**满
    # EMPLOYEE_PROMOTION_BATTLES 场战斗后转为[朋友]。
    # 只统计"本场实际参战且[战终]仍存活"的场次：待命未上场不计，阵亡清零不计。
    survived_battles_as_employee: int = 0

    # 血誓戒：本回合是否已经触发过"首次主动支付生命"奖励（回始归零）
    blood_oath_used_this_round: bool = False
    # [战始]时的血限快照，用于击杀属性点按战始血限结算（增殖等战斗中改变血限不影响此值）
    battle_start_blood_limit: int = 0
    # 轮回者按开局分配记账；无分配记录的实体及旧档按两维折算。
    earned_attribute_points: int | None = None

    # 送别（永夜庭旧日回响三遗物）：自身[朋友]/[员工]死亡或离场时继承其剩余法力。
    # 同一次死亡/离场只结算一次；继承量走 gain_mana（法限封顶），不重复计入。
    farewell_settled: dict[str, int] = field(default_factory=dict)

    # 寒冰法力（初拥之夜遗物）：本回合内，持有该遗物者对我方发动道纹累计消耗的法力（含对自己发动）
    # 回始归零；每满10点使当前回合出手次数-1（以叠加"无力"状态实现）
    mana_inflicted_this_round: int = 0

    # 血族血脉（初拥之夜遗物）：本回合是否已造成过伤害（[回终]判定：造成过则回复等量，否则支付生命20）
    damage_dealt_this_round: int = 0
    # 特殊事件【凡庸】：连续五回合未使战场局面变化时触发；自身当前生命任何升降都算变化。
    # 多个角色同时达阈值时，按当前生命从低到高依次结算。
    no_net_change_rounds: int = 0  # 连续未使战场局面变化的回合数
    net_change_this_round: bool = False  # 本回合自身行动或触发链有变化
    hp_changed_this_round: bool = False  # 本回合自身当前生命实际升降过（含被打）
    innate_race: str = ""   # 出生/交换决定的种族；空＝尚未固定
    world_turns_lived: int = 0   # 每日消耗：累计经历的世界回合（72＝1天，跨副本累计）
    no_action_rounds: int = 0   # 旧存档字段，不再作为凡庸条件
    no_damage_rounds: int = 0   # 旧存档兼容字段
    # 本场战斗内累计获得的[回复]量。规则正文：[战终]清除局内增益(包括回复)，
    # 故战终须把这部分回血扣除（不低于进场时的生命）。
    healed_this_battle: int = 0
    # 本场[战始]时的当前生命，作为回复清除后的生命下限
    battle_start_hp: int = 0
    # 收服记录：持有遗物【血之诅咒】的角色[回终]固定支付生命20（机制读遗物持有，
    # 不读 entity_type）；is_chizu_of 记录其主人名字（仅用于血食校验）。
    is_chizu_of: str = ""

    def __post_init__(self):
        # 旧面板、旧封存字典与直接构造共用的术语迁移；不追溯修改其它面板字段。
        self.entity_type = normalize_entity_type(self.entity_type)
        # 每个实体的本局历史最高属性点余额至少包含其初始真实余额。
        # 不能只依赖 __setattr__：dataclass 构造与旧存档恢复路径都要满足同一不变量。
        self.attribute_points_peak = max(0, int(self.attribute_points_peak), int(self.attribute_points))
        if self.battle_start_blood_limit == 0:
            self.battle_start_blood_limit = self.blood_limit
        # 怪物的先天件＝其偏好池里的偏爱（未定偏好时给【痛苦的偏爱】），
        # 与「持有何种先天遗物＝何种族」同一口径。
        sync_preference_relics(self)
        # 出生配置（G-3）：所有角色出生自带【阴阳】。玩家开局另随机1先天走
        # GameEngine 开局入口（种子骰流），不在构造期掷骰；绝境觉醒与残韵反向
        # 为后续获得途径（先天不占页）。
        for innate_name in BIRTH_DAOWEN:
            if innate_name not in self.dao_wen:
                self.dao_wen[innate_name] = DaoWenInstance(
                    dao_wen=DaoWen(name=innate_name, formula=f"{innate_name}X",
                                   cost_type="", cost_formula="", effect_formula=""),
                    x_free=True)
        if self.entity_type != "轮回者" and self.current_mana == 0 and self.mana_limit > 0:
            self.current_mana = self.mana_limit

    # ---- 「失去生命后」统一拦截 (2026-08-30) ---- 
    # 用户要求：不要再逐个效果开窗调 _fire_after_life_lost，只要当前生命
    # 下降就统一触发。因此 current_hp 的每次写入都经 __setattr__ 捕获：
    # 若数值变小，则把 (old, new) 报给所属战斗引擎（若有绑定）。
    # 引擎侧以 _hp_loss_recording 计数器表示“这段降血正由既有入口
    # （_record_hp_loss_event / _apply_blood_limit_change 等）接管”，
    # 期间本钩子被抑制，避免双发；未被接管、或未来全新效果的直接
    # current_hp-= 写法则由本钩子兜底自动触发，无需再手工接线。
    # _hp_engine_ref 为可选弱引用（非字段，不参与序列化/深拷贝判定）。
    def _current_ceiling(self, attr: str):
        """current_hp/current_mana 当前允许的最大值。"""
        if attr == "current_hp":
            return self.effective_blood_limit()
        if attr == "current_mana":
            if self._overflow_exempt("current_mana"):
                return math.inf
            return self.mana_limit
        raise ValueError(f"未知的当前资源字段：{attr}")

    def _cap_active(self) -> bool:
        """当前是否处于"上限生效"的战斗上下文。

        2026-11-01 重构2：封顶在实体**绑定战斗引擎之后**无条件生效（战斗内
        所有对 current_hp/current_mana 的写入都不得超上限）。
        模型层/局外构造期（尚未绑定）不施加，避免与"先填当前值、后填上限"的
        初始化顺序打架（这种顺序在存档反序列化与夹具里普遍存在）。
        """
        return self.__dict__.get("_hp_engine_ref") is not None

    def _overflow_exempt(self, attr: str) -> bool:
        """该实体的当前 hp/mana 是否处于"允许超出上限"的豁免态。

        ★ 2026-11-01 重构2：这是**唯一**的豁免判定入口，`__setattr__` 的封顶
        与 `CombatEngine.clamp_immortal_body` 都读它，避免两处各写一份而漂移。
        - 当前生命：【增殖】的无限血限状态（`GameState.hp_overflow_exempt`）
          的无限血限（`effective_blood_limit` 已是 inf，另在下面兜底）。
        - 当前法力：【涌潮】的无限法限状态（`CombatEngine.mana_overflow_exempt`）。
        未绑定战斗引擎（模型层/局外/深拷贝）时一律不豁免。
        """
        state = self.__dict__.get("_hp_state_ref")
        eng = self.__dict__.get("_hp_engine_ref")
        owner = eng() if eng is not None else None
        # 战斗引擎优先（它持有 state 与战斗期上下文），否则退到局外绑定的 state。
        if owner is not None:
            try:
                if attr == "current_hp":
                    return bool(owner.state.hp_overflow_exempt(self))
                if attr == "current_mana":
                    return bool(owner.mana_overflow_exempt(self))
            except Exception:      # 引擎尚未装配完成（初始化期）→ 按不豁免处理
                return False
            return False
        holder = state() if state is not None else None
        if holder is None:
            return False
        try:
            if attr == "current_hp":
                return bool(holder.hp_overflow_exempt(self))
            if attr == "current_mana":
                return bool(holder.mana_overflow_exempt(self))
        except Exception:
            return False
        return False

    def _clamp_current(self, attr: str, limit_name: str) -> None:
        """把 attr 拉回 limit_name 以内（写入上限下降时用）。"""
        limit = self.__dict__.get(limit_name)
        if not isinstance(limit, int):
            return
        current = self.__dict__.get(attr)
        if not isinstance(current, int) or current <= limit:
            return
        # 这是实际上限压顶；走公开 setter，确保 current_hp 下压仍经过
        # 【脆弱】与失血钩子，而不是把生命变化静默写进模型字段。
        setattr(self, attr, limit)

    def __setattr__(self, name, value):
        old = self.__dict__.get(name, None)
        # 速度/速限及旧攻击面板已退役；拒绝动态重建这些字段，避免存档或旧调用
        # 在字段删除后又把它们写回实体。
        if name in {"speed_limit", "current_speed", "attack_count", "attack_power"}:
            raise AttributeError(f"实体字段{name}已退役")
        # ★ 2026-11-01 重构2：属性模型的上限不变量在写入处统一执行。
        # 当前生命 ≤ 血限（豁免：无限血限状态）；当前法力 ≤ 法限（豁免：无限法限状态）。
        if name in ("blood_limit", "mana_limit"):
            pass      # 写入上限后由下面的 _clamp_current 下压当前值。
        elif (name in ("current_hp", "current_mana")
              and isinstance(value, int) and self._cap_active()):
            ceiling = self._current_ceiling(name)
            if value > ceiling:
                value = ceiling
        # 不死只限制存活角色的当前生命下降，不回复、不复活，不豁免独立离场事件。
        if (name == "current_hp" and old is not None and old >= 1 and value < 1
                and self.__dict__.get("is_alive", False)
                and any(status.name == "不死" and not status.is_expired
                        for status in self.__dict__.get("status_effects", ()))):
            value = 1
        # 【脆弱】在实际生命写入上拦截。2026-11-09：轮回者在正式流程里只绑「拦截
        # 钩子」`_hp_intercept_ref`（不绑完整的 `_hp_engine_ref`），因此本块要兼容两种
        # 弱引用；完整绑定仍以 `_hp_engine_ref` 为准。
        # 2026-12-02：【庇护】不再在此拦截失血——它改为"免疫被敌方选中"（选中时整笔
        # 免疫，见 CombatEngine.consume_shelter_on_selection），不选中的失血不受其约束。
        if name == "current_hp" and old is not None and value < old:
            eng = (self.__dict__.get("_hp_intercept_ref")
                   or self.__dict__.get("_hp_engine_ref"))
            owner = eng() if eng is not None else None
            if owner is not None:
                value = owner._fragile_hp_loss(self, old, value)
        # 缄默面具：已有实体获得法限时实际增量翻倍；初始化/读档时旧值为None，不重复放大。
        if (name == "mana_limit" and isinstance(old, int) and isinstance(value, int)
                and value > old and self.__dict__.get("_silent_mask_active", False)):
            _ms = _state_for_entity(self)
            _mask_ok = (bool(_ms._relic_active(self, "缄默面具")) if _ms is not None
                        else bool(passive_relic_instances(self, "缄默面具")))
            if _mask_ok:
                value = old + (value - old) * 2
                # 缄默面具法限翻倍真实生效 commit：扣持有者 1 点被动耐久
                consume_holder_passive_durability(self, "缄默面具", state=_ms)
        # 只在最终真实余额变化时更新历史峰值；该逻辑必须位于实际生效的
        # __setattr__ 中，不能被后续生命/面板同步钩子覆盖。
        if name == "attribute_points_peak" and old is not None:
            value = max(int(value), int(old))
        object.__setattr__(self, name, value)
        # 第三批§2：上限增减时当前值同步调整——上限提高等额抬高当前值，
        # 上限降低等额降低当前值（不再只是封顶）。快照/绝对对齐站点设
        # `_limit_sync_suppressed` 抑制本同步，改由站点显式设定当前值。
        _inf_name = "无限血限" if name == "blood_limit" else "无限法限"
        if (name in ("blood_limit", "mana_limit")
                and isinstance(old, int) and isinstance(value, int)
                and not self.__dict__.get("_limit_sync_suppressed", False)
                and not any(getattr(s, "name", None) == _inf_name and not s.is_expired
                            for s in self.__dict__.get("status_effects", ()))):
            _delta = int(value) - int(old)
            if _delta:
                _cur_name = "current_hp" if name == "blood_limit" else "current_mana"
                _cur_val = self.__dict__.get(_cur_name, 0)
                if isinstance(_cur_val, int):
                    setattr(self, _cur_name, max(0, _cur_val + _delta))
        # 上限本身被调低（弱化/血限削减…）时，**下压当前值仍由既有
        # 管线负责**（`CombatEngine._apply_blood_limit_change` 的 clamp_hp、
        # `clamp_immortal_body`、弱化的到期还原等）——那些地方
        # 需要按顺序登记"失去生命前/后"上下文，若在这里抢先下压会吞掉
        # 失去生命的触发窗口（`test_after_life_lost_fires_on_blood_limit_pressure`）。
        if name == "attribute_points" and "attribute_points_peak" in self.__dict__:
            if int(value) > int(self.__dict__.get("attribute_points_peak", 0)):
                object.__setattr__(self, "attribute_points_peak", int(value))
        if name == "current_hp" and old is not None and value < old:
            self._consume_temporary_hp(old - value)
            self._fire_hp_loss(old, value)
        # 凡庸计数（R1）：当前生命任何实际升降都打破计数——含被打、含同回合加10减10。
        # 这是统一拦截点：无论伤害、直接失血、回复、代价失血还是面板同步，只要当前生命
        # 实际变了，就重置该角色的凡庸计数，避免「只挨打不行动」的角色被误判炸裂。
        if name == "current_hp" and old is not None and value != old:
            object.__setattr__(self, "hp_changed_this_round", True)
            object.__setattr__(self, "no_net_change_rounds", 0)
        if (name in ("blood_limit", "mana_limit") and isinstance(old, int) and old != value
                and not self.__dict__.get("_limit_sync_suppressed", False)
                and not self.__dict__.get("_threshold_write_deferred", False)):
            self.notify_threshold_input_changed("血限" if name == "blood_limit" else "法限")

    def set_limit_before_threshold_check(self, field: str, value: int) -> None:
        """写上限并照常同步当前值；需要返回事件或先对齐复合结算的调用方随后重查。"""
        if field not in ("blood_limit", "mana_limit"):
            raise ValueError(f"不是面板上限：{field}")
        nested = self.__dict__.get("_threshold_write_deferred", False)
        self.__dict__["_threshold_write_deferred"] = True
        try:
            if field == "blood_limit":
                self.blood_limit = value
            else:
                self.mana_limit = value
        finally:
            if not nested:
                self.__dict__.pop("_threshold_write_deferred", None)

    def notify_threshold_input_changed(self, trigger: str) -> None:
        """直接面板写入与种族生命周期的兜底；显式原子结算在同步完后自己发通知。"""
        ref = self.__dict__.get("_hp_engine_ref") or self.__dict__.get("_hp_intercept_ref")
        owner = ref() if ref is not None else None
        if owner is not None:
            owner.on_threshold_input_changed(self, trigger,
                                             recheck_redemption=owner.state.phase == "in_combat")

    def _consume_temporary_hp(self, lost: int) -> None:
        """【再生】的临时生命最先被消耗；到期/战终只清还剩下的。"""
        remaining = int(self.__dict__.get("_regen_borrowed_total", 0) or 0)
        used = min(remaining, int(lost))
        if used <= 0:
            return
        self._regen_borrowed_total = remaining - used
        self._regen_consumed_total = int(self.__dict__.get("_regen_consumed_total", 0) or 0) + used
        for status in self.__dict__.get("status_effects", ()):
            if status.name == "再生" and not status.is_expired:
                status.value = self._regen_borrowed_total

    def _fire_hp_loss(self, old: int, new: int) -> None:
        eng = getattr(self, "_hp_engine_ref", None)
        if eng is None:
            return  # 未绑定引擎（模型层/局外/深拷贝快照）→ 纯数据，不触发战斗反应
        owner = eng()
        if owner is None:
            return
        # 第2批§2：反应结算期间的失血同样触发反应（连锁合法，不再设守卫）。
        owner._on_entity_hp_fallen(self, old, new)

    def notify_mana_changed(self, old: int, new: int) -> None:
        """上报一次「当前法力实际变化」（只由规则性统一入口调用）。

        2026-12-12 批次一：回锋刀改听法力变化。刻意**不**挂在 `__setattr__` 上：
        战始/战终的整池赋值、读档复原、测试夹具直接改字段都不是规则性变化，
        唯一天然入口是这里（gain_mana / spend_mana / 支付 / 失去法力 / 置零）。
        """
        if old == new:
            return
        eng = (self.__dict__.get("_hp_engine_ref")
               or self.__dict__.get("_hp_intercept_ref"))
        if eng is None:
            return  # 未绑定引擎（模型层/局外/深拷贝快照）→ 纯数据，不触发战斗反应
        owner = eng()
        if owner is None:
            return
        handler = getattr(owner, "on_mana_changed", None)
        if handler is not None:
            handler(self, old, new)

    def __getstate__(self):
        """存档/快照序列化时剔除战斗期引擎弱引用（不可 pickle）。"""
        state = self.__dict__.copy()
        state.pop("_hp_engine_ref", None)
        state.pop("_hp_intercept_ref", None)
        state.pop("_hp_state_ref", None)
        for field_name in ("speed_limit", "current_speed", "attack_count", "attack_power",
                           "_speed_change_events"):
            state.pop(field_name, None)
        return state

    def __setstate__(self, state):
        # 旧存档中的速度/速限与独立攻击面板是废止字段；只在读档边界丢弃，
        # 不映射到新属性或恢复对应机制。
        for field_name in ("speed_limit", "current_speed", "attack_count", "attack_power",
                           "_speed_change_events"):
            state.pop(field_name, None)
        # 旧档的独立残韵 dict（类型→数量）：读档边界合并成【残韵核心】耐久
        # （按总量折算）。新档的残韵只以遗物件存在，没有第二份库存。
        legacy_resonance = state.pop("resonance", None)
        self.__dict__.update(state)
        if legacy_resonance:
            self.resonance = legacy_resonance
        # 畸变状态随攻击面板退役：读档边界丢弃，不恢复任何结算。
        if "status_effects" in self.__dict__:
            self.__dict__["status_effects"] = [
                s for s in self.__dict__["status_effects"] if s.name != "畸变"]
        # pickle 不经过 __post_init__，旧档在读入边界显式迁移实体类型。
        self.__dict__["entity_type"] = normalize_entity_type(
            self.__dict__.get("entity_type", ""))
        self.__dict__["_hp_engine_ref"] = None
        self.__dict__["_hp_intercept_ref"] = None
        # `_hp_state_ref` 不回填：反序列化后若写入 None 会被沙盒污染检查
        # 判成新状态（见 engine/pollution_guard.py）；读取端一律用 __dict__.get。
        self.__dict__.setdefault("daowen_use_history", set())
        self.__dict__.setdefault("heavy_shackles_action_penalty", 0)
        self.__dict__.setdefault("hostile_targeters_this_battle", set())

    
    def mark_daowen_used(self, name: str) -> None:
        history = getattr(self, "daowen_use_history", None)
        if history is None:
            history = set()
            object.__setattr__(self, "daowen_use_history", history)
        history.add(name)

    def has_used_daowen(self, name: str) -> bool:
        return name in getattr(self, "daowen_use_history", set())

    def treated_as_creation(self) -> bool:
        """是否按[造物]论：本体造物，或【化尸】生效中被视为造物。

        【合体】的可合并对象、以及一切「是否造物」的身份判定统一读这里，
        不再散落判断 entity_type；【化尸】到期后自动恢复原身份。
        """
        if self.entity_type == "造物":
            return True
        return any(s.name == "化尸" and not s.is_expired
                   for s in getattr(self, "status_effects", ()) or ())

    def daowen_locked_by_unique(self, name: str) -> bool:
        """【唯一】：身上有【唯一】时，本轮回已成功使用过的道纹不可再用。

        判定只读「道纹名 + 使用历史」，与实例、来源无关——直接发动、法术步骤、
        反应法术、怪物行动、催化调用的历史全部记在同一条 `daowen_use_history` 上。
        """
        if not isinstance(name, str) or not name:
            return False
        if name not in getattr(self, "daowen_use_history", set()):
            return False
        return any(status.name == "唯一" and not status.is_expired
                   for status in getattr(self, "status_effects", ()) or ())

    def innate_daowen_blocked_by_shufu(self, name: str) -> bool:
        """【束缚】阻止发动先天道纹（6 个 INNATE_DAOWEN）；普通后天道纹不受影响。

        2026-12-21 起出生自带的只有【阴阳】，但先天类别共有 6 个；束缚条文明文是
        「无法发动先天道纹」，故按 INNATE_DAOWEN 判定而非 BIRTH_DAOWEN。化力、庇护
        已退为普通后天，不再受束缚禁制。
        """
        return name in INNATE_DAOWEN and self.has_status("束缚")

    def daowen_interference_block(self) -> str:
        return f"{self.name}受【干扰】影响，无法发动道纹" if self.has_status("干扰") else ""

    def can_use_daowen(self, name: str) -> bool:
        """道纹此刻能否发动：干扰、束缚、冷却/封印/冰冻与【唯一】的共用闸门。"""
        if self.daowen_interference_block() or self.innate_daowen_blocked_by_shufu(name):
            return False
        instance = (getattr(self, "dao_wen", {}) or {}).get(name)
        if instance is None or not instance.can_use():
            return False
        return not self.daowen_locked_by_unique(name)

    def add_death_pages(self, pages: int = 1) -> bool:
        """同名合并：耐久相加；达到10合订为【死者之书】（上限固定10）。满书不接收。"""
        if self.death_book and self.death_page_count >= DEATH_BOOK_CAPACITY:
            return False
        total = self.death_page_count + max(0, int(pages))
        if self.death_book or total >= DEATH_BOOK_CAPACITY:
            self.death_book = True
            total = min(DEATH_BOOK_CAPACITY, total)
        self.death_page_count = total
        return True

    @property
    def holds_death_book(self) -> bool:
        """持书者（轮回者）；0耐久视为失书。"""
        return bool(self.death_book) and self.death_page_count > 0

    @property
    def load_capacity(self) -> int:
        """死者之页当前耐久。"""
        return max(0, int(getattr(self, "death_page_count", DEATH_PAGE_START)))

    @property
    def pages_used(self) -> int:
        from .death_pages import resource_keys
        return len(resource_keys(self))

    def _kind_capacity(self, kind: str) -> int:
        from .death_pages import resource_keys
        return max(0, self.load_capacity - sum(k != kind for k, _ in resource_keys(self)))

    @property
    def acquired_daowen(self) -> dict:
        """计入死者之页承载的道纹（排除全部先天道纹）。

        先天道纹不占页；普通后天道纹各占 1 页。容量统一走 gamedata.non_page_daowen。
        """
        skip = non_page_daowen()
        return {name: inst for name, inst in self.dao_wen.items() if name not in skip}

    @property
    def daowen_capacity(self) -> int:
        return self._kind_capacity("道纹")

    # 2026-12-10 裁定：删除启用槽上限（ceil(血限/30)）及配套。遗物启用/停用状态由明灭负责。

    @property
    def enabled_relics(self) -> list:
        """当前处于启用状态的遗物（按持有顺序）。"""
        return [r for r in getattr(self, "relics", []) or []
                if getattr(r, "enabled", True)]

    # 2026-12-10 裁定：启用槽上限已删除，relic_capacity 不再有语义。

    @property
    def action_cost_penalty(self) -> int:
        """【迟滞】等「行动所需出手+1」的通用修正。

        对每一次行动生效，包括零出手的回合外行动。
        """
        return max(0, self.get_status_value("迟滞"))

    @property
    def attribute_points_total(self) -> int:
        """面板折算属性点：⌈血限/6⌉ + 2×法限（规则正文：属性点按面板折算计算）。

        【聚能】、命零20%奖励等统一读取当前血限/法限面板折算；玩家在属性点池里
        兑换血限或法限后即时反映在面板折算里，不再被开局 `earned_attribute_points` 记账锁死。
        """
        try:
            blood = max(0, int(self.blood_limit))
        except (TypeError, ValueError):
            blood = 0
        try:
            mana = max(0, int(self.mana_limit))
        except (TypeError, ValueError):
            mana = 0
        return math.ceil(blood / 6) + 2 * mana

    def promote_action_carry(self) -> int:
        """回始时把上回合跳过保存的结转升格为本回合有效预算。"""
        carried = max(0, int(getattr(self, "actions_carried_next_round", 0) or 0))
        self.actions_carried_this_round = carried
        self.actions_carried_next_round = 0
        return carried

    def clear_action_carry(self) -> None:
        """战始／战终清理本场结转，旧存档缺失字段时也安全执行。"""
        self.actions_carried_this_round = 0
        self.actions_carried_next_round = 0

    @property
    def normal_action_count(self) -> int:
        """不含跳过结转的正常基础预算；造物不再另设专门上限。"""
        base = 1
        base += self.get_status_value("疯狂")
        base -= self.get_status_value("无力")
        base += self.get_status_value("蓄锐·增")  # 旧档/独立效果兼容，跳过不再产出
        return max(0, base)

    @property
    def action_count(self) -> int:
        """当前回合的基础有效预算＝正常基础预算＋已升格的跳过结转。

        出手预算不由速限/攻击次数推导；尚未升格的下回合结转不会提前修改当前回合。
        遗物、全场及本回合扣减仍在 `CombatEngine.single_round_action_count` 统一叠加。
        """
        carried = max(0, int(getattr(self, "actions_carried_this_round", 0) or 0))
        return self.normal_action_count + carried

    @property
    def hp_ratio(self) -> float:
        return self.current_hp / self.blood_limit if self.blood_limit > 0 else 0
    
    def take_damage(self, amount: int, damage_type: str = "普通", *,
                    life_loss_multiplier: int = 1,
                    status_adjuster: Optional[Callable[[int], int]] = None,
                    damage_deferrer: Optional[Callable[[int], int]] = None) -> dict:
        """
        受到伤害，返回结算详情。

        格挡先在伤害资源层吸收；随后（若由战斗引擎传入）在同一伤害窗口调用
        ``status_adjuster``，以统一的「生效先后（effect_sequence）」处理所有
        持续状态。adjuster 只要收到一笔仍有效的伤害，就必须自行允许 0 被后续
        状态继续修正。代价不经该持续状态调整区。

        ``life_loss_multiplier``：【第一杯】的「失去的生命翻倍」发生在格挡及
        持续状态调整之后、扣血之前。直接调用 Entity 的旧入口未传 adjuster 时，
        保留【固执】压帽兼容行为；完整战斗管线由 CombatHookManager 接管。
        """
        amount = validate_damage_amount(amount, "Entity.take_damage.amount")
        life_loss_multiplier = validate_damage_amount(
            life_loss_multiplier, "Entity.take_damage.life_loss_multiplier",
            allow_negative=False)
        if life_loss_multiplier < 1:
            raise ValueError("Entity.take_damage.life_loss_multiplier 必须至少为 1")
        if not isinstance(damage_type, str) or not damage_type:
            raise ValueError("Entity.take_damage.damage_type 必须是非空字符串")
        detail = {
            "raw_damage": amount,
            "shield_absorbed": 0,
            "actual_damage": 0,
            "actual_life_loss": 0,
            "hp_before": self.current_hp,
            "hp_after": self.current_hp,
            "blood_limit_before": self.blood_limit,
            "died": False,
            "damage_type": damage_type
        }
        
        if amount <= 0:
            return detail
        
        remaining = amount
        shield_before = self.shield
        # 限时格挡（【格挡X】）账本：共用 self.shield 承伤，但记录其中属于本次限时效果
        # 且尚未被吸收的额度，供持续1到期时精确回滚；异常回滚时与 shield 一并还原。
        gedang_shield_before = max(0, int(getattr(self, "_gedang_shield_remaining", 0)))
        shield_batches_before = [list(b) for b in (self.__dict__.get("_shield_batches") or [])]
        shield_stamp_before = self.__dict__.get("_shield_effect_sequence")
        try:
            # 格挡抵消（代价类型的伤害不被格挡抵消；"无视格挡"为【贯穿】等效果，同样跳过格挡）
            # Q01：分批计时，先扣最早到期的一批。
            if self.shield > 0 and damage_type not in ("代价", "无视格挡"):
                absorbed = self._absorb_shield(remaining)
                remaining -= absorbed
                detail["shield_absorbed"] = absorbed

            # 完整战斗管线：格挡后的所有持续状态由同一排序器结算。这里不以
            # remaining==0 作为状态区内部的短路条件——回调一旦开始，其后的效果
            # 仍可把 0 改回正数；但护盾已完全吸收的事件不进入持续状态区。
            if remaining > 0 and damage_type != "代价" and status_adjuster is not None:
                remaining = max(0, validate_damage_amount(
                    status_adjuster(remaining), "Entity.take_damage.status_adjuster.result"))
            # 兼容直接 Entity.take_damage 的历史调用（没有战斗引擎上下文时）。
            # 固执简化为「每次失去的生命不会超过1」，代价路径同样封顶。
            elif remaining > 0 and self.has_status("固执"):
                remaining = min(remaining, 1)
                detail["capped_by"] = "固执"

            # 【第一杯】：失去的生命翻倍（格挡/持续状态调整之后、扣血之前）
            if life_loss_multiplier > 1 and remaining > 0:
                remaining = validate_damage_amount(
                    remaining * life_loss_multiplier,
                    "Entity.take_damage.after_life_loss_multiplier")
                detail["life_loss_multiplier"] = life_loss_multiplier
            detail["damage_after_life_loss_multiplier"] = remaining

            # 缓厄沙漏只改变承受时间；先应用本次防御/倍率，再拆分，最终封顶仍各自生效。
            if remaining > 0 and damage_type != "代价" and damage_deferrer is not None:
                before_defer = remaining
                remaining = damage_deferrer(remaining)
                detail["deferred_damage"] = before_defer - remaining

            # 【固执】是最终失血边界，位于所有倍率之后。
            before_final_cap = remaining
            remaining = apply_final_life_loss_cap(remaining, self, damage_type)
            if remaining < before_final_cap:
                detail["capped_by"] = "固执"
                detail["guzhi_final_cap"] = True
        except Exception:
            # 状态执行/数值校验失败时，尚未扣血；把此前吸收的护盾一并回滚，
            # 不留下半次结算已消耗防御资源的状态。
            self.shield = shield_before
            self._shield_batches = shield_batches_before
            self._shield_effect_sequence = shield_stamp_before
            self._gedang_shield_remaining = gedang_shield_before
            raise

        if self.is_alive and self.has_status("不死"):
            # 同时修正实际伤害/代价账本，而不只在写HP时封顶。
            remaining = min(remaining, max(0, self.current_hp - 1))
        # 扣除生命；actual_damage 是经过倍率的待扣数值，actual_life_loss 是
        # HP 实际下降量，过量伤害时二者可不同。
        hp_before = self.current_hp
        self.current_hp = max(0, self.current_hp - remaining)
        actual_life_loss = max(0, hp_before - self.current_hp)
        detail["actual_damage"] = remaining
        detail["actual_life_loss"] = actual_life_loss
        detail["hp_after"] = self.current_hp
        self.hp_lost_this_round += remaining  # 保持既有追踪字段的待扣数口径

        if self.current_hp <= 0:
            # 模型层只翻标记，不知道战斗上下文。命零的“通知 + 死后效果”必须由调用方
            # 交给 CombatEngine._check_hp_zero_death()（唯一统一死亡入口）。
            detail["died"] = True
            self.is_alive = False
            detail["xuanyun_broken"] = True
        
        return detail
    
    # [员工]出场并存活满这么多场战斗即转为[朋友]（唯一事实源）。
    EMPLOYEE_PROMOTION_BATTLES = 3
    CANCER_THRESHOLD_RATIO = lethal_events.threshold_ratio("aibian")  # 【癌变】：单次实际生命增加量 ≥ ⌈血限×该比例⌉ 即命零
    CANCER_HEAL_MULTIPLIER = CANCER_THRESHOLD_RATIO  # 兼容别名（内部旧引用）
    MEDIOCRITY_ROUNDS = lethal_events.threshold("fanyong")  # 【凡庸】：连续 N 回合未使战场局面变化即命零

    def can_trigger_mutation_lost(self) -> bool:
        """是否受【迷失】阈值约束（豁免来自结构化事实源，按**种族**判）。"""
        return lethal_events.applies_to("mishi", self.race)

    def mutation_lost_threshold(self) -> int:
        """只读基础面板，假点增量和无限上限均不参与折算；怪物救赎复用此线。"""
        from .monster_points import entity_attribute_cost, scale_panel_points
        return scale_panel_points(entity_attribute_cost(self), lethal_events.threshold_ratio("mishi"))

    def lethal_counters(self) -> dict:
        """致死类特殊事件的进度：{名称: (当前值, 阈值)}。

        进度必须能被 AI 在面板上直接读到，不允许只留一个布尔结果。口径：
          * 迷失 = 异变层数 / 实时迷失阈值；
          * 癌变 = 单次实际生命增加量 / ⌈血限×CANCER_THRESHOLD_RATIO⌉；
          * 凡庸 = 连续未造成战场净变化回合数 / MEDIOCRITY_ROUNDS。
        """
        out: dict[str, tuple[int, int]] = {}
        if self.can_trigger_mutation_lost():
            out["迷失"] = (int(self.mutation_count), self.mutation_lost_threshold())
        if math.isinf(self.effective_blood_limit()):
            # -1 是结构化数据中的无限阈值哨兵；展示层统一渲染为 ∞。
            out["癌变"] = (int(getattr(self, "last_healed_delta", 0) or 0), -1)
        elif self.blood_limit > 0:
            out["癌变"] = (int(getattr(self, "last_healed_delta", 0) or 0),
                           int(math.ceil(self.blood_limit * self.CANCER_THRESHOLD_RATIO)))
        if self.no_net_change_rounds:
            keys = lethal_events.progress_keys("fanyong") or ["凡庸·无净变化"]
            out[keys[0]] = (int(self.no_net_change_rounds), int(self.MEDIOCRITY_ROUNDS))
        return out

    def lethal_progress(self) -> list[str]:
        """致死进度的显示串，例如 ['迷失（10/50）', '癌变（30/84）']。

        格式串的事实源在 data/rules/lethal_events.toml 的 progress_format，
        不再在这里写死「（{}/{})」的括号样式。
        """
        out = []
        for name, (current, limit) in self.lethal_counters().items():
            if name == "癌变" and limit == -1:
                out.append(f"癌变（{current}/∞）")
                continue
            fmt = lethal_events.by_name(name)["progress_format"]
            out.append(fmt.format(name=name, current=current, limit=limit))
        return out

    def add_mutation(self, layers: int) -> dict:
        """写入异变数值，返回结算条件；游戏层通过 change_mutation 执行事件。"""
        if not isinstance(layers, int) or isinstance(layers, bool):
            raise ValueError("异变层数必须是整数")
        if layers:
            self.mutation_count += layers
        pool = mutation_immunity_pool_for(self)
        immunities = list(self.mutation_immunities or ())
        slots = min(len(pool), self.mutation_count // MUTATION_IMMUNITY_INTERVAL)
        due = max(0, slots - sum(name in pool for name in immunities)) if layers > 0 and self.is_alive else 0
        return {
            "mutation_added": layers,
            "mutation_total": self.mutation_count,
            "lost": (self.is_alive and self.can_trigger_mutation_lost()
                     and self.mutation_count >= self.mutation_lost_threshold()),
            "mutation_immunity_due": due,
            "mutation_immunities": immunities,
        }

    def has_mutation_immunity(self, event: str) -> bool:
        """是否已免疫某条特殊事件（怪物异变叠层获得）。"""
        return event in (getattr(self, "mutation_immunities", []) or [])
    
    def effective_blood_limit(self):
        """当前生效血限：增殖是真正无穷约束，blood_limit保留既有基础账本。"""
        from .effect_overrides import sequence
        statuses = [(sequence(status, index), index, status.name)
                    for index, status in enumerate(self.__dict__.get("status_effects", ()) or ())
                    if status.name in {"无限血限", "饥饿"} and not status.is_expired]
        return math.inf if max(statuses, default=(0, 0, ""))[2] == "无限血限" else self.blood_limit

    def effective_mana_limit(self):
        """当前生效法限：【涌潮】的无限法限是真正无穷，mana_limit 保留基础账本。

        与 `effective_blood_limit`（【增殖】）同构；当前法力能否突破法限仍由
        `_current_ceiling` / `GameState.mana_overflow_exempt` 统一判定。
        """
        return math.inf if self.has_status("无限法限") else self.mana_limit

    def heal(self, amount: int, count_multiplier: int = 1, cancer_excluded: bool = False) -> dict:
        """回复生命。

        `count_multiplier` 影响癌变判定记账，不影响实际回复：
        【疯长】判定癌变时按双倍计。癌变只看单次实际生命增加量
        （结算后当前生命实际上升值，含血限封顶截断）；`cancer_excluded`
        为面板重设/连带调整血限类增加（如逆血、不限于此）登记，计入量为 0。

        2026-11-01 重构2：删掉 `allow_overflow` 死参数——"能否超过[血限]"
        已经由 `__setattr__` 统一判定（【增殖】的无限血限），
        本方法只负责写值，不再自带一份上限判断。
        """
        before = self.current_hp
        # 未绑定战斗引擎时 `__setattr__` 不封顶（局外不是战斗声明期），
        # 回复必须自己按同一条 ceiling 封顶，否则会凭空造出"局外过疗"。
        ceiling = self._current_ceiling("current_hp")
        gained = self.current_hp + amount
        self.current_hp = gained if ceiling == math.inf else min(ceiling, gained)
        actual = self.current_hp - before
        overheal = amount - actual
        # 癌变追踪：DM裁定删除过量回复双倍计入机制，
        # 受到的全部回复（含过量部分）一律按原值计入累计恢复量。
        self.total_healed += amount
        self.healed_this_battle += actual * max(1, int(count_multiplier or 1))
        _cancer_delta = max(0, int(actual)) * max(1, int(count_multiplier or 1))
        _doublings = int(getattr(self, "_cancer_next_doublings", 0) or 0)
        if _doublings:
            _cancer_delta *= (2 ** _doublings)
            self._cancer_next_doublings = 0
        self.last_healed_delta = 0 if cancer_excluded else _cancer_delta
        return {
            "heal_amount": amount,
            "actual_heal": actual,
            "hp_before": before,
            "hp_after": self.current_hp,
            "overheal": overheal
        }
    
    def _shield_batch_list(self) -> list:
        """格挡批次列表（惰性初始化；旧档只有 shield 总量时种一批持续2）。"""
        batches = self.__dict__.get("_shield_batches")
        if batches is None:
            batches = []
            if int(self.shield or 0) > 0:
                batches.append([int(self.shield), 2, False])
            self._shield_batches = batches
        return batches

    def _sync_shield_compat(self) -> None:
        batches = self.__dict__.get("_shield_batches") or []
        self._shield_turns_left = min((b[1] for b in batches), default=None)

    def _absorb_shield(self, amount: int) -> int:
        """从格挡批次中先扣最早到期的一批，返回实际吸收量（Q01）。"""
        amount = max(0, int(amount))
        if amount <= 0 or int(self.shield or 0) <= 0:
            return 0
        batches = self._shield_batch_list()
        drift = int(self.shield) - sum(b[0] for b in batches)
        if drift > 0:
            batches.append([drift, 2, False])
        order = sorted(range(len(batches)), key=lambda i: (batches[i][1], i))
        absorbed = 0
        timed_absorbed = 0
        for idx in order:
            if absorbed >= amount:
                break
            take = min(int(batches[idx][0]), amount - absorbed)
            if take <= 0:
                continue
            batches[idx][0] -= take
            absorbed += take
            if batches[idx][2]:
                timed_absorbed += take
        batches[:] = [b for b in batches if b[0] > 0]
        self.shield = max(0, int(self.shield) - absorbed)
        if int(self.shield or 0) <= 0:
            self._shield_effect_sequence = None
        if timed_absorbed:
            self._gedang_shield_remaining = max(
                0, int(getattr(self, "_gedang_shield_remaining", 0)) - timed_absorbed)
        self._sync_shield_compat()
        return absorbed

    def _remove_timed_shield(self, amount: int) -> int:
        """移除限时格挡（【格挡X】）批次剩余量，返回实际移除量。"""
        amount = max(0, int(amount))
        batches = self._shield_batch_list()
        removed = 0
        for b in batches:
            if removed >= amount:
                break
            if not b[2]:
                continue
            take = min(int(b[0]), amount - removed)
            b[0] -= take
            removed += take
        batches[:] = [b for b in batches if b[0] > 0]
        self.shield = max(0, int(self.shield) - removed)
        if int(self.shield or 0) <= 0:
            self._shield_effect_sequence = None
        self._sync_shield_compat()
        return removed

    def gain_shield(self, amount: int, duration: int = 2, timed: bool = False) -> int:
        """获得格挡（Q01统一入口）：每批独立持续duration个目标回合，先扣最早到期。

        格挡**没有**上限：格挡只写
        「可抵消等量伤害」，正文从未规定它不得超过[血限]，血限 36 的角色叠到
        68 盾是合法面板，不是假账。曾误以为这是"永远消耗不完的堆积"而擅自压帽，
        属自造规则，已撤销。负 amount（扣盾）只做下限 0 保护。
        """
        amount = int(amount)
        if amount > 0:
            batches = self._shield_batch_list()
            drift = int(self.shield or 0) - sum(b[0] for b in batches)
            if drift > 0:
                batches.append([drift, 2, False])
            elif drift < 0:
                excess = -drift
                for b in reversed(batches):
                    if excess <= 0:
                        break
                    cut = min(int(b[0]), excess)
                    b[0] -= cut
                    excess -= cut
                batches[:] = [b for b in batches if b[0] > 0]
            # 第三批§2：持续0立即结束——不建批次、不加盾（不再强制至少1）。
            if int(duration) > 0:
                _shield_was_zero = int(self.shield or 0) <= 0
                batches.append([amount, int(duration), bool(timed)])
                self.shield = int(self.shield or 0) + amount
                if _shield_was_zero:
                    # 格挡段生效戳：与状态共用实体时钟（add_status 的 _effect_sequence），
                    # 供伤害结算中「格挡/化力按生效先后」比较；已有盾时保留最早戳。
                    self._effect_sequence = int(getattr(self, "_effect_sequence", 0) or 0) + 1
                    self._shield_effect_sequence = self._effect_sequence
        elif amount < 0:
            self._absorb_shield(-amount)
            return self.shield
        self._sync_shield_compat()
        return self.shield
    
    def clear_shield(self):
        """清空格挡（[战终]统一清除）"""
        self.shield = 0
        self._shield_effect_sequence = None
        self._gedang_shield_remaining = 0
        self._shield_batches = []
        self._shield_turns_left = None
    
    def mana_cost(self, amount: int) -> int:
        """返回实际法力支出；愤怒状态与贪婪的偏爱均使正数消耗减半、向上取整。"""
        amount = max(0, int(amount))
        if amount > 0 and (self.has_status("愤怒") or "贪婪的偏爱" in getattr(self, "preferences", [])):
            amount = math.ceil(amount / 2)
        return amount

    def spend_mana(self, amount: int) -> bool:
        """消耗法力。愤怒与贪婪的偏爱：法力消耗减半（向上取整）。

        版本史（【勾魂】）：
        - 旧版「[回始]失去2X法力，持续∞」——已废止。
        - 2026-08-30 版「持续X回合无法获得法力」：随法力改为一池制
          （不再每[回始]回填）而一度失去作用对象。
        - 2026-09-09 DM裁定：改为**法力消耗翻倍**，在 spend_mana 里乘 2。
        - 恢复「无法获得[法力]」原意，翻倍逻辑撤销。
          此时战斗内已有多个法力来源（聚能/储能电池/守夜灯/承露盏/
          法术），效果重新有对象；判定位统一收敛到
          `can_gain_mana()` / `gain_mana()`，不再散落各处。
        """
        amount = self.mana_cost(amount)
        if self.current_mana < amount:
            return False
        before = self.current_mana
        self.current_mana -= amount
        self.notify_mana_changed(before, self.current_mana)
        return True

    def _relic_active_named(self, name: str) -> bool:
        """实体层查询「本实体或其所属轮回者是否实际持有并启用该遗物」。

        结算模型层仍从战斗引擎取权威判定（含封印、enabled），拿不到引擎时
        退到本局遗物/自身遗物列表——与 `GameState._relic_active` 同一口径。
        """
        if self.has_status(name) and name not in PASSIVE_DURABILITY:
            return True  # 旧实现经状态层挂载（读档兼容）；37 被动必须真有生效实例
        eng = (self.__dict__.get("_hp_engine_ref")
               or self.__dict__.get("_hp_intercept_ref"))
        owner = eng() if eng is not None else None
        if owner is not None:
            try:
                return bool(owner.state._relic_active(self, name))
            except Exception:
                pass
        holder = self.__dict__.get("_hp_state_ref")
        state = holder() if holder is not None else None
        if state is not None:
            try:
                return bool(state._relic_active(self, name))
            except Exception:
                pass
        return any(getattr(r, "name", "") == name and relic_passive_works(r)
                   for r in (getattr(self, "relics", ()) or ()))

    def can_gain_mana(self) -> bool:
        """当前是否允许获得[法力]。

        【勾魂】重做为转移道纹，「无法获得[法力]」效果
        整条撤销，本判定不再有封锁来源（保留方法供各法力来源统一调用）。
        """
        return True

    def gain_mana(self, amount: int) -> int:
        """获得[法力]的统一入口，返回**实际**获得量。

        - （旧【勾魂】「无法获得法力」已于 2026-11-08 随【勾魂】重做撤销；）
        - 其余情况按 [法限] 封顶，返回封顶后真正落到账上的数量。

        调用方若要 clamp_immortal_body（上限钳制），请在拿到返回值后
        按既有口径自行调用——那是 CombatEngine 的方法，Entity 层拿不到。
        """
        if amount <= 0:
            return 0
        gear_triggered = bool(self._relic_active_named("倍速齿轮"))
        if gear_triggered:
            # 倍速齿轮（2026-12-12 批次二）：获得法力时，实际获得的法力翻倍。
            amount *= 2
        if not self.can_gain_mana():
            return 0
        before = self.current_mana
        self.current_mana += amount
        ceiling = self._current_ceiling("current_mana")
        if ceiling != math.inf and self.current_mana > ceiling:
            self.current_mana = ceiling
        self.notify_mana_changed(before, self.current_mana)
        gained_now = self.current_mana - before
        p_state = _state_for_entity(self)
        if gear_triggered and gained_now > 0:
            # 倍速齿轮翻倍真实给法力：commit 扣 1 点耐久
            consume_holder_passive_durability(self, "倍速齿轮", state=p_state)
        return gained_now

    def get_status_effects(self, name: str) -> list[StatusEffect]:
        return [s for s in self.status_effects if s.name == name]
    
    def has_status(self, name: str) -> bool:
        return any(s.name == name and not s.is_expired for s in self.status_effects)
    
    def get_status_value(self, name: str) -> int:
        return sum(s.value for s in self.status_effects if s.name == name and not s.is_expired)
    
    def restore_temporary_damage(self, statuses: list) -> None:
        """【火行】到期／战终还回临时伤害：直接写生命，不算回复、不触发癌变；
        已归零者不还回（仍按总则在下回合开始死亡）。"""
        amount = sum(int(s.value) for s in statuses if s.name == "火行")
        if amount > 0 and self.is_alive and self.current_hp > 0:
            ceiling = self._current_ceiling("current_hp")
            restored = self.current_hp + amount
            self.current_hp = restored if ceiling == math.inf else min(ceiling, restored)

    def tick_status_effects(self, skip_names: tuple = ()) -> list[str]:
        """回合递减，返回已过期的效果名。skip_names 本拍不减。"""
        expired = []
        expired_objects = []
        remaining = []
        for s in self.status_effects:
            if s.name in skip_names or s.effect_data.get("manual_round_countdown"):
                # 【沉溺】等次数型状态只在目标真正即将进入回合时由战斗管线消费；
                # 普通回终不再额外递减一次，施加后的当前回合也不会误扣次数。
                remaining.append(s)
                continue
            if not s.tick():
                expired.append(s.name)
                expired_objects.append(s)
            else:
                remaining.append(s)
        self.status_effects = remaining
        self.restore_temporary_damage(expired_objects)
        if any(status.name == "变形" for status in expired_objects):
            # 变形到期＝换回原种族，先天遗物跟着换回去（失新得原）。
            self.restore_race_after_bianxing(expired_objects)
            self.notify_threshold_input_changed("种族")
        # 格挡分批计时（Q01）：每批独立持续2个目标回合，各自递减、各自到期消失。
        _batches = self.__dict__.get("_shield_batches")
        if _batches is None and int(self.shield or 0) > 0:
            _batches = self._shield_batch_list()
        if _batches:
            _kept = []
            _lost = 0
            _timed_lost = 0
            for _b in _batches:
                _b[1] -= 1
                if _b[1] <= 0:
                    _lost += int(_b[0])
                    if _b[2]:
                        _timed_lost += int(_b[0])
                else:
                    _kept.append(_b)
            self._shield_batches = _kept
            if _lost:
                self.shield = max(0, int(self.shield) - _lost)
                if int(self.shield or 0) <= 0:
                    self._shield_effect_sequence = None
            if _timed_lost:
                self._gedang_shield_remaining = max(
                    0, int(getattr(self, "_gedang_shield_remaining", 0)) - _timed_lost)
            self._sync_shield_compat()
        return expired
    
    def active_race_morphs(self) -> list[StatusEffect]:
        return [s for s in self.__dict__.get("status_effects", ())
                if s.name == "变形" and not s.is_expired
                and normalize_race(s.effect_data.get("identity")) in RACE_IDENTITIES]

    def begin_race_morph(self, race: str) -> tuple[dict, dict]:
        """记录整段变形的原种族；多层错开到期时不会复原成早已结束的任一层。"""
        previous = self.race
        active = self.active_race_morphs()
        earlier = active[0].effect_data if active else {}
        swap = swap_innate_relics(self, race, preferences=getattr(self, "preferences", None),
                                  permanent=False)
        return ({"identity": race, "pre_race": previous, "removed_innate": list(swap["removed"]),
                 "origin_race": earlier.get("origin_race", earlier.get("pre_race", previous)),
                 "origin_had_innate": earlier.get("origin_had_innate", bool(earlier.get(
                     "removed_innate", swap["removed"])))}, swap)

    def restore_race_after_bianxing(self, expired: tuple | list = ()) -> None:
        """恢复最新一层的种族，最后一层消失时恢复整段变形前的种族。"""
        if not self.is_alive:
            return
        live = self.active_race_morphs()
        if live:
            swap_innate_relics(self, normalize_race(live[-1].effect_data["identity"]),
                               preferences=getattr(self, "preferences", None), permanent=False)
            return
        for status in expired:
            if status.name != "变形":
                continue
            data = status.effect_data
            pre_race = data.get("origin_race", data.get("pre_race"))
            if pre_race in RACE_IDENTITIES:
                swap_innate_relics(self, pre_race, preferences=getattr(self, "preferences", None),
                                   add=data.get("origin_had_innate", bool(data.get("removed_innate"))),
                                   permanent=False)
                return

    def ordered_statuses(self, names: Optional[set[str]] = None) -> list[StatusEffect]:
        """按生效先后（effect_sequence）返回状态；未盖戳的旧状态稳定保留原列表顺序。

        调用者只决定自然时机与候选状态集合，不得用 X 值或道纹序列位置重排（B6）。
        """
        statuses = (status for status in self.status_effects
                    if names is None or status.name in names)
        return sorted(statuses, key=lambda status: status.ordering_key)

    def add_status(self, effect: StatusEffect):
        """添加状态效果；未显式给出极性时按规则表标注，生命周期仍由scope独立决定。"""
        # 第三批§2：持续0立即结束——已过期效果不入场、不合并刷新同名状态。
        if effect.is_expired:
            return
        if effect.polarity == EffectPolarity.NEUTRAL.value:
            buffs = {
                "固执", "贯穿", "急速", "洞察", "飞行",
                "全力", "疯狂", "必中", "洗劫", "逆鳞", "背负",   # 2026-10-11 删【嫁祸】
                "负岳索", "加速", "愤怒", "蓄锐·增",
            }
            debuffs = {
                "弱化", "无力", "减速", "破碎", "束缚", "封印", "冰冻",
                "坏死", "退化", "加害", "伤痕", "沉溺",
                "寄生", "蒙蔽", "手雷减攻", "被背负", "脆弱", "火行",  # 2026-10-11 删【衰败】
            }
            if effect.name in buffs:
                effect.polarity = EffectPolarity.BUFF.value
            elif effect.name in debuffs:
                effect.polarity = EffectPolarity.DEBUFF.value
        from .effect_overrides import crossed_opposition
        self._effect_sequence = max(getattr(self, "_effect_sequence", 0), len(self.status_effects),
            max((getattr(status, "effect_sequence", 0) for status in self.status_effects), default=0)) + 1
        effect.effect_sequence = self._effect_sequence
        for existing in reversed(self.status_effects):
            if existing.name == effect.name:
                # 相反效果之间不能把早先已被覆盖的数值并入后来新施加的一次，造成旧效果复活。
                if crossed_opposition(self, existing, effect):
                    break
                # 选择权持有者不同的同名状态不能合并：把「由 A 决定」并入「由 B 决定」
                # 等于让后一次施加静默吞掉前一次已付的代价，且两边的选择权无从区分。
                # 这类状态（【操纵】【篡改】）按来源各存一条，生效顺序仍由列表顺序决定。
                if (getattr(existing, "controller_runtime_id", None)
                        and getattr(effect, "controller_runtime_id", None)
                        and existing.controller_runtime_id != effect.controller_runtime_id):
                    continue
                if existing.merge_with(effect):
                    return
        self.status_effects.append(effect)
    
    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "entity_type": self.entity_type,
            "runtime_id": self.runtime_id,
            "world_region": self.world_region,
            "world_x": self.world_x,
            "world_y": self.world_y,
            "is_neutral": self.is_neutral,
            "preferences": list(getattr(self, "preferences", [])),
            "is_created_being": bool(getattr(self, "is_created_being", False)),
            "created_by_runtime_id": getattr(self, "created_by_runtime_id", ""),
            "created_being_vision_range": max(1, int(getattr(self, "created_being_vision_range", 1))),
            "is_summoned": bool(getattr(self, "is_summoned", False)),
            "is_dormant": bool(getattr(self, "is_dormant", False)),
            "blood_limit": "∞" if math.isinf(self.effective_blood_limit()) else self.blood_limit,
            "current_hp": self.current_hp,
            "mana_limit": self.mana_limit,
            "current_mana": self.current_mana,
            "action_count": self.action_count,
            "actions_carried_this_round": int(getattr(self, "actions_carried_this_round", 0) or 0),
            "actions_carried_next_round": int(getattr(self, "actions_carried_next_round", 0) or 0),
            "shield": self.shield,
            "shield_batches": [list(b) for b in (self.__dict__.get("_shield_batches") or [])],
            "is_flying": self.is_flying,
            "is_alive": self.is_alive,
            "removed_without_kill": self.removed_without_kill,
            "is_departed": self.is_departed,
            "departure_reason": self.departure_reason,
            "is_deployed": self.is_deployed,
            "battle_start_blood_limit": self.battle_start_blood_limit,
            "deployed_at_round": self.deployed_at_round,
            "attribute_points": self.attribute_points,
            "attribute_points_peak": self.attribute_points_peak,
            "fake_attribute_points": self.fake_attribute_points,
            "total_healed": self.total_healed,
            "mutation_count": self.mutation_count,
            "innate_race": self.innate_race,
            "world_turns_lived": self.world_turns_lived,
            "no_action_rounds": self.no_action_rounds,
            "no_damage_rounds": self.no_damage_rounds,
            "no_net_change_rounds": self.no_net_change_rounds,
            "net_change_this_round": self.net_change_this_round,
            "hp_changed_this_round": self.hp_changed_this_round,
            # 致死类特殊事件的进度：AI 必须能在面板上直接读到
            # 「迷失（10/50）」这种进度，禁止只给结果不给进度。
            "lethal_counters": {k: list(v) for k, v in self.lethal_counters().items()},
            "lethal_progress": self.lethal_progress(),
            "hp_ratio": round(self.hp_ratio, 2),
            "ai_memory": self.ai_memory,
            "dao_wen": {k: v.dao_wen.name for k, v in self.dao_wen.items()},
            "reversible_cost_layers": dict(getattr(self, "reversible_cost_layers", {})),
            "death_page_count": self.load_capacity, "pages_used": self.pages_used,
            "death_book": self.death_book,
            "page_spells": [dict(s) for s in self.page_spells],
            "deferred_damage": [dict(entry) for entry in getattr(self, "deferred_damage", [])],
            "pending_exhaust_mana": int(getattr(self, "pending_exhaust_mana", 0) or 0),
            # E3：新存档不再暴露独立 consumables 类别；耐久遗物并入 relics。
            "amnesia_refundable": [inst.dao_wen.name for inst in self.refundable_daowen()],
            "daowen_cooldowns": {
                k: {"battles": int(getattr(v, "cooldown_remaining", 0)),
                    "rounds": int(getattr(v, "cooldown_rounds_remaining", 0))}
                for k, v in self.dao_wen.items()
            },
            "ice_frozen_daowen": [k for k, v in self.dao_wen.items()
                                  if getattr(v, "ice_frozen", False)],
            "spells": [s.name for s in self.spells],
            "relics": [r.to_dict() for r in self.relics] + [c.to_dict() for c in getattr(self, "consumables", []) or []],
            "status_effects": [
                {"name": s.name, "value": s.value, "rounds": s.remaining_rounds,
                 "source": s.source, "polarity": s.polarity,
                 "controller_runtime_id": getattr(s, "controller_runtime_id", None),
                 "effect_sequence": getattr(s, "effect_sequence", 0),
                 "effect_data": dict(getattr(s, "effect_data", {}))}
                for s in self.status_effects
            ],
            "paused_status_effects": [
                {"name": s.name, "value": s.value, "rounds": s.remaining_rounds,
                 "source": s.source, "polarity": s.polarity,
                 "controller_runtime_id": getattr(s, "controller_runtime_id", None),
                 "effect_sequence": getattr(s, "effect_sequence", 0),
                 "effect_data": dict(getattr(s, "effect_data", {}))}
                for s in getattr(self, "paused_status_effects", [])
            ]
        }


def debt_limit_of(entity) -> float:
    """第2批§6：全角色同口径负债上限 = ⌈血限÷6 + 法限×2⌉。

    以生效血限/法限计：无限血限或无限法限时上限无穷。还债触发线为
    真实属性点余额 < -（本上限）（恰等于上限不触发）。
    """
    blood = entity.effective_blood_limit()
    mana = entity.effective_mana_limit()
    if math.isinf(blood) or math.isinf(mana):
        return math.inf
    return math.ceil(blood / 6 + mana * 2)


@dataclass
class GameState:
    """完整游戏状态"""
    # 游戏元数据
    pending_daowen_interrupts: list = field(default_factory=list)  # 特殊道纹提交给API的DM中断，随状态回滚/存档
    game_id: str = ""
    phase: str = "setup"
    # 战斗内强制顺序；正式战始会置为 await_round_start。
    combat_subphase: str = "player_actions"
    current_round: int = 0
    # 雕塑只按同一场战斗内连续的回终快照计数，按实体而非名称区分。
    sculpture_check_round: int = -1
    zero_mana_rounds: dict[str, int] = field(default_factory=dict)
    current_battle: int = 0     # 第几场战斗
    current_region: str = ""    # 当前副本
    # 已完成法术的全局完成序号；同条件触发按完成先来后到。
    spell_completion_serial: int = 0
    # 走马灯：待死者/指挥者指定接收者的页与掉落的书；已落定的页记录；随灵魂的书。
    pending_death_pages: list = field(default_factory=list)
    page_records: list = field(default_factory=list)
    soul: dict = field(default_factory=dict)
    # 协力施法：已发起、尚未发动的多人法术。
    # 只存纯 dict（引用以 "player:0" 等战斗 ref 记录），随 deepcopy 快照自然往返；
    # 战斗作用域：battle_start 开新战斗时清空。
    open_spells: list = field(default_factory=list)
    # 过路商人是独立中立角色，不属于轮回者/怪物阵营；库存与世界坐标单独保存。
    merchant: Optional[Entity] = None
    # 开放世界状态采用纯dict快照，避免地图/行动模块与战斗实体模型形成循环依赖。
    world_state: dict = field(default_factory=dict)
    # 开放世界战斗时暂存未参与本次遭遇的地图敌方单位，战终后恢复。
    world_enemy_reserve: list[Entity] = field(default_factory=list)
    world_encounter_entities: list[Entity] = field(default_factory=list)
    world_encounter_id: str = ""
    
    # 轮回者
    player: Optional[Entity] = None
    
    # 队友
    friends: list[Entity] = field(default_factory=list)
    employees: list[Entity] = field(default_factory=list)
    temp_friends: list[Entity] = field(default_factory=list)
    
    # 敌方
    enemies: list[Entity] = field(default_factory=list)

    # 角色性格特征：{runtime_id: {name, traits:{dimension: entry}}}
    # 实例级数据（键=Entity.runtime_id，同名不同实例互不共享）；
    # 只由 engine/personality.py 读写：行为推断写入、命零时经统一死亡管线删除；
    # 纯 dict 结构，随本类 deepcopy 快照 / pickle 存档自然往返，不写入任何角色模板。
    personality_traits: dict[str, dict] = field(default_factory=dict)
    
    # 资源
    attribute_points_peak: int = 0        # 玩家本局历史最高真实属性点余额 M，只升不降
    attribute_points: int = 20            # 属性点
    fake_attribute_points: int = 0        # 假属性点（罪孽都市假钞X产出；战斗中失去属性点时优先失去假属性点）

    def __setattr__(self, name, value):
        if name == "attribute_points_peak" and "attribute_points_peak" in self.__dict__:
            value = max(int(value), int(self.__dict__.get("attribute_points_peak", 0)))
        object.__setattr__(self, name, value)
        if name == "attribute_points" and "attribute_points_peak" in self.__dict__:
            if int(value) > int(self.__dict__.get("attribute_points_peak", 0)):
                object.__setattr__(self, "attribute_points_peak", int(value))
        # 玩家真实属性点余额存于 GameState；镜像同步峰值，避免状态快照出现两套玩家峰值。
        if name in {"attribute_points", "attribute_points_peak", "player"} and "attribute_points_peak" in self.__dict__:
            player = self.__dict__.get("player")
            if player is not None and hasattr(player, "attribute_points_peak"):
                peak = max(int(self.__dict__.get("attribute_points_peak", 0)),
                           int(getattr(player, "attribute_points_peak", 0)))
                object.__setattr__(self, "attribute_points_peak", peak)
                object.__setattr__(player, "attribute_points_peak", peak)

    def lose_attribute_points(self, amount: int) -> int:
        """玩家失去属性点（假属性点优先）。返回实际失去的真属性点数。"""
        amount = max(0, amount)
        use_fake = min(self.fake_attribute_points, amount)
        self.fake_attribute_points -= use_fake
        real = amount - use_fake
        self.attribute_points -= real
        return real
    
    # 遗物与消耗品
    relics: list[Relic] = field(default_factory=list)
    relics_pool: list[Relic] = field(default_factory=list)  # 遗物池（未获取的）
    relic_pool_initialized: bool = False
    # 【发现】：随机列出3个未持有候选后，必须由角色显式选1件。
    pending_relic_choices: list[str] = field(default_factory=list)
    # 【交易】剩余待发现的轮数（每完成一次3选1递减；0=没有排队）。
    pending_relic_discovery_rounds: int = 0
    pending_relic_source: str = ""
    # 开局从杀伐闭环【发现】初始道纹。
    pending_initial_daowen_choices: list[str] = field(default_factory=list)
    pending_initial_daowen_source: str = ""
    # 【典当】：轮回者发动后待领取的发现（每组3选1，choose_diandang_daowen 逐组领取）。
    pending_diandang_discoveries: list[list[str]] = field(default_factory=list)
    # 【衍生道纹】（2026-11-09）：一次衍生发现待选的 3 个未持有衍生道纹、母本与接收者。
    # 三项都是纯 list/str，随 deepcopy 快照 / pickle 存档自然往返；旧档缺字段时
    # 各 handler 一律用 getattr 兜底。
    pending_derivative_choices: list[str] = field(default_factory=list)
    pending_derivative_parent: str = ""
    pending_derivative_recipient: str = ""
    # 已融化者等待选择；其余候选按发现顺序保存稳定身份，轮到时重新核对资格。
    pending_redemption: dict = field(default_factory=dict)
    pending_redemption_candidates: list[dict] = field(default_factory=list)
    # 消耗品【发现】候选（如扭曲都市完成事件后的工具发现）。
    pending_item_choices: list[str] = field(default_factory=list)
    pending_item_source: str = ""
    # 【锻造】（2026-11-02 实装）：本次发现领取时把当前耐久/上限覆盖成 X；0 表示不覆盖。
    pending_item_bonus_uses: int = 0
    # 【锻造】每次发动的 rolls 名序号，保证同回合多次发动的抽取可复现且不互相复用。
    forge_discovery_count: int = 0
    # 两阶段怪物决策：prepare产生的合法选项与一次性token；resolve后清空。
    pending_monster_phase: dict = field(default_factory=dict)
    # 两阶段攻击：prepare绑定行动者、逐击合法目标与反应选项；resolve后清空。
    pending_attack: dict = field(default_factory=dict)
    # 二档【探索】一次抽取两个未遇事件，首个结算后按顺序激活其余事件。
    pending_event_queue: list[str] = field(default_factory=list)
    # 事件产生的跨行动/跨战斗确定性状态，键均由事件handler登记。
    event_modifiers: dict[str, Any] = field(default_factory=dict)
    # 显式作用域账本：只登记需要按回合/战斗回滚的面板字段变化。
    # 代价、伤害、资源支出与永久成长不进入可逆账本。
    # 死斗对手自己的遗物。可选效果由对手决定是否发动，不跟挑战者的 state.relics 混用。
    opponent_relics: list[Relic] = field(default_factory=list)
    opponent_artifacts_owned: list[str] = field(default_factory=list)
    opponent_dragon_tail_sacrifice_declared: str = ""
    consumables: list[Consumable] = field(default_factory=list)
    # 抵扣X封印的玩家遗物 {遗物名: 剩余回合}，[回终]-1，归零解封（封印期间不触发 process_relics）
    sealed_relics: dict = field(default_factory=dict)
    # 豪夺：玩家/敌人互相夺取的遗物临时寄存
    #   player_stolen_from_player：{name: {"remaining":int}}——理论上罕见，留结构占位
    #   实体.stolen_relics 在 Entity 上（玩家侧实际使用 state.stolen_relics 统一管理）
    stolen_relics: dict = field(default_factory=dict)
    
    # 战场公开频道：双方与观战者共享的台词记录。
    # 条目只含 {round, battle, speaker, posture, text}——**禁止**任何真伪字段
    # （"你都标出来了，还猜什么"）。纯 dict 结构，随 deepcopy 快照 / pickle 存档往返。
    # 只有 sim/duel_pvp.py 之类的表现层调用 engine.dialogue.utter() 写入；
    # TacticalAI 一律不读（红线 E：不碰 AI 判断）。
    battle_channel: list[dict] = field(default_factory=list)

    # 残韵核心＝本局遗物池中【残韵核心】的耐久（唯一事实源）。
    @property
    def resonance_core(self) -> int:
        return get_resonance_core(self)

    @resonance_core.setter
    def resonance_core(self, value: int) -> None:
        set_resonance_core(self, value)

    # 兼容视图：旧调用按类型键读写，内部映射到同一份核心耐久（见 ResonanceView）。
    @property
    def resonance(self) -> "ResonanceView":
        return ResonanceView(self)

    @resonance.setter
    def resonance(self, mapping) -> None:
        # 旧调用：类型→数量。合并后按总量折算成核心耐久。
        try:
            total = sum(int(v) for v in dict(mapping or {}).values())
        except (TypeError, ValueError):
            total = 0
        set_resonance_core(self, total)

    def __setstate__(self, state) -> None:
        # 旧 pickle 存档把残韵存成独立 dict 字段（类型→数量）；读档边界合并成
        # 【残韵核心】耐久（按总量折算），此后不再落任何独立库存。
        legacy = state.pop("resonance", None)
        # Q07：轮转字段改名（duel_turn→turn_side 等）；旧 pickle 存档按键名迁回。
        for legacy_key, new_key in (("duel_turn", "turn_side"),
                                    ("duel_tie_alternating", "turn_tie_alternating"),
                                    ("duel_round_first", "turn_round_first"),
                                    ("duel_rounds_started", "turn_rounds_started")):
            if legacy_key in state and new_key not in state:
                state[new_key] = state.pop(legacy_key)
            else:
                state.pop(legacy_key, None)
        self.__dict__.update(state)
        self.__dict__.setdefault("minghun_pairs", {})
        if legacy:
            self.resonance = legacy

    # 龙心
    dragon_hearts: list[LongJiXin] = field(default_factory=list)
    
    # 法器
    artifacts: list[dict] = field(default_factory=list)
    
    # 死者之书
    # 系统记录与玩家遗言分开保存，避免结构化遗言退化为日志字符串。
    # 遗言的事实源是 死者之书.md；death_book_legacies 只是启动/审核后从文件装回的缓存。
    # 癌变不再为【休整】提供永久恢复量加成（原 rest_heal_bonus
    # 字段已删除），吸收癌变怪物的奖励统一为【无限肉块】（见 规则正文·癌变）。
    death_book_wisdom: list[str] = field(default_factory=list)
    death_book_legacies: list[dict[str, str]] = field(default_factory=list)
    death_book_capacity: int = 20  # 遗言每段字数上限
    death_inheritance_queued: bool = False
    pending_death_draft: dict[str, str] = field(default_factory=dict)
    last_death_cause: str = ""
    
    # 封存候选人（最终的冠冕）
    sealed_candidate: Optional[dict] = None
    # 封存按阶级分槽存放：完整通关者连同队伍封存入其副本阶级的槽（仅作档案，
    # 供日后取用研究；最终死斗已删除，不再有擂主队列战）。
    sealed_candidates: dict = field(default_factory=dict)  # {阶级: [候选快照, ...]}

    # 阶级推进与无尽模式
    # unlocked_tier：已解锁的最高副本阶级。开局只能选阶级≤它的副本；完整通关某阶副本
    # （带冠冕脱离）后解锁下一阶（持久化在 data/progression.json，跨轮回有效——"通关者进入
    # 下一阶级副本"落在轮回者血脉上，而不是落在已被封存的单个角色身上）。
    # endless_mode/endless_cycle：通过五阶通关后进入无尽模式；cycle 是第几轮无尽，
    # 每轮结束时+1，用于强度递增。
    MAX_TIER = 5  # 阶级推进的终点（五阶·启示录）；再往上就是无尽模式

    # 默认值在引擎构造时被进一步处理：跨轮回持久文件不存在时视为当前已实现阶级都已解锁，
    # 以便与"旧版本开局能直接选二阶乱葬岗"兼容；只有从持久文件显式读出 1（新轮回从一阶起）
    # 或通过 _advance_region_unlock 把值压回 1 时，阶级门禁才真的生效。
    # PROGRESSION_ENABLED=False时此值实际不参与门禁，保留是为未来启用做准备。
    unlocked_tier: int = 1
    endless_mode: bool = False
    endless_cycle: int = 0
    
    # 员工相关
    blacklist_level: int = 0     # 黑名单计数（每累计3名员工因拒付工资/解雇/死亡离队+1，≥3触发is_blacklisted）
    is_blacklisted: bool = False

    # 战终工资结算（出战支援）：{员工名: 应付工资}，非空时 battle_end 阻塞，需先逐个 pay_employee_wage 决策
    pending_wage_decisions: dict[str, int] = field(default_factory=dict)

    # 雇佣后"发现并选择一种转化道纹"：{员工名: [3个候选道纹名]}，未选择前该员工暂不持有转化道纹
    pending_daowen_choices: dict[str, list[str]] = field(default_factory=dict)

    # 事件登记的"下一场战斗额外出现的怪物"（如龙心谷"追求者·拿走口粮"），[战始]出怪时读取并额外加入
    forced_monsters_next_battle: list[dict] = field(default_factory=list)

    # 任务单一（2026-12-29）：进地区时的怪物快照（Σ/人数/每只点数P/地区/无尽）。
    # 随存档保存；局内赚点/队友死亡/中途加入/变形不重算，换地区或撤离后重算。
    region_monster_snapshot: dict = field(default_factory=dict)
    # 本轮回已撤离地区（带【最终的冠冕】撤离并领终音法器后登记）。
    # 同一地区只登记一次；玩家主动结束本轮回到新轮回者时清零。无尽开放条件=长度≥3。
    evacuated_regions_this_cycle: list[str] = field(default_factory=list)
    # 最后一次撤离的地区（返工单 #181-3）：撤离会清空 current_region，
    # 主动"结束本次轮回"时按本字段对应的封存格归档。
    last_evacuated_region: str = ""

    # 【封印X】的暂离队列：元素为
    #   {"monster": Entity, "return_round": int, "delay_rounds": int,
    #    "home": str, "index": Optional[int]}
    # 暂离不是死亡/永久离场，仍阻塞战终；到达回合始时把原实体放回它原本所在的容器。
    # 【封印】放开到任意目标（含[朋友]/[员工]/造物与施法者
    # 自己），因此队列不再只装怪物，home/index 记录原址——
    #   * "enemies"/"friends"/"employees"/"temp_friends" —— 从对应 list 摘走再插回原下标；
    #   * "player" —— state.player 是单字段，摘不走，改为就地打 `_delayed_by_seal`
    #     标记（见 detach_from_field），回场时清标记即可。
    # 字段名保留 delayed_monster_reentries 是为了不打断既有调用方与存档。
    delayed_monster_reentries: list[dict] = field(default_factory=list)


    # 养蛊场（怪物互斗）训练模式：开启后怪物阶段的合法目标从「玩家侧」扩为「其它怪物」，
    # 并允许逐个 actor 提交（严格交替，避免先手方一次结算全场）。默认 False——
    # 怪物行动自由化：打开后不再强制怪物发动道纹，
    # 每只怪物每回合有 2 个「行动槽」——1 次攻击或 1 次道纹各占 1 槽，
    # 允许「连续两次攻击」「连续两次道纹」「一攻一道纹」，也可以只出 1 槽。
    # 默认 False——正式玩法与既有测试完全不受影响。
    # 【最终的冠冕】世界事件的结算记录（脱离副本时写入；reason/actor/世界回合）。
    dungeon_exit: dict = field(default_factory=dict)
    # 当前该谁出手("player_side"/"opponent_side")
    turn_side: str = ""
    # 单人排队（要求 G1）：本回合出手次序（runtime_id）
    turn_order: list = field(default_factory=list)
    # 先手三项属性完全相同时：首回合随机，之后每回合交换先手方。
    turn_tie_alternating: bool = False
    turn_round_first: str = ""
    turn_rounds_started: int = 0

    # 龙心谷"炼心"：待生效标记；下一次玩家实际支付数值型代价后转化为对应类型的【××龙心】消耗品
    pending_lianxin: bool = False
    pending_sha_qi_choices: list = field(default_factory=list)  # 旧存档兼容字段，不再由任何动作写入
    dead_monsters: list = field(default_factory=list)  # 旧字段名兼容：本场已命零且尚未被招魂的角色
    # 战斗事件流（唯一事实源，只增不改）。CombatEngine.event_stream 是它的别名视图。
    # 只登记“发生了什么”，每条事件的 ctx 字段挂 EffectContext 快照回答“为什么发生”。
    # 纯观测用：任何战斗规则都不得依赖本列表做判定。
    combat_events: list = field(default_factory=list)
    pending_sha_qi_mode: str = ""  # 旧存档兼容字段，不再由任何动作写入

    # 熔谷终音"真龙之心"：代价累积账本（废除「龙性」货币）。
    # 不再是可支配资源——玩家实际支付的数值型【代价】自动累加，满 12 点换 1 件
    # 未持有的龙族遗物。已解锁的龙族项目以【遗物】形式存放在 self.relics（tags含"龙族"）。
    dragon_cost_points: int = 0
    # 断尾求生：预先声明"若本次伤害会使自身命零，移除该龙族遗物来抵消伤害"；为空=未声明保护
    dragon_tail_sacrifice_declared: str = ""

    # 终音法器（三选一/四选一后获得的具名法器，跨副本共享同一个列表）
    artifacts_owned: list[str] = field(default_factory=list)
    # 罪业金库/教父左轮等法器自身状态
    godfather_revolver_uses: int = 0
    # 死斗胜利后待选择的终音法器所属副本（非空=等待choose_terminal_artifact）
    pending_terminal_region: str = ""
    # 共心环：本场战斗选定的可共享龙心类型（空=未选定/未持有共心环）
    shared_dragon_heart_type: str = ""
    # 冥婚契约（第2批Q18）：本场配对 {runtime_id: partner_runtime_id}，每场战始重建。
    minghun_pairs: dict = field(default_factory=dict)
    # 负岳碑：预先声明保护的稳定实体引用（friend:index / employee:index）。
    fuyuebei_declared: list[str] = field(default_factory=list)

    # 初拥之夜：待选择标记；1~7按各自类型授予且不可重复，8号保留触发权。
    # 按项目名称记录历史，包含已消耗/移除的项目（尤其是消耗品【血翼】）。
    first_embrace_history: list[str] = field(default_factory=list)
    pending_first_embrace: bool = False
    # 仅当初拥之夜由撤离（领取猩红尖牙）触发时非空：值为待登记撤离的地区名，
    # 完成本次选择（非"封存血脉"）后登记撤离并回选地区（任务单一 2026-12-29，不再封存）。
    seal_pending_after_embrace: bool | str = False
    # 初拥之夜的血族遗物存放在 self.relics（tags含"血族"）；【真理】已迁为道纹。
    # first_embrace_traits 只读列出仍属遗物的血族项目，见下方 property。
    chizu_names: list[str] = field(default_factory=list)
    # 旧 pickle 兼容字段；【真理】冷却现存于 DaoWenInstance.cooldown_remaining。
    truth_eye_cooldown: int = 0


    # 属性点（唯一货币池：开局预算余额＋命零转移＋事件/遗物收益；可兑血限/法限）
    allocated_blood: int = 0     # 已分配血限（从属性点）
    
    # ---- 血族遗物视图：仍属遗物的血族项目由 relics 作为唯一事实源 ----
    # 【真理】是例外，现存于 Entity.dao_wen；其余血族遗物继承销毁、交换、封印等通则。

    def _relic_names_by_tag(self, tag: str) -> list[str]:
        return [r.name for r in self.relics if tag in r.tags]

    @property
    def dragon_traits(self) -> list[str]:
        """龙族遗物名单（对 relics 的只读视图）。"""
        return self._relic_names_by_tag("龙族")

    @property
    def first_embrace_traits(self) -> list[str]:
        """初拥授予且仍属遗物的血族项目名单（【真理】作为道纹不在此视图）。"""
        return self._relic_names_by_tag("血族")

    @property
    def opponent_dragon_traits(self) -> list[str]:
        """死斗对手的龙族遗物名单（对 opponent_relics 的只读视图）。"""
        return [r.name for r in self.opponent_relics if "龙族" in r.tags]

    @property
    def opponent_first_embrace_traits(self) -> list[str]:
        """死斗对手的血族遗物名单（对 opponent_relics 的只读视图）。"""
        return [r.name for r in self.opponent_relics if "血族" in r.tags]

    def apply_heal(
        self, entity: Entity, amount: int,
        ctx: Optional[EffectContext | dict] = None,
        count_multiplier: int = 1,
        cancer_excluded: bool = False,
    ) -> dict:
        """统一回复入口；玩家侧溢出回复会被【龙血瓶】转为可提取耐久。

        ctx 为兼容层来源上下文；未传时保持原回复行为，并在返回明细中给出 warning。
        """
        # 结算生命周期记账（engine/resolution.py）：状态层拿不到引擎，
        # 经既有观察者表解析（combat_events.engine_for_state）；拿不到就跳过记账
        # ——本函数也可在纯 GameState 单测里独立调用。
        _heal_engine = engine_for_state(self)
        _hp_before = entity.current_hp
        with resolution_frame(_heal_engine, KIND_HEAL,
                              getattr(entity, "name", "?"), amount):
            try:
                return self._apply_heal_inner(entity, amount, ctx,
                                              count_multiplier=count_multiplier,
                                              cancer_excluded=cancer_excluded)
            finally:
                note_delta(_heal_engine, "hp", _hp_before, entity.current_hp)

    def _apply_heal_inner(self, entity: Entity, amount: int,
                          ctx: Optional[EffectContext | dict] = None,
                          count_multiplier: int = 1,
                          cancer_excluded: bool = False) -> dict:
        """回复的实现体（对外契约见 apply_heal）。

        【第一杯】：持有者受到的回复翻倍（唯一事实源 `heal_multiplier`）。
        倍率在进入实现体的第一行生效，所以回复明细、`total_healed`
        （癌变累计）与战斗事件里的数值都是**翻倍后**的真实值，不存在
        "账上一份、面板另一份"。
        """
        # 【百炼】窗口标记：使用消耗品期间回复数值翻倍（标记只在 consume
        # 同步结算窗口内存在，见 handlers/items.py）。
        amount = amount * self.heal_multiplier(entity) \
            * int(getattr(self, "_consumable_effect_multiplier", 1) or 1)
        heal_ctx = normalize_context(ctx)
        if heal_ctx is None:
            heal_ctx = make_context(
                timing=self.phase or "unknown", source="legacy_heal", source_type="legacy",
                target=entity, mechanic="heal", subtype="legacy", amount=amount,
                tags={"legacy_context"},
            )
            legacy = True
        else:
            legacy = False
            if heal_ctx.mechanic != "heal":
                heal_ctx = make_context(
                    timing=heal_ctx.timing, source=heal_ctx.source,
                    source_type=heal_ctx.source_type, actor=heal_ctx.actor,
                    target=heal_ctx.target or entity, owner=heal_ctx.owner,
                    mechanic="heal", subtype=heal_ctx.subtype, amount=heal_ctx.amount or amount,
                    tags=heal_ctx.tags, event_id=heal_ctx.event_id,
                    parent_event_id=heal_ctx.parent_event_id,
                )
        self.link_entity(entity)
        # 坏死封锁所有来源的回复，包括消耗品；不累计治疗、不产生溢出收益。
        if entity.has_status("坏死"):
            return {"heal_amount": amount, "actual_heal": 0,
                    "hp_before": entity.current_hp, "hp_after": entity.current_hp,
                    "overheal": 0, "blocked_by": "坏死", "heal_ctx": heal_ctx.to_dict()}
        # 【增殖】无限血限持有者当前生命可超出[血限]，回复不再封顶
        # （溢出量归零，【忘忧香】/【龙血瓶】无溢出可吃——没有溢出，只有实打实的血）。
        # 2026-11-01 重构2：上限判定由 Entity.__setattr__ 统一完成（猩红果实/
        # 无限血限），此处不再传参——`heal` 的 allow_overflow 已删除。
        detail = entity.heal(amount, count_multiplier=count_multiplier, cancer_excluded=cancer_excluded)
        if count_multiplier != 1:
            # 让战报/审计看得见「回同样的血，账记两倍」这条特例。
            detail["heal_count_multiplier"] = count_multiplier
        detail["heal_ctx"] = heal_ctx.to_dict()
        heal_events = getattr(entity, "_heal_events", None)
        if heal_events is None:
            entity._heal_events = []
            heal_events = entity._heal_events
        heal_events.append(detail["heal_ctx"])
        if legacy:
            detail["context_warning"] = "回复缺少EffectContext；已按legacy来源兼容记录"
        overheal = detail.get("overheal", 0)
        # 【忘忧香】按**持有者阵营**结算（不只看玩家）：
        #   · 玩家侧实体（含朋友/员工）→ 看本局玩家遗物池；
        #   · 敌方轮回者 → 看 opponent_relics；
        #   · 其他实体 → 看自身 relics。
        wangyou_holder = None
        if self.on_player_side(entity):
            wangyou_holder = self.player
        elif self.on_enemy_side(entity) and entity.entity_type == "轮回者":
            wangyou_holder = entity
        elif any(r.name == "忘忧香" for r in getattr(entity, "relics", ()) or ()):
            wangyou_holder = entity
        if overheal > 0 and wangyou_holder is not None and self._relic_active(wangyou_holder, "忘忧香"):
            entity.gain_shield(overheal)
            consume_holder_passive_durability(wangyou_holder, "忘忧香", state=self)
            detail["wangyouxiang_block"] = overheal
            detail["wangyouxiang_ctx"] = make_context(
                timing=heal_ctx.timing, source="忘忧香", source_type="relic",
                actor=entity, target=entity, owner=entity,
                mechanic="shield", subtype="overheal_to_block", amount=overheal,
                tags={"overheal", "block", "wangyouxiang"},
                parent_event_id=heal_ctx.event_id,
            ).to_dict()
        # 【龙血瓶】是玩家的消耗品，只有玩家侧溢出才进瓶。
        if overheal > 0 and self.on_player_side(entity):
            bottle = next((item for item in self.consumables if item.name == "龙血瓶"), None)
            if bottle is not None:
                # 忘忧香先转化格挡，剩余溢出再进龙血瓶；两者同时存在时忘忧香优先。
                remaining = overheal - detail.get("wangyouxiang_block", 0)
                if remaining > 0:
                    bottle.current_uses += remaining
                    bottle.max_uses += remaining
                    detail["dragon_blood_bottle_stored"] = remaining
                    detail["dragon_blood_bottle_ctx"] = make_context(
                        timing=heal_ctx.timing, source="龙血瓶", source_type="consumable",
                        actor=entity, target=entity, owner=entity,
                        mechanic="heal_storage", subtype="overheal", amount=remaining,
                        tags={"overheal", "storage"}, parent_event_id=heal_ctx.event_id,
                    ).to_dict()
        self.emit_combat_event(
            CombatEventType.HEAL_APPLIED,
            actor=heal_ctx.actor, target=entity, ctx=detail["heal_ctx"],
            heal_amount=amount,
            actual_heal=detail.get("actual_heal", 0),
            overheal=detail.get("overheal", 0),
            hp_before=detail.get("hp_before"),
            hp_after=detail.get("hp_after"),
        )
        return detail

    def emit_combat_event(
        self, event_type: CombatEventType, *,
        actor: Any = None, target: Any = None,
        ctx: Optional[dict] = None, **data: Any,
    ) -> CombatEvent:
        """向战斗事件流登记一条“发生了什么”。纯观测，不参与任何规则判定。"""
        def _name(ref: Any) -> str:
            # ref 可能是实体，也可能已经是 EffectContext.to_dict() 降级后的名字字符串
            # （例如 Hook 用 normalize_context(detail["ctx"]) 还原出来的上下文）。
            if ref is None:
                return ""
            if isinstance(ref, str):
                return ref
            return getattr(ref, "name", "")

        event = CombatEvent(
            event_type=event_type,
            battle_no=self.current_battle,
            round_no=self.current_round,
            actor_name=_name(actor),
            target_name=_name(target),
            data=data,
            ctx=ctx,
        )
        self.combat_events.append(event)
        # 通用事件分发观察者（CombatEngine 在战斗实例构造时注册）：
        # 所有事件类型经此进入机制系统；无观察者（局外/无战斗上下文）时零行为变化。
        observer = get_combat_event_observer(self)
        if observer is not None:
            observer(event, raw_actor=actor, raw_target=target)
        return event

    def on_player_side(self, entity: Entity) -> bool:
        """必须用 is，不能用 dataclass 相等。"""
        if entity is None:
            return False
        if self.player is not None and entity is self.player:
            return True
        for e in self.friends:
            if e is entity:
                return True
        for e in self.employees:
            if e is entity:
                return True
        for e in self.temp_friends:
            if e is entity:
                return True
        return False

    def on_enemy_side(self, entity: Entity) -> bool:
        """必须用 is，不能用 dataclass 相等。"""
        if entity is None:
            return False
        for e in self.enemies:
            if e is entity:
                return True
        return False

    def camp_of(self, entity: Entity) -> str:
        """阵营的唯一口径：实体自填的 `camp` 优先，否则按二元敌我推导。

        敌对＝阵营不同。二元战斗下这就是「玩家侧 vs 敌方」，多阵营场景
        （养蛊场里每只怪物自成一营）不需要任何模式开关，只需填 `camp`。
        """
        if entity is None:
            return ""
        camp = getattr(entity, "camp", "") or ""
        if camp:
            return camp
        return "player_side" if self.on_player_side(entity) else "opponent_side"

    def are_hostile(self, actor: Entity, target: Entity) -> bool:
        """两个实体是否敌对：同一实体不算，参战者之间只按阵营判定。"""
        if actor is None or target is None or actor is target:
            return False
        if not getattr(actor, "in_combat", True) or not getattr(target, "in_combat", True):
            return False
        return self.camp_of(actor) != self.camp_of(target)

    # ---- 【第一杯】倍率----
    # 旧条文「每次回复额外+50%、[回终]未回复则流血10、免疫癌变」全部废止；
    # 新条文「你受到的[回复]与失去的生命翻倍」。两条倍率都只读这一处，
    # 引擎其它地方不得再各写一份判断（朋友/员工不继承由 side_has 保证）。
    FIRST_CUP = "第一杯"
    FIRST_CUP_MULTIPLIER = 2

    def heal_multiplier(self, entity: Entity) -> int:
        """【第一杯】：该实体受到的[回复]倍率（非持有者=1）。

        入口唯一：所有回复都经 `apply_heal` → `_apply_heal_inner`，
        倍率在那里生效，因此单次回复增量（癌变阈值判定）、回复事件与「回复量」本身
        三者天然一致。
        """
        return self.FIRST_CUP_MULTIPLIER if self.side_has(entity, self.FIRST_CUP) else 1

    def life_loss_multiplier(self, entity: Entity) -> int:
        """【第一杯】：该实体失去的生命倍率（非持有者=1）。

        只作用于**有明确数值的失去生命**：伤害、数值型【代价】（生命）、
        直接失血（千荆甲反噬等）。血限被压低导致的当前生命封顶、以及
        「当前生命直接置0」的命零类效果（癌变/迷失·迷失/雕塑等）不带数值、
        也不翻倍——它们不是"失去生命"，是判定归零。
        """
        return self.FIRST_CUP_MULTIPLIER if self._relic_active(entity, self.FIRST_CUP) else 1

    def _relic_active(self, entity: Entity, name: str) -> bool:
        """遗物持有判定。

        - 归属查 `side_has`（玩家＝本局 relics；敌方轮回者＝opponent_relics）；
        - 玩家侧再查 sealed_relics：被【豪夺/封印】封住的遗物不生效（原口径）。
        新遗物（千荆甲等）的触发一律经本函数，避免各处各写一份持有判定。
        - 启用归类：遗物对象 enabled=False 时不生效，
          与封印并列为「持有但不生效」的第二种状态，不另设名单。
        """
        if entity is None:
            return False
        if name in PASSIVE_DURABILITY:
            # 37 固定耐久被动：任一有效实例（未耗尽、性格允许被动、启用）即可生效。
            sealed = (self.sealed_relics if entity is self.player
                      else getattr(entity, "sealed_relics", {})) or {}
            if sealed.get(name, 0) > 0:
                return False
            return bool(passive_relic_instances(entity, name, state=self))
        if not self.side_has(entity, name):
            return False
        relic = self._relic_object(entity, name)
        if relic is not None and not getattr(relic, "enabled", True):
            return False
        if entity is self.player:
            return self.sealed_relics.get(name, 0) <= 0
        # 非玩家持有者的封印记在实体自身的 sealed_relics 上（【封印】对造物/怪物遗物
        # 生效的唯一口径）。此前这里直接返回 True，导致封印对它们形同虚设。
        return (getattr(entity, "sealed_relics", {}) or {}).get(name, 0) <= 0

    def _relic_object(self, entity: Entity, name: str) -> Optional[Relic]:
        """按归属找到名为 name 的遗物对象（找不到返回 None，如法器名不在遗物列表）。"""
        if entity is None:
            return None
        if entity is self.player:
            pool = self.relics
        elif entity.base_entity_type == "轮回者" and self.on_enemy_side(entity):
            pool = self.opponent_relics
        else:
            pool = getattr(entity, "relics", ()) or ()
        return next((r for r in pool if r.name == name), None)

    def enabled_relic_names(self) -> set:
        """本局玩家当前生效中的遗物种名集合。"""
        return {r.name for r in self.relics if getattr(r, "enabled", True)}

    def relic_acquisition_locked(self, holder: Optional[Entity], incoming: Optional[Relic] = None) -> bool:
        """C6 痴迷锁定：持有者持有【痴迷】遗物期间遗物栏锁定，拦截一切获取。

        锁定完全由「当前持有痴迷遗物」派生：失去持有即解除（可豪夺/转移）。
        incoming 为正在进入持有栏的那件时按身份排除其自身（获得痴迷本身、
        或对已持痴迷重复登记不算被拦截）；第二件痴迷同样被拦截。
        """
        if holder is None:
            return False
        for item, _owner in held_relic_entries_for(self, holder):
            if item is incoming:
                continue
            if getattr(item, "personality", "") == "痴迷":
                return True
        return False

    def apply_obsession_exclusivity(self, holder: Entity, keep: Relic) -> list:
        """C6 痴迷进入持有栏的排他落点：丢弃持有者其他遗物（【偏执】保留）。

        残韵核心不可丢弃（只能经【使用残韵】消费），同样保留。被丢弃者
        即销毁。返回被丢弃的遗物实例列表。
        """
        discarded: list = []
        if holder is None or keep is None:
            return discarded
        for item, _owner in held_relic_entries_for(self, holder):
            if item is keep:
                continue
            if getattr(item, "name", "") == RESONANCE_CORE_NAME:
                continue
            if getattr(item, "personality", "") == "偏执":
                continue
            discarded.append(item)
        for item in discarded:
            self.discard_held_relic(holder, item)
        return discarded

    def note_relic_gained(self, relic: Relic, initial: bool = False,
                          holder: Optional[Entity] = None) -> bool:
        """合法获得遗物的统一归口：默认启用（2026-12-10：启用槽上限已删除）。

        性格来源规则：开局（含开局发现）与初始/血统 trait 传 initial=True 保持原性格（默认 ""）；
        其余局内新获得在未带性格时获得「猜疑」（不覆盖已有性格）；「否认」立即按身份销毁。

        C6 痴迷锁定经此兜底：持有者已持有【痴迷】遗物时，任何新获得的
        遗物在归口处按身份回滚移出持有栏并返回 False（玩家侧正式路径另有
        事前门禁给出明确失败）。残韵核心是系统计数件，不受锁定拦截。
        """
        relic.enabled = True
        if holder is None:
            holder = find_relic_holder(self, relic) or self.player
        if (getattr(relic, "name", "") != RESONANCE_CORE_NAME
                and self.relic_acquisition_locked(holder, incoming=relic)):
            self.discard_held_relic(holder, relic)
            return False
        if not initial and not getattr(relic, "personality", ""):
            relic.personality = RELIC_SUSPECT
            relic.personality_battles = 0
        apply_relic_personality(relic, holder=holder, state=self)
        return True

    # 2026-12-10 裁定：删除 enforce_enabled_relic_limit（启用槽上限全套删除）。

    def held_relics(self, owner: Entity, *, operator: Entity | None = None, durable=False):
        """统一枚举遗物和旧档耐久条目，返回实际对象，避免两个入口重复生效。"""
        if owner is None:
            return
        legacy = self.consumables if owner is self.player else getattr(owner, "consumables", ())
        seen = set()
        for pool in (legacy or (), self._relic_pool_for(owner)):
            for item in pool:
                if id(item) in seen:
                    continue
                if durable and (getattr(item, "current_uses", None) is None
                                or item.name in PASSIVE_DURABILITY):
                    continue
                seen.add(id(item))
                if operator is not None and not can_operate_relic(item, operator, owner):
                    continue
                yield item

    def discard_held_relic(self, owner: Entity, item: Relic) -> None:
        """按对象移除，不能误删另一件同名或值相同的遗物。"""
        legacy = self.consumables if owner is self.player else getattr(owner, "consumables", [])
        for pool in (legacy, self._relic_pool_for(owner)):
            if pool:
                pool[:] = [entry for entry in pool if entry is not item]

    def _relic_pool_for(self, entity: Optional[Entity]) -> list:
        """按实体归属找遗物池（与 _relic_object 的三分支同一口径）。"""
        if entity is None:
            return []
        if entity is self.player:
            return self.relics
        if entity.base_entity_type == "轮回者" and self.on_enemy_side(entity):
            return self.opponent_relics
        return entity.relics

    # 2026-12-10 裁定：删除 set_active_relics/toggle_relic 免费配装。
    # 遗物启用/停用状态由明灭负责（本人自指也走明灭，付生命12X）。

    def huangfu_grants(self) -> set:
        """【黄符】授予登记：{(ally_runtime_id, spell_name)}。

        2026-10-14 审计F4：朋友/员工经黄符获得的法术，发动时 bypass
        「持有全部所需道纹」门禁、改以法力为能源（每阶1点）。授权只在本场
        战斗有效，战终随 battle 法术一并清除（`clear_battle_scoped_spells`）。
        私有属性而非 dataclass 字段：旧存档反序列化缺啥都不报错。
        """
        grants = getattr(self, "_huangfu_grants", None)
        if grants is None:
            grants = set()
            self._huangfu_grants = grants
        return grants

    def mana_overflow_exempt(self, entity: Entity) -> bool:
        """当前法力是否允许超出[法限]（唯一豁免：道纹【涌潮】的无限法限状态）。

        2026-11-01 重构2：这里成为唯一实现，`CombatEngine.mana_overflow_exempt`
        只是转调；`Entity.__setattr__` 的封顶也读同一条判定。
        2026-12-27：遗物【苍白之花】整件删除，遗物不再豁免；只认【涌潮】状态，
        对任何持有者生效（敌我同规则）。
        """
        if entity is None:
            return False
        return any(status.name == "无限法限" and not status.is_expired
                   for status in getattr(entity, "status_effects", ()) or ())

    def link_entity(self, entity: Entity) -> None:
        """给实体挂上 state 弱引用，使局外（未绑定战斗引擎）也能读到豁免规则。

        `Entity.__setattr__` 的封顶与 `heal` 的封顶都要问"猩红果实/苍白之花"，
        这两者的持有信息都在 GameState 上，所以局外也必须能回到 state。
        """
        import weakref
        if entity is None:
            return
        try:
            entity._hp_state_ref = weakref.ref(self)
        except TypeError:
            pass

    def hp_overflow_exempt(self, entity: Entity) -> bool:
        """当前生命是否允许超出[血限]（唯一豁免：道纹【增殖】的无限血限状态）。

        2026-12-27：遗物【猩红果实】整件删除，遗物不再豁免；只认【增殖】状态，
        对任何持有者生效（敌我同规则），与法力侧【涌潮】豁免镜像。
        """
        return entity is not None and math.isinf(entity.effective_blood_limit())

    def side_has(self, entity: Entity, name: str) -> bool:
        """该实体所属轮回者是否持有该终音/初拥/龙族项目。朋友/员工不继承。"""
        if entity is None:
            return False
        if entity is self.player:
            return (name in self.dragon_traits
                    or name in self.first_embrace_traits
                    or name in self.artifacts_owned
                    or any(r.name == name for r in self.relics))
        if entity.base_entity_type == "轮回者" and self.on_enemy_side(entity):
            return (name in self.opponent_dragon_traits
                    or name in self.opponent_first_embrace_traits
                    or name in self.opponent_artifacts_owned
                    or any(r.name == name for r in self.opponent_relics))
        # 怪物也能持有随机遗物——队友与怪物按各自 relics 判定。
        # （此前这里对所有非「玩家／敌方轮回者」直接返回 False，怪物抽到的遗物一律读不到。）
        return any(r.name == name for r in getattr(entity, "relics", []))

    def side_tail_declared(self, entity: Entity) -> str:
        if entity is self.player:
            return self.dragon_tail_sacrifice_declared
        if entity is not None and entity.base_entity_type == "轮回者" and self.on_enemy_side(entity):
            return self.opponent_dragon_tail_sacrifice_declared
        return ""

    def clear_side_tail_declared(self, entity: Entity) -> None:
        if entity is self.player:
            self.dragon_tail_sacrifice_declared = ""
        elif entity is not None and entity.base_entity_type == "轮回者" and self.on_enemy_side(entity):
            self.opponent_dragon_tail_sacrifice_declared = ""

    def remove_side_relic(self, entity: Entity, name: str) -> bool:
        if entity is self.player:
            return self.remove_relic(name)
        if entity is not None and entity.base_entity_type == "轮回者" and self.on_enemy_side(entity):
            for i, r in enumerate(self.opponent_relics):
                if r.name == name:
                    del self.opponent_relics[i]
                    return True
        return False

    def entity_ref(self, entity: Entity) -> str:
        if entity is self.player:
            return "player:0"
        for prefix, entities in (
            ("friend", self.friends), ("employee", self.employees),
            ("temp_friend", self.temp_friends), ("enemy", self.enemies),
        ):
            for index, candidate in enumerate(entities):
                if candidate is entity:
                    return f"{prefix}:{index}"
        raise ValueError(f"实体{entity.name}不在当前GameState中")
    def entity_by_runtime_id(self, runtime_id: str) -> Optional[Entity]:
        entities = (([self.player] if self.player else []) + self.friends + self.employees
                    + self.temp_friends + self.enemies)
        return next((entity for entity in entities if entity.runtime_id == runtime_id), None)

    def grant_relic(self, name: str, effect: str, tag: str = "",
                    initial: bool = False) -> Relic:
        """授予一件遗物；tag 用于标记 血族/龙族 等来源。

        initial=True（开局/血统自带）保持性格为 ""；其余非初始授予默认获得「猜疑」
        （血族/龙族 trait 视为血统自带，保持 ""）。
        """
        r = Relic(name=name, effect=effect, tags=[tag] if tag else [])
        self.relics.append(r)
        self.note_relic_gained(r, initial=(initial or tag in ("血族", "龙族")), holder=self.player)
        return r

    def remove_relic(self, name: str) -> bool:
        """销毁/移除一件遗物（断尾求生、熔掉遗物等）。"""
        for i, r in enumerate(self.relics):
            if r.name == name:
                del self.relics[i]
                return True
        return False

    def to_dict(self) -> dict:
        return {
            "game_id": self.game_id,
            "phase": self.phase,
            "combat_subphase": self.combat_subphase,
            "current_round": self.current_round,
            "zero_mana_rounds": dict(getattr(self, "zero_mana_rounds", {})),
            "current_battle": self.current_battle,
            "current_region": self.current_region,
            "open_spells": [dict(spell) for spell in getattr(self, "open_spells", [])],
            "merchant": self.merchant.to_dict() if getattr(self, "merchant", None) else None,
            "world_state": getattr(self, "world_state", {}),
            "world_enemy_reserve": [e.to_dict() for e in getattr(self, "world_enemy_reserve", [])],
            "world_encounter_entities": [e.to_dict() for e in getattr(self, "world_encounter_entities", [])],
            "world_encounter_id": getattr(self, "world_encounter_id", ""),
            "attribute_points": self.attribute_points,
            "attribute_points_peak": self.attribute_points_peak,
            "fake_attribute_points": self.fake_attribute_points,
            "blacklist_level": self.blacklist_level,
            "is_blacklisted": self.is_blacklisted,
            "pending_wage_decisions": self.pending_wage_decisions,
            "pending_daowen_choices": self.pending_daowen_choices,
            "pending_relic_choices": list(self.pending_relic_choices),
            "pending_relic_source": self.pending_relic_source,
            "pending_relic_discovery_rounds": int(
                getattr(self, "pending_relic_discovery_rounds", 0) or 0),
            "pending_initial_daowen_choices": list(self.pending_initial_daowen_choices),
            "pending_initial_daowen_source": self.pending_initial_daowen_source,
            "pending_diandang_discoveries": [list(g) for g in self.pending_diandang_discoveries],
            "pending_derivative_choices": list(getattr(self, "pending_derivative_choices", [])),
            "pending_derivative_parent": getattr(self, "pending_derivative_parent", ""),
            "pending_derivative_recipient": getattr(self, "pending_derivative_recipient", ""),
            "pending_redemption": dict(self.pending_redemption),
            "pending_redemption_candidates": [dict(candidate) for candidate in self.pending_redemption_candidates],
            "pending_item_choices": list(self.pending_item_choices),
            "pending_item_source": self.pending_item_source,
            "pending_monster_phase": self.pending_monster_phase,
            "pending_attack": self.pending_attack,
            "pending_event_queue": list(self.pending_event_queue),
            "event_modifiers": self.event_modifiers,
            "forced_monsters_next_battle": self.forced_monsters_next_battle,
            "region_monster_snapshot": dict(getattr(self, "region_monster_snapshot", {}) or {}),
            "evacuated_regions_this_cycle": list(getattr(self, "evacuated_regions_this_cycle", []) or []),
            "last_evacuated_region": str(getattr(self, "last_evacuated_region", "") or ""),

            "delayed_monster_reentries": [
                {"name": entry["monster"].name, "return_round": entry["return_round"],
                 "home": entry.get("home") or "enemies"}
                for entry in getattr(self, "delayed_monster_reentries", [])
            ],
            "turn_side": self.turn_side,
            "turn_tie_alternating": self.turn_tie_alternating,
            "turn_round_first": self.turn_round_first,
            "sealed_candidates": self.sealed_candidates,
            "first_embrace_history": list(getattr(self, "first_embrace_history", []) or []),
            # 阶级推进 / 无尽模式
            "unlocked_tier": self.unlocked_tier,
            "endless_mode": self.endless_mode,
            "endless_cycle": self.endless_cycle,
            "attribute_points": self.attribute_points,
            "player": self.player.to_dict() if self.player else None,
            "friends": [f.to_dict() for f in self.friends],
            "employees": [e.to_dict() for e in self.employees],
            "temp_friends": [t.to_dict() for t in self.temp_friends],
            "enemies": [e.to_dict() for e in self.enemies],
            # E3：新存档不暴露独立 consumables/artifacts 类别；耐久遗物与法器并入 relics。
            "relics": (
                [r.to_dict() for r in self.relics]
                + [c.to_dict() for c in (getattr(self, "consumables", []) or [])]
                + [{"name": n, "effect": "", "kind": "artifact", "tags": ["法器遗物"], "enabled": True}
                   for n in (getattr(self, "artifacts_owned", []) or [])
                   if not any(getattr(r, "name", "") == n and getattr(r, "kind", "") == "artifact"
                              for r in self.relics)]
            ),
            "resonance_core": self.resonance_core,
            "dragon_hearts": [d.to_dict() for d in self.dragon_hearts],
            "death_book_wisdom": self.death_book_wisdom,
            "death_book_legacies": self.death_book_legacies,
            "pending_death_pages": [dict(item) for item in self.pending_death_pages],
            "page_records": [dict(item) for item in self.page_records],
            "soul": dict(self.soul),
            "sealed_candidate": self.sealed_candidate,
            # 角色性格特征（只导出仍被追踪的存活角色，见 engine/personality.py）
            "personality_traits": personality_export_for_ai(self),
        }
    
    # ==================== 【封印】暂离：脱场与回场 ====================
    # 【封印】可作用于任意目标（含自己）。引擎侧唯一的语义是
    # "从场上摘走、X 回合后原样放回"，因此脱场/回场必须是**成对**的，且要记住
    # 原址——不能像旧实现那样一律塞回 enemies（否则封印自己的[朋友]会把它变成敌人）。

    SEAL_HOMES = ("enemies", "friends", "employees", "temp_friends")

    @staticmethod
    def is_sealed_away(entity: Optional[Entity]) -> bool:
        """该实体是否正处于【封印】暂离（不在场上、不可被选、不可行动）。"""
        return entity is not None and bool(getattr(entity, "_delayed_by_seal", False))

    def seal_home_of(self, entity: Entity) -> tuple[str, Optional[int]]:
        """该实体当前属于场上哪个容器（含下标）。玩家返回 ("player", None)。"""
        if self.player is not None and entity is self.player:
            return ("player", None)
        for key in self.SEAL_HOMES:
            container = getattr(self, key)
            for index, candidate in enumerate(container):
                if candidate is entity:
                    return (key, index)
        raise ValueError(f"实体{entity.name}不在当前场上，无法【封印】")

    def detach_from_field(self, entity: Entity) -> tuple[str, Optional[int]]:
        """把实体摘离战场，返回原址 (home, index) 供回场使用。"""
        home, index = self.seal_home_of(entity)
        if home != "player":
            getattr(self, home).pop(index)
        # 玩家是单字段摘不走，用标记表达"不在场上"；所有枚举场上单位的入口
        # （_combat_entity_refs / get_all_player_side）都必须尊重这个标记。
        entity._delayed_by_seal = True
        return (home, index)

    def reattach_to_field(self, home: str, index: Optional[int], entity: Entity) -> None:
        """把实体放回它脱场前所在的容器与下标（下标已被占满则追加到末尾）。"""
        if home != "player":
            container = getattr(self, home)
            container.insert(min(index or 0, len(container)), entity)
        entity._delayed_by_seal = False

    def merge_duplicate_items(self) -> None:
        """把每名持有者身上的同名遗物合并为一件（取得同名遗物即合并）。"""
        holders = [((self.relics, self.consumables), self.stolen_relics)]
        for entity in (self.friends + self.employees + self.temp_friends + self.enemies):
            holders.append(((getattr(entity, "relics", None), getattr(entity, "consumables", None)),
                            getattr(entity, "stolen_relics", None)))
        for pools, stolen in holders:
            seen: dict[str, list] = {}
            done: set[int] = set()
            for pool in pools:
                if pool is None or id(pool) in done:
                    continue
                done.add(id(pool))
                kept = []
                for item in pool:
                    if item.name in (stolen or {}):
                        kept.append(item)   # 豪夺在手：到期要原样归还，不并账
                        continue
                    same = seen.setdefault(item.name, [])
                    if any(first is not item and first.merge(item) for first in same):
                        continue
                    same.append(item)
                    kept.append(item)
                if len(kept) != len(pool):
                    pool[:] = kept

    def get_all_player_side(self) -> list[Entity]:
        """获取己方所有实体（[员工]需 is_deployed=True 才计入战场；已死亡者不再计入本场战斗）

        被【封印】暂离者不计入——它不在场上，也就吃不到[回始]/[回终]的持续结算。
        """
        entities = []
        if self.player and self.player.is_alive and not self.is_sealed_away(self.player):
            entities.append(self.player)
        entities.extend(f for f in self.friends if f.is_alive
                        and not self.is_sealed_away(f)
                        and (not getattr(f, "is_created_being", False)
                             or getattr(f, "is_summoned", False)))
        entities.extend(e for e in self.employees if e.is_alive and e.is_deployed
                        and not self.is_sealed_away(e))
        entities.extend(t for t in self.temp_friends if t.is_alive
                        and not self.is_sealed_away(t))
        return entities
    
    def get_all_enemy_side(self) -> list[Entity]:
        """获取敌方所有存活实体（被【封印】暂离者已被摘出 enemies，不在此列）"""
        return [e for e in self.enemies if e.is_alive]

    # ==================== 战斗结束与胜利·统一判定 ====================
    # 引擎内一切"战斗是否结束/能否战终"的判断必须走以下四个方法，禁止再散落写 is_alive 组合。

    def enemy_combat_active(self, enemy: Entity) -> bool:
        """该敌人是否仍构成战斗障碍（阻塞战终）。

        DM裁定：战斗胜利＝敌方全部角色【命零】或【永久离场】。
        永久离场事件（雕塑/癌变/还债/救赎/逃跑及未来新增）经
        Entity.depart_battle() 记为离场；【封印】暂离队列单独阻塞战终。
        永久离场不视为击杀、不产属性点（分类见 battle_end 读取 departure_reason）。
        """
        return enemy.is_alive and not enemy.is_departed

    def active_enemies(self) -> list[Entity]:
        """仍构成战斗障碍的敌人列表。"""
        return [e for e in self.enemies if self.enemy_combat_active(e)]

    def reset_sculpture_checks(self) -> None:
        self.sculpture_check_round = -1
        self.zero_mana_rounds = {}

    def battle_won(self) -> bool:
        """战斗胜利＝敌方全部角色均已命零/永久离场，且没有待进场增援或封印暂离的单位。

        2026-10-08 起 delayed_monster_reentries 可能装着己方单位（封印自己/队友），
        队列非空一律阻塞战终——否则会出现"把队友封印后直接结算战终"的漏洞。
        任务单一（2026-12-29）后已无增援队列：进地区时怪物一次性投放。
        """
        if getattr(self, "delayed_monster_reentries", None):
            return False
        return not self.active_enemies()

    def battle_lost(self) -> bool:
        """战斗失败＝轮回者非存活（无论死因：伤害/凡庸/癌变/迷失/代价）。"""
        return self.player is None or not self.player.is_alive

    def battle_over(self) -> bool:
        """战斗胜负已定（胜或负任一成立）。"""
        return self.battle_lost() or self.battle_won()

    # ==================== 特殊事件抑制（烬翼·熄事，2026-10-23） ====================
    SPECIAL_EVENT_SUPPRESSION_STATUS = "熄事"

    def suppresses_special_events(self, entity) -> bool:
        """该角色本回合是否免疫特殊事件的**触发**结算。

        【烬翼】「熄事」模式：状态 remaining_rounds=1，回终自然到期。
        覆盖会落到该角色身上的触发：致死类（凡庸／癌变／迷失）与永久离场类
        （雕塑／还债）。只拦"触发"，不拦玩家主动选择的行动（例如主动逃跑），
        也不拦别人身上触发的事件。
        """
        if entity is None:
            return False
        return bool(entity.has_status(self.SPECIAL_EVENT_SUPPRESSION_STATUS))
