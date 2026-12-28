"""枚举定义"""
from enum import Enum, auto


class GamePhase(Enum):
    """游戏阶段"""
    SETUP = "setup"                    # 开局分配
    PRE_BATTLE = "pre_battle"          # 局外阶段
    BATTLE_START = "battle_start"      # 战始
    IN_COMBAT = "in_combat"            # 战斗回合中
    BATTLE_END = "battle_end"          # 战终
    DEAD_DUEL = "dead_duel"            # 最终死斗
    GAME_OVER = "game_over"


class CombatSubphase(Enum):
    """一场战斗内的强制结算顺序。"""
    AWAIT_ROUND_START = "await_round_start"
    PLAYER_ACTIONS = "player_actions"
    MONSTER_ACTIONS = "monster_actions"
    AWAIT_ROUND_END = "await_round_end"


class ActionPhase(Enum):
    """回合内结算阶段"""
    BEFORE_DAMAGE_TAKEN = "受到伤害前"
    DAMAGE_MITIGATION = "抵消伤害时"
    AFTER_DAMAGE_TAKEN = "受到伤害后"
    BEFORE_LIFE_LOST = "失去生命前"
    AFTER_LIFE_LOST = "失去生命后"


class TriggerTiming(Enum):
    """触发时点"""
    BATTLE_START = "战始"
    BATTLE_END = "战终"
    ROUND_START = "回始"
    ROUND_END = "回终"
    SELF_TURN_END = "自身回合结束"
    ENEMY_ROUND_START = "敌回始"
    ENEMY_ROUND_END = "敌回终"
    ON_TARGET = "目标选定"
    BEFORE_DAMAGE = "受到伤害前"
    AFTER_DAMAGE = "受到伤害后"
    AFTER_LIFE_LOST = "失去生命后"
    BEFORE_LIFE_LOST = "失去生命前"
    ALWAYS = "常驻"


class EffectPolarity(Enum):
    """效果极性仅供规则/界面识别，不决定何时清除。"""
    BUFF = "buff"
    DEBUFF = "debuff"
    NEUTRAL = "neutral"


class CostType(Enum):
    """支付类型。资源直接写资源名；只有特殊机制保留独立代价名。"""
    MANA = "消耗"           # 法力资源支付（兼容既有 calc 标记）
    BLEED = "生命"          # 当前生命-X（旧名：流血）
    AGING = "血限"          # 血限-X（旧名：衰老）
    EXHAUST = "枯竭"        # 下一次[战始]当前法力-X
    SHRINK = "法限"         # 法限-X
    AMNESIA = "失忆"        # 永久失去X种道纹
    MUTATION = "异变"       # 获得X层异变(怪物)
    COOLDOWN = "冷却"       # 冷却X场


RESOURCE_TYPES = frozenset({"生命", "血限", "法力", "法限", "属性点", "假属性点"})
OUT_OF_COMBAT_RESOURCE_TYPES = frozenset({"耐久", "残韵", "属性点"})
SPECIAL_COST_TYPES = frozenset({"枯竭", "失忆", "异变", "冷却"})
LEGACY_COST_ALIASES = {
    "流血": "生命", "衰老": "血限",
}


def normalize_payment_type(name: str) -> str:
    """读取旧存档/旧调用时迁移支付类型，不让旧别名重新进入现行规则。"""
    return LEGACY_COST_ALIASES.get(name, name)


class InterruptType(Enum):
    """中断类型 - 需要DM裁定"""
    ESCAPE_AND_PURSUIT = "逃跑与追击"  # 2026-10-13 逃跑改制后不再产生新中断；保留枚举值以兼容旧存档
    DEATH_INHERITANCE = "死者之页"
    UNSEEN_SCENE = "未见场景"
    CUSTOM = "自定义"


