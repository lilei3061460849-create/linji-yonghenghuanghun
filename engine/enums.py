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


class EntityType(Enum):
    """实体类型"""
    REINCARNATOR = "轮回者"
    GLIMMER = "微光者"
    RED_CLAN = "赤族"
    MERFOLK = "鲛族"
    SPECIAL = "特殊角色"
    YAO = "妖怪"
    MONSTER = "怪物"
    FRIEND = "朋友"
    EMPLOYEE = "员工"
    CREATION = "造物"
    # 兼容旧代码可能引用的枚举成员名；新实体与新文案统一使用 CREATION。
    TEMP_FRIEND = "造物"

    @classmethod
    def _missing_(cls, value):
        # 旧存档若以枚举值保存“临时朋友”，读入时归一为“造物”。
        if value == "临时朋友":
            return cls.CREATION
        return None


# 「种族（即身份）」的唯一清单（2026-12-27 定稿），也是【变形】的可选身份。
#
# 判定原则：只收引擎里真实作为 entity_type 出现过、且确实属于「种族/身份」的值。
# 血族／赤族／龙族／鲛族不在此列——它们是一组遗物／道纹的统称（见《规则正文·
# 种族（即身份）》），不是种族栏里的字，因此也不是变形的可选身份。
# 与 EntityType 的关系：EntityType 是历史枚举（含已遗物化的 RED_CLAN／MERFOLK），
# 本清单才是规则口径；新增种族时两处要一起改。
RACE_IDENTITIES: tuple[str, ...] = (
    "微光者",   # 基础种族
    "轮回者",   # 持有《死者之书》的微光者
    "朋友",     # 同行的微光者
    "员工",     # 为你工作的微光者
    "怪物",     # 异变到失去自我的微光者
    "造物",     # 战斗中临时创造的角色
    "妖怪",     # 由【造生】创造、归宿在《煌妖幡》的造物
    "特殊角色", # 商人等由事件/世界生成的固定角色
)

# 旧档/旧文案别名 → 现行种族名（与 models.LEGACY_ENTITY_TYPE_ALIASES 同口径）。
RACE_ALIASES = {"临时朋友": "造物"}


def normalize_race(value: str) -> str:
    """把旧名归一为现行种族名；不做合法性校验（校验见 resolve_race）。"""
    return RACE_ALIASES.get(value, value)


def resolve_race(value: str) -> str:
    """校验并归一一个种族名；非法值抛 ValueError（错误文案直接列出全部可选）。"""
    name = normalize_race(value or "")
    if name not in RACE_IDENTITIES:
        raise ValueError("种族必须是以下之一：" + "、".join(RACE_IDENTITIES))
    return name