class DamageType(Enum):
    """伤害类型"""
    NORMAL = "普通"
    IGNORE_SHIELD = "无视格挡"
    MUST_HIT = "必中"  # 非攻击直接伤害分类；不是攻击接口的命中标志
    REFLECT = "反射"
    COST = "代价"  # 代价绝对无法被格挡吸收


# ============================================================================
# 种族：唯一枚举（2026-12-28 定版）
#
# 一张卡只有一栏「种族」，取值只有这 6 个。朋友／员工／轮回者／造物／妖怪／赤族
# 都是**亚种或身份**：它们一定属于某个种族（微光者{朋友·员工·轮回者}、
# 怪物{妖怪}、血族{赤族}、NPC{造物}），由名单／持书／雇佣等事实判定，不占种族栏。
#
# 这 6 个种族也是【变形】的唯一候选：亚种不是变形目标。
# 与先天遗物的绑定见 `engine/models.py::RACE_INNATE_RELICS`。
# ============================================================================
RACE_IDENTITIES: tuple[str, ...] = (
    "微光者",
    "怪物",
    "鲛族",
    "血族",
    "龙族",
    "NPC",
)

# 亚种/身份 → 所属种族。旧名「临时朋友」统一归一为「造物」。
SUB_RACE_ALIASES = {"临时朋友": "造物"}
SUB_RACES: dict[str, str] = {
    "轮回者": "微光者",   # 持有《死者之书》的微光者
    "朋友": "微光者",
    "员工": "微光者",
    "妖怪": "怪物",       # 由【造生】创造、归宿在《煌妖幡》的怪物
    "赤族": "血族",       # 自带【血之诅咒】的血族
    "造物": "NPC",        # 战斗中临时创造的 NPC
    "临时朋友": "NPC",
    "特殊角色": "NPC",    # 商人等由事件/世界生成的固定角色
    "商人": "NPC",
}

# 兼容旧引用：本表不再做合法性校验，只把旧名转成现行亚种名。
RACE_ALIASES = SUB_RACE_ALIASES


def normalize_sub_race(value: str) -> str:
    """旧亚种名 → 现行亚种名（只做术语迁移，不判合法性）。"""
    return SUB_RACE_ALIASES.get(value, value)


def race_of(value: str) -> str:
    """身份/亚种名 → 6 种族之一。

    不认识的值原样返回（例如旧档里已废弃的字），由调用方决定怎么处理；
    需要校验的地方用 `resolve_race`。
    """
    name = value or ""
    if name in RACE_IDENTITIES:
        return name
    return SUB_RACES.get(name, name)


def is_sub_race(value: str) -> bool:
    """是否是亚种/身份标签（不是种族值本身）。"""
    return normalize_sub_race(value or "") in SUB_RACES and value not in RACE_IDENTITIES


def resolve_race(value: str) -> str:
    """校验并返回一个**种族**；亚种名一律拒绝（变形只认 6 种族）。"""
    name = value or ""
    if name not in RACE_IDENTITIES:
        raise ValueError("种族必须是以下之一：" + "、".join(RACE_IDENTITIES))
    return name


# 兼容旧名：`normalize_race` 现在等价于 `race_of`（旧调用只做术语迁移）。
normalize_race = race_of


class EntityType(Enum):
    """种族枚举（唯一事实源，与 `RACE_IDENTITIES` 一一对应）。

    亚种/身份（朋友、员工、轮回者、造物、妖怪、赤族、特殊角色）通过
    `EntityType("朋友")` 仍可取到所属种族（微光者），但枚举值本身只有 6 个。
    """

    GLIMMER = "微光者"
    MONSTER = "怪物"
    MERFOLK = "鲛族"
    BLOOD_CLAN = "血族"
    DRAGON_CLAN = "龙族"
    NPC = "NPC"

    @classmethod
    def _missing_(cls, value):
        # 旧存档/旧文案：亚种名与已废名一律归到所属种族。
        mapped = race_of(value if isinstance(value, str) else "")
        if mapped in RACE_IDENTITIES:
            return cls(mapped)
        return None
