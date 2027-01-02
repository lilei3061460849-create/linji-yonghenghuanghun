"""
道纹系统 - 所有道纹效果的数学计算
规则：道纹是概念，不是技能。两字词，世界最小规则单元。
"""
from __future__ import annotations
from typing import Optional, Any
from .models import Entity, StatusEffect, DaoWen, DaoWenInstance
from .enums import (EntityType, CostType, RACE_IDENTITIES, RESOURCE_TYPES,
                    normalize_payment_type, resolve_race)
from .rule_engine import daowen_migration_status, get_daowen_rule
from .gamedata import UNIMPLEMENTED_DAOWEN, RACE_EXCLUSIVE_DAOWEN, BLOODLINE_EXCLUSIVE_DAOWEN
from . import derivatives as derivative_rules
from .daowen_contracts import (
    CONTRACTS, DaoWenContract, PER_CAST, contract_for as contract_for_calculator,
)
import math


# 残韵闭环上的非道纹占位节点：
#   RESERVED_SLOT（2026-10-08）：一般删纹后尚待补设计的空位，如乱葬岗旧【镇尸】节点；
#   RELICIZED_SLOT：道纹遗物化后统一用「？？」替代原闭环节点。
# 两者都保留环的边数与入度/出度；查得到，但绝不能作为残韵结果获得（不耗残韵、不改牌面、不授予）。
# 名字避开真实道纹词汇，闭环结构仍可完整验证。
RESERVED_SLOT = "（待补）"
RELICIZED_SLOT = "？？"
PLACEHOLDER_SLOTS = frozenset({RESERVED_SLOT, RELICIZED_SLOT})
RELICIZED_DAOWEN_SLOTS = {name: f"？？〔{name}〕" for name in (
    "逆鳞", "伤痕", "寄生", "加速", "急速", "洞察", "无力",
    "冥气", "退化", "畸变", "缄默", "加害", "龙鳞", "固执", "贯穿", "裂变", "背负", "蒙蔽", "瓦解",
)}
# 迁入其它闭环的原位也要独立命名，避免不同闭环的待补节点在残韵查询中互相碰撞。
RELOCATED_DAOWEN_SLOTS = {name: f"（待补）〔{name}〕" for name in ("增殖",)}
# 2026-12-10 裁定删除后留下的空位（不得自行补位/重排）。
DELETED_DAOWEN_SLOTS = {name: f"（待补）〔{name}〕" for name in ("赦免", "贿赂", "分裂")}
TWISTED_CITY_EMPTY_SLOTS = tuple(f"（待补）〔扭曲都市-空位{i}〕" for i in range(1, 4))



def is_reserved_slot(name) -> bool:
    """该名字是否为闭环上的非道纹占位节点；带内部标识的空位也算占位。"""
    return name in PLACEHOLDER_SLOTS or (
        isinstance(name, str)
        and (name.startswith("？？〔") or name.startswith("（待补）〔"))
        and name.endswith("〕"))


# 道纹改名别名（旧档/旧面板读入时映射；引擎注册表只收新名，旧名提交照常报未知道纹）。
# 【血债】改名【连击】并扩为多支付道纹，旧名只许在读入边界被映射。
# 【血债】→【连击】是 2026-10-22 的改名；2026-11-09 第二轮的衍生道纹改名
# （连珠→连击等）同样只在读入边界生效，别名表以 engine/derivatives.py 为唯一事实源。
# 日灼／月蚀：2026-12-06 用户裁定由【阴阳】取代，旧档面板与旧存档在读入边界落到【阴阳】。
LEGACY_DAOWEN_ALIASES = {"血债": "连击", "操作": "操纵", "透支": "聚能", "格挡": "铸盾",
                         "日灼": "阴阳", "月蚀": "阴阳",
                         **derivative_rules.DERIVATIVE_ALIASES}


def normalize_daowen_name(name):
    """旧道纹名 → 现名；非旧名原样返回。只用于读入/授予边界，不用于发动提交。"""
    return LEGACY_DAOWEN_ALIASES.get(name, name)


# 【净化】可逆的数值类代价：只包含可以按层数回退的当前状态。
# 失忆（已失去的道纹）、冷却、唯一、生命／流血、法力、属性点等属于已经发生的历史结果，
# 不在净化范围内——它们没有可逆层数账本，也不允许凭空退回。
PURIFIABLE_COST_KINDS = ("血限", "枯竭", "法限", "异变")


def purifiable_cost_layers(entity: Entity, kind: str) -> int:
    """目标当前持有、可被【净化】逆转的某种数值类代价层数。"""
    if entity is None:
        return 0
    kind = normalize_payment_type(kind)
    if kind == "异变":
        return max(0, int(getattr(entity, "mutation_count", 0) or 0))
    if kind == "枯竭":
        return max(0, int(getattr(entity, "pending_exhaust_mana", 0) or 0))
    ledger = getattr(entity, "reversible_cost_layers", None) or {}
    return max(0, int(ledger.get(kind, 0) or 0))


def display_resonance_node(name):
    """内部空位独立编号；玩家/索引统一显示为「？？」或「（待补）」。"""
    if isinstance(name, str) and name.startswith("？？〔"):
        return RELICIZED_SLOT
    if isinstance(name, str) and name.startswith("（待补）〔"):
        return RESERVED_SLOT
    return name


class DaoWenEngine:
    """道纹计算引擎"""

    # 雇佣发现池：七种原怪物道纹已统一归入通用道纹；雇佣仍从这七种中发现候选。
    HIRE_COMMON_DAOWEN = [
        "全力", "必中", "飞行", "破碎", "强化", "弱化", "压迫",
    ]

    # 波及X：选择X个目标建立/解除无限期效果分摊关系；X决定目标数与法力消耗。

    # X上限规则（代价类型 → 最大值函数）
    X_LIMITS = {
        "消耗": lambda state: float('inf'),     # 无上限，受法力限制
        "冷却": lambda state: 7,                 # 0≤X≤7
        "生命": lambda state: state.get("current_hp", math.inf),    # 0≤X≤当前生命
        "血限": lambda state: state.get("blood_limit", math.inf),   # 0≤X≤当前血限
        "枯竭": lambda state: state.get("mana_limit", math.inf),    # 0≤X≤当前法限
        "法限": lambda state: state.get("mana_limit", math.inf),     # 0≤X≤当前法限
        "失忆": lambda state: state.get("daowen_count", math.inf),  # 0≤X≤当前道纹数量
    }
    
    # ========== 核心道纹效果表 ==========
    # 每个道纹返回标准化的计算结果字典
    
    @staticmethod
    def ceil(value: float) -> int:
        """整数规则：所有计算都向上取整"""
        return math.ceil(value)
    
    # ---- 杀伐闭环 ----
    
    @staticmethod
    def calculate_shaifa(x: int, target: Entity = None) -> dict:
        """杀伐X：支付X法力，目标失去生命X²。

        DM裁定 2026-09-10：法力改一池制后（战终才复原，不再每回合回填），道纹数值
        的约束从「速率」变成「预算」，可以放开。
        由线性 5X 改为平方 X²——小X时弱于旧值（X≤4），
        大X时远强（X=10 打 100），把「攒法力一次性爆发」从习惯变成硬性最优解，
        与一池制预算的设计意图一致。
        """
        target_name = target.name if target is not None else "未选定目标"
        life_loss = x * x
        return {
            "dao_wen": "杀伐",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": x,
            "target_life_loss": life_loss,
            "summary": f"支付{x}法力，{target_name}失去生命{life_loss}"
        }
    
    @staticmethod
    def calculate_zaisheng(x: int, target: Entity = None) -> dict:
        """再生X：支付X法力，目标生命+X²，持续∞。临时生命最先被消耗，到期只清还剩下的。

        2026-12-27 裁定：再生由“一次性回复 X²”改为**持续∞的临时回复**——
        立即回复 X²，同时挂上持续∞的【再生】状态记录“实际加上的量”，
        战终（持续∞的唯一到期点）扣回该量，当前生命可扣到0。
        与【慈悲】（X 点永久回复）为转换边。
        """
        target_name = target.name if target is not None else "未选定目标"
        heal = x * x
        return {
            "dao_wen": "再生", "x": x,
            "cost_type": CostType.MANA.value, "cost": x,
            "target_heal": heal,
            "regen_borrowed": heal,
            "duration": -1,
            "summary": f"支付：法力{x}，{target_name}生命+{heal}，持续∞（到期只清剩余临时生命）",
        }
    
    @staticmethod
    def calculate_cibei(x: int, target: Entity = None) -> dict:
        """慈悲X：支付X法力，目标生命+X，永久。

        2026-12-27 新增（后天道纹）：与【再生】为转换边（再生⇄慈悲）。
        再生是 X² 的临时回复（持续∞，到期只清剩余临时生命）；慈悲是 X 的永久回复，
        不带持续轴、战终不清除，也不建立任何状态。
        """
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            raise ValueError("慈悲X必须≥1且为整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "慈悲", "x": x,
            "cost_type": CostType.MANA.value, "cost": x,
            "target_heal": x,
            "cibei_permanent": x,
            "summary": f"支付{x}法力，{target_name}生命+{x}，永久",
        }

    @staticmethod
    def calculate_bihu(x: int, target: Entity = None) -> dict:
        """庇护X：支付法力X。使[目标]免疫敌方将其选为目标的下X次效果，持续∞，次数用尽即消散。

        2026-12-02/12-10 裁定：免疫的对象是"被选中"——敌方选取受庇护者作为[目标]
        的效果失效，按选中逐次消耗 1 次。攻击按击计（每一击是一次选中）；道纹/法术
        若一次结算产生多次选中（如阴阳X 的 X 次逐击），按逐次选中各消耗 1 次。
        0 伤击仍是一次选中/一次伤害实例，照样耗庇护次数。
        不再在生命写入钩子上拦截失血：不选中的失血与代价不受庇护约束；
        友方/自身发动的效果也不消耗次数。庇护仍是纯次数型（remaining_rounds=-1），
        也不可被【回响】选中。消耗点见 CombatEngine.consume_shelter_on_selection。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "庇护",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": x,
            "shelter_charges": x,
            "summary": f"支付：法力{x}，使{target_name}免疫敌方将其选为目标的下{x}次效果"
        }

    # 【招架】已于 2026-12-10 用户裁定删除（原为【庇护】衍生道纹）。

    # 【脆弱】原【连击】的通用一组格改由【脆弱】承接。
    # 纯次数型：状态 value=X、remaining_rounds=-1（不按回合递减），下一次实际
    # 失去生命时由 CombatEngine._fragile_hp_loss 一次性消费。
    @staticmethod
    def calculate_cuiruo(x: int, target: Entity = None) -> dict:
        """脆弱X：支付：法力2X。使[目标]下次失去生命重复X次。"""
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "脆弱", "x": x,
            "cost_type": CostType.MANA.value, "cost": 2 * x,
            "fragile_repeats": x,
            "duration": -1,
            "summary": f"支付：法力{2 * x}，使{target_name}下次失去生命重复{x}次",
        }

    @staticmethod
    def calculate_boba(x: int) -> dict:
        """波及X：支付：法力2X。选择X个目标，目标组彼此平分道纹效果，持续∞。"""
        return {
            "dao_wen": "波及",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": 2 * x,
            "mark_targets": x,
            "duration": -1,
            "summary": f"支付：{2 * x}法力。选择{x}个目标，目标组彼此平分道纹效果，持续∞。"
        }
    
    # ---- 杀伐闭环后半（连击至封印）----
    
    @staticmethod
    def calculate_gongzui(x: int, targets: Optional[list] = None) -> dict:
        """共罪X：支付：生命5X。选择X个非自身目标，与发动者共同组成共罪组，持续∞；共罪组内每个角色（含发动者）严格各占 1 份名额，去重后按人数均摊。

        分摊口径、余数分配、特殊机制代价不分摊见《规则正文》通用条文，此处不复述。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        picked = list(targets or [])
        if picked:
            if len(picked) != x:
                raise ValueError("共罪需要恰好X个非自身目标")
            if len({id(entity) for entity in picked}) != len(picked):
                raise ValueError("共罪目标不得重复")
            if any(not entity.is_alive for entity in picked):
                raise ValueError("共罪的目标都必须存活")
        names = "、".join(entity.name for entity in picked) or "目标"
        return {
            "dao_wen": "共罪", "x": x, "targets": picked,
            # 流血（生命）5X：统一代价总线按 cost_hp 结算（与聚能衍生/连击的生命支付通道同口径）。
            "cost_type": CostType.BLEED.value, "cost": 5 * x, "cost_hp": 5 * x,
            "duration": -1,
            # 支付名额 = X 个非自身目标 + 发动者本人，每人严格 1 份、去重后共 X+1 人；
            # 均摊一律 ceil，不给发动者额外名额。
            "share_slots": x + 1,
            "summary": (f"支付：生命{5 * x}，{names}与发动者组成共罪组（每人 1 份），"
                        f"按人数向上取整均摊资源支付，持续∞"),
        }

    @staticmethod
    def calculate_xueqi(x: int, target: Entity = None) -> dict:
        """血契X：支付：法力X。你支付资源时，[目标]额外支付X倍同种名义资源，持续X。

        按名义支付量计算；目标资源不足时扣至0，生命不足正常命零。血契不是局外道纹。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        if target is not None and not target.is_alive:
            raise ValueError("血契需要一个存活目标")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "血契", "x": x, "cost_type": CostType.MANA.value, "cost": x,
            "blood_pact_multiplier": x, "duration": x,
            "summary": (f"支付：法力{x}，与{target_name}建立血契：你支付资源时，"
                        f"{target_name}额外支付{x}倍相同资源，持续{x}"),
        }

    # 怜悯可封锁的支付途径 = 现行资源 + 特殊机制代价。
    PAYABLE_TYPES = tuple(sorted(set(RESOURCE_TYPES) | {
        CostType.EXHAUST.value, CostType.AMNESIA.value,
        CostType.MUTATION.value, CostType.COOLDOWN.value}))

    @staticmethod
    def calculate_lianmin(x: int, target: Entity = None, blocked_type: str = "法力") -> dict:
        """怜悯X：支付：法力5X。使[目标]无法使用一种支付途径，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        kind = normalize_payment_type(blocked_type)
        if kind not in DaoWenEngine.PAYABLE_TYPES:
            raise ValueError(f"怜悯的支付途径非法：{blocked_type}；可选{'/'.join(DaoWenEngine.PAYABLE_TYPES)}")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "怜悯", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "duration": x, "blocked_payment_type": kind,
            "summary": f"支付：法力{5 * x}，使{target_name}无法使用{kind}支付，持续{x}",
        }

    @staticmethod
    def calculate_zengzhi(x: int, target: Entity = None) -> dict:
        """增殖X：支付冷却X，目标生命可超出血限，持续X。到期丢弃超出部分。"""
        # 代价由血限X 改为冷却X（原 cost_blood_limit 账本撤销，
        # 与【迟滞】【飞行】同走 COOLDOWN 支付通道）；效果（无限血限）不变。
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "增殖",
            "x": x,
            "cost_type": CostType.COOLDOWN.value,
            "cost": x,
            "duration": x,
            "infinite_blood_limit": True,
            "summary": f"支付冷却{x}，{target_name}生命可超出血限，持续{x}（到期丢弃超出部分）"
        }
    
    @staticmethod
    def calculate_shufu(x: int, target: Entity = None) -> dict:
        """束缚X：支付：冷却2X。使[目标]无法发动先天道纹，持续X。

        2026-12-13 用户裁定：束缚只禁止发动先天道纹，不禁止后天道纹。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "束缚",
            "x": x,
            "cost_type": CostType.COOLDOWN.value,
            "cost": 2 * x,
            "duration": x,
            "effect": "无法发动先天道纹",
            "summary": f"冷却{2 * x}场，使{target_name}无法发动先天道纹，持续{x}"
        }
    
    @staticmethod
    def calculate_zhaohuan(x: int, creation_mana_limit: int = 0) -> dict:
        """召唤X：支付法力2X。召唤1只X属性点的[造物]为你而战，持续∞。属性点由施法者自由分配到法限／血限（2点=1法限、1点=6血限）。

        指定法限后，剩余点数全部分配给血限；未指定时全部分配给血限。
        """
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            raise ValueError("召唤X必须为正整数")
        if type(creation_mana_limit) is not int or not 0 <= creation_mana_limit <= x // 2:
            raise ValueError(f"召唤造物法限必须是0至{x // 2}的整数")
        blood = 6 * (x - 2 * creation_mana_limit)
        return {
            "dao_wen": "召唤", "x": x,
            "cost_type": CostType.MANA.value, "cost": 2 * x,
            # 占1次出手：玩家/怪物/友方/法术步骤/AI五路读此键（缺省 1）。
            "action_cost": 1,
            "summon_creations": 1,
            "creation_mana_limit": creation_mana_limit, "creation_blood_limit": blood,
            "summary": f"支付：{2 * x}法力，召唤1只X={x}属性点的胚兽[造物]（法限{creation_mana_limit}／血限{blood}），持续∞",
        }

    @staticmethod
    def calculate_juneng(x: int, caster: Entity = None,
                         attribute_points: int = 0) -> dict:
        """聚能X：支付2X次出手。获得等同你20X%属性点的法力。

        以发动者的属性点总数计算，向上取整，实际到账按法限封顶。
        """
        if not attribute_points and caster is not None:
            attribute_points = getattr(caster, "attribute_points_total", 0)
        try:
            points = max(0, int(attribute_points or 0))
        except (TypeError, ValueError):
            points = 0
        gain = math.ceil(points * x * 20 / 100)
        return {
            "dao_wen": "聚能", "x": x,
            "action_cost": 2 * x,
            "mana_gain": gain,
            "attribute_points": points,
            "summary": f"支付{2 * x}次出手，获得等同20X%属性点的法力（属性点{points}→+{gain}）",
        }

    # ---- 先天道纹：【阴阳】（2026-12-10 用户裁定：原文逐字采用）----
    # 【阴阳 X】：`支付 X 点法力，对目标造成 X 次0～∞伤害，0≤总和≤X²`
    # 2026-12-09 用户裁定补充（与上文原文兼容）：每击伤害由施法者自选（非负整数），
    # 总和 ≤ X²；支付与伤害是同一串行过程：先付 X 法力，再逐击结算；每一击都是独立的
    # 一次伤害（不是直接失去生命），逐击走统一敌对伤害入口；目标中途命零即停。
    # 未指定分配时每击 X 点（总和 X²）。
    @staticmethod
    def yinyang_allocation_error(x: int, hit_damages) -> Optional[str]:
        """阴阳分配校验：返回错误文案，None＝合法。"""
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            return "阴阳X必须≥1且为整数"
        if not isinstance(hit_damages, (list, tuple)) or len(hit_damages) != x:
            return f"阴阳X={x}需要恰好{x}个逐击伤害（hit_damages）"
        for v in hit_damages:
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                return "阴阳每击伤害必须为非负整数"
        if sum(hit_damages) > x * x:
            return f"阴阳逐击伤害总和{sum(hit_damages)}超过上限X²={x * x}"
        return None

    @staticmethod
    def calculate_yinyang(x: int, target: Entity = None, hit_damages=None) -> dict:
        """阴阳X：支付X法力，目标受到X次0～∞伤害，0≤总和≤X²。"""
        target_name = target.name if target is not None else "未选定目标"
        if hit_damages is None:
            hit_damages = [x] * x          # 未指定：每击 X（总和恰为 X²）
        # 先校验再规范化：禁止 int() 截断掩盖非法输入（如 1.5/True）。
        err = DaoWenEngine.yinyang_allocation_error(x, hit_damages)
        if err:
            raise ValueError(err)
        hit_damages = [int(v) for v in hit_damages]
        return {
            "dao_wen": "阴阳", "x": x,
            "cost_type": CostType.MANA.value, "cost": x,
            "hits": x, "hit_damages": hit_damages,
            "summary": (f"支付{x}法力，对{target_name}造成 {x} 次0～∞伤害，0≤总和≤{x * x}；本次逐击{hit_damages}"),
        }

    # ---- 五行（要求 R6）：仅经【阴阳】的转换残韵取得的后天道纹 ----
    @staticmethod
    def _wuxing_base(name: str, x: int, summary: str, **effect) -> dict:
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            raise ValueError(f"{name}X必须≥1且为整数")
        return {"dao_wen": name, "x": x, "cost_type": CostType.MANA.value, "cost": x,
                **effect, "summary": f"支付{x}法力，{summary}"}

    @staticmethod
    def calculate_jinxing(x: int, target: Entity = None) -> dict:
        """金行X：支付X法力，目标受到X²点穿透伤害（只无视格挡）。"""
        who = target.name if target is not None else "未选定目标"
        return DaoWenEngine._wuxing_base(
            "金行", x, f"对{who}造成{x * x}点穿透伤害（无视格挡）",
            target_damage=x * x, ignore_shield=True)

    @staticmethod
    def calculate_muxing(x: int, target: Entity = None) -> dict:
        """木行X：支付X法力，目标受到X²/2点伤害，回复等同实际造成伤害量的生命。"""
        who = target.name if target is not None else "未选定目标"
        amount = (x * x + 1) // 2
        return DaoWenEngine._wuxing_base(
            "木行", x, f"对{who}造成{amount}点伤害，回复等同实际造成伤害量的生命",
            drain_damage=amount)

    @staticmethod
    def calculate_shuixing(x: int, target: Entity = None) -> dict:
        """水行X：支付X法力，目标受到X²次1点伤害。"""
        who = target.name if target is not None else "未选定目标"
        return DaoWenEngine._wuxing_base(
            "水行", x, f"对{who}造成{x * x}次1点伤害",
            hits=x * x, damage_per_hit=1, total_damage=x * x)

    @staticmethod
    def calculate_huoxing(x: int, target: Entity = None) -> dict:
        """火行X：支付X法力，目标受到一次2X²点临时伤害，持续2，到期还回。"""
        who = target.name if target is not None else "未选定目标"
        return DaoWenEngine._wuxing_base(
            "火行", x, f"对{who}造成{2 * x * x}点临时伤害，持续2，到期还回",
            temp_damage=2 * x * x, temp_duration=2)

    @staticmethod
    def calculate_tuxing(x: int, target: Entity = None) -> dict:
        """土行X：支付X法力，除目标外所有角色平分X²点伤害。"""
        who = target.name if target is not None else "未选定目标"
        return DaoWenEngine._wuxing_base(
            "土行", x, f"除{who}外所有角色平分{x * x}点伤害", split_damage=x * x)

    @staticmethod
    def calculate_huali(x: int, target: Entity = None) -> dict:
        """化力X：支付X法力，目标获得X层化力，每层抵消1次任意大小伤害，0伤害也消耗，代价和直接失去生命不消耗，持续∞。
        0伤害照样消耗1层；代价与直接失去生命不是伤害，不消耗化力。同名叠层。"""
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            raise ValueError("化力X必须≥1且为整数")
        target_name = target.name if target is not None else "未选定目标"
        charges = x
        return {
            "dao_wen": "化力", "x": x,
            "cost_type": CostType.MANA.value, "cost": x,
            "negate_charges": charges,
            "target_name": target_name,
            "summary": (f"支付{x}法力，{target_name}获得{charges}层化力，"
                        f"每层抵消1次任意大小伤害，0伤害也消耗，代价和直接失去生命不消耗，持续∞"),
        }

    
    @staticmethod
    def calculate_chuansuo(x: int, target: Entity = None) -> dict:
        """穿梭X：支付：异变X。使[目标]于X回合后进入战场。

        2026-12-21 用户裁定：原【封印】改名为【穿梭】（普通后天道纹，不进 6 先天），
        效果与代价不变。旧名【封印】不再注册、不加 LEGACY_DAOWEN_ALIASES（提交旧名报未持有）。
        内部暂离机制字段（sealed_relics / delay_monster_reentry / is_sealed_away 等）保持不变。

        目标由"只限怪物"放开为**任意目标**——敌人、[朋友]、
        [员工]、造物、敌对轮回者，以及施法者自己都可以被送往暂离。
        暂离的语义不变：从场上摘走，X 回合后的[回始]回到它原本所在的阵营与位置
        （见 GameState.detach_from_field / reattach_to_field）。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "穿梭",
            "x": x,
            "cost_type": CostType.MUTATION.value,
            "cost_mutation": x,
            "delay_monster_reentry": True,
            "delay_rounds": x,
            "target_name": target_name,
            "summary": f"异变+{x}，使{target_name}延后{x}回合再入场"
        }
    
    # ---- 怪物原始道纹 ----
    
    @staticmethod
    def calculate_quanli(x: int, target: Entity = None) -> dict:
        """全力X：支付：异变5X。使[目标]造成的伤害等同其法限，持续X

        实现走状态层（状态名"全力"），由伤害/攻击力计算读取。
        生效期间[目标]的伤害按其法限计，不再随当前法力下降而下降。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "全力",
            "x": x,
            "cost_type": CostType.MUTATION.value,
            "cost_mutation": 5 * x,
            "attack_power_to_mana_limit": True,
            "duration": x,
            "summary": f"异变+{5*x}，使{target_name}造成的伤害等同其法限，持续{x}"
        }
    
    @staticmethod
    def calculate_qianghua(x: int, target: Entity = None) -> dict:
        """强化X：支付：法力X与生命2X。使[目标]造成的伤害增加2X，持续∞。

        一条复合途径、两种资源同时支付。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "强化", "x": x, "cost_type": CostType.MANA.value,
            "cost": x, "cost_hp": 2 * x, "attack_bonus": 2 * x, "duration": -1,
            "summary": f"支付：法力{x}与生命{2*x}，使{target_name}造成的伤害增加{2*x}，持续∞",
        }

    @staticmethod
    def calculate_jinghua(x: int, target: Entity = None, cost_choices: list[dict] | None = None) -> dict:
        """净化X：支付：法力20X。选择目标拥有的数值类代价及各层数，可混选，总层数不超过X。

        仅限法限、枯竭、血限、异变；失忆、冷却与已经失去的生命不在范围内。
        可混选多种代价：每项显式给出 layers（单选项省略 layers 时默认吃满 X），
        所有 layers 之和不得超过 X；代价恒按声明的 X 支付 20X，未用完的层数不返还。
        """
        target_name = target.name if target is not None else "未选定目标"
        allowed = PURIFIABLE_COST_KINDS
        if not isinstance(cost_choices, list) or not cost_choices:
            raise ValueError("净化必须显式选择目标拥有的数值类代价")
        normalized: list[dict] = []
        for item in cost_choices:
            if not isinstance(item, dict):
                raise ValueError("净化选择必须是对象")
            kind = normalize_payment_type(item.get("type", ""))
            if kind not in allowed:
                raise ValueError("净化仅支持数值类代价：血限/枯竭/法限/异变，不支持失忆、冷却或已经失去的生命")
            normalized.append({"type": kind, "layers": item.get("layers")})
        kinds = [item["type"] for item in normalized]
        if len(set(kinds)) != len(kinds):
            raise ValueError("净化同一种代价只能选择一次；请合并为一项并给出总层数")
        if any(item["layers"] is None for item in normalized) and len(normalized) > 1:
            raise ValueError("净化选择多种代价时必须显式给出每种代价的层数")
        chosen: dict[str, int] = {}
        for item in normalized:
            kind = item["type"]
            layers = x if item["layers"] is None else item["layers"]
            if type(layers) is not int or isinstance(layers, bool):
                raise ValueError("净化层数必须是正整数")
            if layers < 1:
                raise ValueError("净化层数必须为正整数")
            chosen[kind] = layers
        total = sum(chosen.values())
        if total > x:
            raise ValueError(f"净化总层数{total}超过X={x}")
        if target is not None:
            for kind, layers in chosen.items():
                owned = purifiable_cost_layers(target, kind)
                if owned <= 0:
                    raise ValueError(f"目标未拥有可净化的【{kind}】层数")
                if layers > owned:
                    raise ValueError(
                        f"净化选择{kind}{layers}层超过目标实际持有的{owned}层")
        detail = "、".join(f"{kind}-{n}" for kind, n in chosen.items())
        return {
            "dao_wen": "净化", "x": x, "cost_type": CostType.MANA.value, "cost": 20 * x,
            "cost_reductions": chosen, "purified_layers": total,
            "summary": f"支付：法力{20*x}。使{target_name}的{detail}（合计{total}层，≤X={x}）",
        }

    @staticmethod
    def calculate_feixing(x: int) -> dict:
        """飞行X：支付：冷却X。非飞行者无法把飞行者选为[目标]，持续X。"""
        return {
            "dao_wen": "飞行", "x": x,
            "cost_type": CostType.COOLDOWN.value, "cost": x,
            "duration": x,
            "summary": f"冷却{x}场，非飞行者无法把你选为[目标]，持续{x}",
        }

    @staticmethod
    def calculate_bizhong(x: int, target: Entity = None) -> dict:
        """必中X：支付：异变X。只封锁[目标]回合外主动发动道纹，持续X。

        2026-12-13 用户裁定：必中是目标侧持续状态，不按选中次数扣减；
        以发动道纹步骤构成的回合外反应法术也受限，非道纹类回合外响应不一概封锁。
        自动触发与预存状态照常结算。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "必中",
            "x": x,
            "cost_type": CostType.MUTATION.value,
            "cost_mutation": x,
            "duration": x,
            "summary": f"异变+{x}，仅封锁{target_name}回合外主动发动道纹，持续{x}"
        }
    

    @staticmethod
    def calculate_ruhua(x: int, target: Entity = None) -> dict:
        """弱化X：支付：法力2X。使[目标]造成的伤害-X，持续∞"""
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "弱化",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": 2 * x,
            "attack_reduction": x,
            "duration": -1,
            "summary": f"支付：{2 * x}法力，使{target_name}造成的伤害-{x}，持续∞"
        }
    

    # 原【操作】改名【操纵】（旧名只允许在读入边界映射）。
    @staticmethod
    def calculate_caozuo(x: int, target: Entity = None) -> dict:
        """操纵X：支付：属性点2X。[目标]接下来X次选中的目标由你决定。"""
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "操纵",
            "x": x,
            "cost_type": "属性点",
            "cost_attribute_points": 2 * x,
            "manipulation_uses": x,
            "summary": f"支付：属性点{2 * x}，{target_name}接下来{x}次选中的目标由你决定",
        }

    # 饥饿为扭曲都市新增道纹（二组，与增殖反转）。
    @staticmethod
    def calculate_ji_e(x: int, target: Entity = None) -> dict:
        """饥饿X：支付：法力2X。使[目标]的[血限]等同其当前生命，持续X；到期恢复施加前的[血限]。

        [血限]与当前生命按施加时的快照对齐，剩余回合按普通持续状态递减。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        hp = int(getattr(target, "current_hp", 0) or 0) if target is not None else 0
        return {
            "dao_wen": "饥饿", "x": x,
            "cost_type": CostType.MANA.value, "cost": 2 * x,
            "duration": x,
            "hunger_blood_limit": True,
            "summary": f"支付：法力{2 * x}，使{target_name}的血限等同其当前生命"
                       f"（{hp}），持续{x}",
        }

    # 扭曲为扭曲都市新增道纹（二组，与坏死反转）。
    @staticmethod
    def calculate_niuqu(x: int, target: Entity = None) -> dict:
        """扭曲X：支付：法力3X。使[目标]下一次生命增加量×2^X，结算后复核。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "扭曲", "x": x,
            "cost_type": CostType.MANA.value, "cost": 3 * x,
            "next_heal_doublings": x,
            "summary": f"支付：法力{3 * x}，使{target_name}下一次生命增加量×{2 ** x}，结算后复核",
        }

    # 淬火为龙心谷新增道纹（节点组，与炽热反转）。
    @staticmethod
    def calculate_cuihuo(x: int, target: Entity = None) -> dict:
        """淬火X：支付：法力2X。使[目标]所有遗物的当前耐久+X（不超过各自的耐久上限）。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "淬火", "x": x,
            "cost_type": CostType.MANA.value, "cost": 2 * x,
            "consumable_durability_gain": x,
            "summary": f"支付：法力{2 * x}，使{target_name}所有遗物当前耐久+{x}",
        }

    # 炽热为龙心谷新增道纹，与【熔化】互为反转，效果方向相反。
    @staticmethod
    def calculate_chire(x: int, target: Entity = None) -> dict:
        """炽热X：支付：法力3X。使[目标]所有遗物的当前耐久-X，最低为0；只削当前耐久，不销毁条目。

        0 耐久只是不能使用，仍可被具体维修/物品效果恢复，这一点与【熔化】相反。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "炽热", "x": x,
            "cost_type": CostType.MANA.value, "cost": 3 * x,
            "consumable_durability_loss": x,
            "summary": f"支付：法力{3 * x}，使{target_name}所有遗物当前耐久-{x}（最低0，不销毁）",
        }

    # 熔化为龙心谷新增道纹，移除条目本身（与炽热只削耐久相反）。
    @staticmethod
    def calculate_ronghua(x: int, target: Entity = None) -> dict:
        """熔化X：支付：法力5X。销毁[目标]所有当前耐久≤X的遗物条目（含0耐久）。

        与【炽热】不同，这里是移除条目本身，切断之后对原条目的恢复与同名合并路径。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "熔化", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "consumable_destroy_threshold": x,
            "summary": f"支付：法力{5 * x}，销毁{target_name}当前耐久≤{x}的全部遗物",
        }

    # 锻造为龙心谷新增道纹，只发现既有固定规格遗物。
    @staticmethod
    def calculate_duanzao(x: int) -> dict:
        """锻造X：支付：法力5X。发现一个既有固定规格遗物，给予其X点耐久（当前耐久与耐久上限同取X）。

        不接受自定义物品名称或效果：候选池只含已登记的固定规格遗物。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        return {
            "dao_wen": "锻造", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "consumable_forge_uses": x,
            "summary": f"支付：法力{5 * x}，发现一个遗物并给予其{x}耐久",
        }

    # 涌潮为沉沦海新增道纹。
    @staticmethod
    def calculate_yongchao(x: int, target: Entity = None) -> dict:
        """涌潮X：支付属性点2X，目标法力可超出法限，持续X。到期丢弃超出部分。

        到期把当前法力压回原法限。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "涌潮", "x": x,
            "cost_type": "属性点",
            "cost_attribute_points": 2 * x,
            "duration": x,
            "infinite_mana_limit": True,
            "summary": f"支付属性点{2 * x}，{target_name}法力可超出法限，持续{x}（到期丢弃超出部分）",
        }

    @staticmethod
    def calculate_chizhi(x: int, target: Entity = None) -> dict:
        """迟滞X：支付：冷却X。使[目标]行动所需出手+1，持续X。

        「行动」按通用口径覆盖所有行动：攻击、施法、发动道纹、普通行动，
        以及原本零出手的回合外行动。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "迟滞",
            "x": x,
            "cost_type": CostType.COOLDOWN.value,
            "cost": x,
            "duration": x,
            "action_cost_penalty": 1,
            "summary": f"支付：冷却{x}，使{target_name}行动所需出手+1，持续{x}",
        }

    @staticmethod
    def calculate_posui(x: int, target: Entity = None) -> dict:
        """破碎X：支付：法力X。使[目标]接下来受到的每次伤害额外复制X次，持续1。

        2026-12-07 用户裁定（Issue #150）：
          * 名称：原【全速】改名为【破碎】（旧名的「攻击次数＝速限」效果整体废止）。
            原【全速】所在的通用三组位置随名称一起撤销，等待用户后续补位；
            当前占用通用一组的【庇护】原位置（庇护升为先天道纹而离场）。
          * 支付：法力X。原条文是「冷却X」；现行冷却数额≤法限（B5），
            本效果要能按 X=3 结算（不限于低法限发动者），故用户裁定改为法力X。
          * 效果：每次伤害**额外复制X次**，复制份与原伤害数值完全相同——
            不重新计算来源、法力、攻击段数或任何伤害修正；过一次护盾/减伤的是
            原件，复制份按固定值直接扣生命（`_apply_posui_copy`）。
          * 与原伤害的关系：原伤害100、X=3 → 共承受 4 次 100 点。
            与遗物【灼罪钉】的「每次受到伤害数值+1」不同，不得混淆。
          * 持续1：只覆盖接下来这一次结算窗口内的每次伤害，回合结束即消散
            （状态 remaining_rounds=1，走回终递减）。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "破碎",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": x,
            "damage_copy_times": x,
            "duration": 1,
            "summary": f"支付：法力{x}，使{target_name}接下来受到的每次伤害额外复制{x}次，持续1",
        }

    @staticmethod
    def calculate_chuansong(x: int, target: Entity = None,
                            enemy_top_mana_limit: int = 0) -> dict:
        """传送X（先天道纹）：支付法力X。使[目标]获得X层脱离进度（可累计保留）。

        【传送】为先天道纹之一（6 先天之一），来路为出生配置／绝境觉醒／残韵反向；
        先天道纹不占死者之页。
        内部层数字段仍为 `escape_layers`（沿用原层数脱战机制，不另立第二套）：
          * 层数判定：层数 ≥ 敌方法限 − 目标法限 时立刻脱离本场战斗。
            敌方法限取敌方侧存活单位的最高[法限]（无存活敌方按 0）；
            差值为负或零时门槛为 0 → 任意正的X都满足，立即脱离。
          * 层数未达门槛时保留累计，下次发动可继续叠加。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "传送",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": x,
            "escape_layers": x,
            "enemy_top_mana_limit": max(0, int(enemy_top_mana_limit or 0)),
            "summary": f"支付法力{x}，使{target_name}获得{x}层脱离进度",
        }

    @staticmethod
    def calculate_gedang(x: int, target: Entity = None) -> dict:
        """铸盾X：支付法力X。使[目标]获得X²格挡。

        普通后天道纹（原【格挡】道纹改名铸盾，状态名保留格挡）。
        格挡分批持有：每批独立持续2个目标回合，先扣最早到期的一批，0伤不扣层。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "铸盾",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": x,
            "timed_shield": x * x,
            "shield_duration": 2,
            "target_name": target_name,
            "summary": f"支付法力{x}，使{target_name}获得{x * x}格挡",
        }

    @staticmethod
    def calculate_kanpo(x: int, target: Entity = None) -> dict:
        """看破X：支付：法力X。目标可以看到所有数值，持续X。

        2026-12-21 用户裁定原话：「支付：法力X，目标可以看到所有数值，持续 X」。
        - 【看破】是 6 个先天道纹之一；先天道纹不占死者之页。
        - 状态名固定为 `看破`（不可用「洞察」——「洞察」已被回蓝机制占用）。
          持续X按目标自己的回合结束递减（规则正文：持续X）。
        - 「看到所有数值」由 CombatEngine.visible_values_for / GameEngine.get_visible_values
          提供持续期间的全员完整数值快照（生命/血限、法力/法限、格挡、出手、道纹当前X与冷却、
          状态数值与回合、代价层数、遗物耐久等）；
          引擎 `execute_action` / `get_state` 的战斗完整事实与死斗前台战报过滤（duel_perspective）
          按既有架构口径保留，不在引擎内封堵。
        - （与历史废稿 A13「看破、预测闪避后追加禁闪」非同一机制——闪避早已废止。）
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "看破",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": x,
            "duration": x,
            "target_name": target_name,
            "summary": f"支付：法力{x}，使{target_name}可以看到所有数值，持续{x}",
        }
    



    @staticmethod
    # （A14）：【shuaibai】整条删除——不做闭环补位、不设计替换道纹。

    

    @staticmethod
    def calculate_bianxing(x: int, target: Entity = None, identity: str | None = None,
                           identities: dict | None = None) -> dict:
        """变形X：支付：法力X。选 X 个[目标]（可含自己），逐个把其种族改成你指定的种族，持续X。

        目标与种族逐项配对：`identities` 是 {目标运行时id或名字: 种族}，来自玩家/怪物
        的显式提交；只给单个 `identity` 时作为本次全部目标的缺省种族（怪物单目标路径）。
        可选种族＝`enums.RACE_IDENTITIES`；血族／赤族／龙族／鲛族是遗物／道纹的统称，
        不是种族栏的值，故不在候选内。
        """
        mapping: dict[str, str] = {}
        if isinstance(identities, dict):
            for ref, value in identities.items():
                # 逐目标提交的种族必须逐个合法（少写/写错都拒绝）。
                mapping[str(ref)] = resolve_race("" if value is None else str(value))
        # 单一 identity 是「本次全体目标的缺省种族」：留空表示未指定，由提交方校验兜住。
        fallback = resolve_race(str(identity)) if identity else ""
        return {
            "dao_wen": "变形", "x": x, "cost_type": CostType.MANA.value, "cost": x,
            "duration": x, "identity": fallback, "identities": mapping,
            "target_count": x,
            "summary": (f"支付：{x}法力，把{x}个[目标]的种族各改为指定种族，持续{x}"
                        f"（可选：{'、'.join(RACE_IDENTITIES)}）"),
        }

    @staticmethod
    def calculate_huaisi(x: int, target: Entity = None) -> dict:
        """坏死X：支付：法力5X。使[目标]无法获得回复，持续X"""
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "坏死",
            "x": x,
            "cost_type": CostType.MANA.value,
            "cost": 5 * x,
            "duration": x,
            "effect": "无法获得回复",
            "summary": f"支付：{5 * x}法力，使{target_name}无法获得回复，持续{x}"
        }
    

    @staticmethod
    def calculate_dianjin(x: int) -> dict:
        """点金X：代价失忆X；你获得80X属性点。"""
        return {
            "dao_wen": "点金",
            "x": x,
            "cost_type": CostType.AMNESIA.value,
            "cost": x,
            "forget_daowen": x,
            "attribute_point_gain": 80 * x,
            "summary": f"失忆{x}，获得{80*x}个属性点",
        }

    # ---- 罪孽都市专属道纹 ----
    
    # 典当顶替【逼债】的闭环格。
    @staticmethod
    def calculate_diandang(x: int) -> dict:
        """典当X：支付：失忆2X。发现并获得X种道纹。

        发现口径 = 局外【学习】口径（见 engine/gamedata.py::learnability_error）：
        已持有/异副本专属/未解锁门禁/怪物转化/未实装的一律不出池。
        轮回者发动→每种 pending 一组3选1（choose_diandang_daowen 逐组领取）；
        非轮回者发动（如怪物经【原初】借用）→即时随机授予（怪物没有发现选择界面）。
        授予一律受【承载上限】约束，超额不授予。
        """
        return {
            "dao_wen": "典当",
            "x": x,
            "cost_type": CostType.AMNESIA.value,
            "cost": 2 * x,
            "forget_daowen": 2 * x,
            "discover_daowen": x,
            "summary": f"失忆{2 * x}，发现获得{x}种道纹",
        }
    
    # 原【抵扣】改名【豪夺】。
    @staticmethod
    def calculate_haoduo(x: int, target: Entity = None) -> dict:
        """豪夺X：支付：5X属性点，夺取[目标]1件遗物持续X。

        夺取=把目标的一件遗物转移到己方（施法者）临时持有，持续X，到期归还。
        与旧【抵扣】（只封印）的区别：夺取期间施法者**真正持有**该遗物并能触发其被动，
        目标在这段时间里不能触发该遗物。
        加强：可夺对象由遗物扩为遗物；遗物夺取期间可使用，
        到期按归还时剩余耐久还回（已用完的只剩空壳，一并归还）。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "豪夺", "x": x,
            # 支付：5X属性点（沿用现有 cost_attribute_points 付费通道；
            # 不写 cost_type=MANA，避免被当成法力支付）。
            "cost_type": "代价", "cost_attribute_points": 5 * x,
            "relic_steal": 1, "item_steal": 1, "duration": x,
            "summary": f"支付：{5*x}属性点，夺取{target_name}一件遗物，持续{x}"
        }

    # 【抢劫】【勒索】删除，补入主环四纹。
    @staticmethod
    def calculate_shuojin(x: int, target: Entity = None) -> dict:
        """烁金X：支付：法力X。使[目标]属性点减少10X。"""
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "烁金", "x": x, "cost_type": CostType.MANA.value, "cost": x,
            "attribute_point_burn": 10 * x,
            "summary": f"支付：{x}法力，使{target_name}属性点减少{10 * x}",
        }

    @staticmethod
    def calculate_mingmie(x: int, target: Entity = None,
                           relic_names: Optional[list] = None) -> dict:
        """明灭 X：支付生命12X，目标的 X 件遗物变为相反状态"""
        picked = list(relic_names or [])
        if picked and len(picked) != x:
            raise ValueError("明灭需要恰好X件遗物")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "明灭", "x": x,
            "cost_type": CostType.BLEED.value, "cost": 12 * x, "cost_hp": 12 * x,
            "relic_toggle": x, "relic_names": picked,
            "target_name": target_name,
            "summary": f"支付生命{12 * x}，{target_name}的 {x} 件遗物变为相反状态",
        }

    @staticmethod
    def calculate_jiaoyi(x: int) -> dict:
        """交易X：支付：属性点15X。发现X件遗物，仅本场战斗有效。"""
        return {
            "dao_wen": "交易", "x": x, "cost_type": "属性点", "cost_real_attribute_points": 15 * x,
            "relic_discovery": x,
            "summary": f"支付：{15 * x}属性点，发现{x}件遗物，仅本场战斗有效",
        }

    # 旧名 calculate_dikou 不再保留（避免注册时与"豪夺"双注册）。
    
    @staticmethod
    def calculate_jiachao(x: int) -> dict:
        """假钞X：支付：法力X。获得2X假属性点"""
        return {
            "dao_wen": "假钞", "x": x, "cost_type": CostType.MANA.value, "cost": x,
            "fake_attribute_points": 2 * x,
            "summary": f"支付：{x}法力，获得{2*x}假属性点"
        }
    
    # ---- 龙心谷专属道纹 ----
    
    @staticmethod
    # （A13）：【嫁祸】整条删除——效果与遗物【贪婪契约】重复。

    
    @staticmethod
    def calculate_chao(x: int) -> dict:
        """唤潮X：支付：枯竭X。在开放地图中，以自身所在格为中心选择周围X个可用地图格，将其改为【水流】地形；只有鲛族可以进入或穿越【水流】格。"""
        return {"dao_wen": "唤潮", "x": x, "cost_type": CostType.EXHAUST.value,
                "cost_mana_limit": x, "map_terrain": "water_current", "map_terrain_count": x,
                "summary": f"支付：枯竭{x}，在开放地图周围设置{x}格水流地形"}

    @staticmethod
    def calculate_shenjing(x: int) -> dict:
        """蜃景X：支付：枯竭X。在开放地图的施术者所在格创造X个外观与施术者相同的地图幻象；生成后，施术者与幻象分别向不同方向自主移动，欺骗追踪与寻路。幻象不参与战斗；被任何其他角色接触时消散，施术者死亡时其全部幻象消散。进入战斗本身不会清除幻象。"""
        return {"dao_wen": "蜃景", "x": x, "cost_type": CostType.EXHAUST.value,
                "cost_mana_limit": x, "map_illusions": x,
                "summary": f"支付：枯竭{x}，在开放地图创造{x}个地图幻象"}

    @staticmethod
    def calculate_liudong(x: int, target: Entity = None) -> dict:
        """流动X：支付：法力10X。将[目标]身上的X个“持续Y”转移至另一名[目标]。"""
        if target is None:
            raise ValueError("流动必须显式选择来源目标")
        return {
            "dao_wen": "流动", "x": x, "cost_type": CostType.MANA.value,
            "cost": 10 * x, "transfer_status_count": x,
            "summary": f"支付：{10*x}法力，将{target.name}的{x}个持续状态转移至另一目标",
        }

    @staticmethod
    def calculate_yiwang(x: int, target: Entity = None) -> dict:
        """遗忘X：支付：法力20X。移除[目标]身上的X种“持续Y”。"""
        if target is None:
            raise ValueError("遗忘必须显式选择目标")
        return {
            "dao_wen": "遗忘", "x": x, "cost_type": CostType.MANA.value,
            "cost": 20 * x, "remove_status_count": x,
            "summary": f"支付：{20*x}法力，移除{target.name}的{x}种持续状态",
        }

    @staticmethod
    def calculate_bingdong(x: int, target: Entity = None) -> dict:
        """冰冻X：支付：冷却X。选择[目标]拥有的X种道纹，使其无法生效，已有效果一并暂停，持续∞。

        目标不足X种时，支付与效果使用的X均在发动前自动降至实际种数；
        目标0种时按通用X=0规则不发动。
        """
        if target is None:
            raise ValueError("冰冻必须显式选择目标")
        return {
            "dao_wen": "冰冻", "x": x, "cost_type": CostType.COOLDOWN.value,
            "cost": x, "duration": -1, "freeze_count": x,
            "summary": f"冷却{x}，冻结{target.name}的{x}种道纹及其已有效果，持续∞",
        }

    @staticmethod
    def calculate_dameng(x: int, target: Entity = None) -> dict:
        """大梦X：支付：法力5X。使[目标]额外经历X个回合；世界回合数不变，不提供额外行动机会。"""
        if target is None:
            raise ValueError("大梦必须显式选择目标")
        return {
            "dao_wen": "大梦", "x": x, "cost_type": CostType.MANA.value,
            "cost": 5 * x, "extra_target_rounds": x,
            "summary": f"支付：{5*x}法力，使{target.name}真实额外经历{x}回合",
        }

    @staticmethod
    def calculate_chenni(x: int, target: Entity = None) -> dict:
        """沉溺X：支付：法力10X。使[目标]无法经历X个回合。"""
        if target is None:
            raise ValueError("沉溺必须显式选择目标")
        return {
            "dao_wen": "沉溺", "x": x, "cost_type": CostType.MANA.value,
            "cost": 10 * x, "duration": -1 if x > 0 else 0,
            "block_target_rounds": x,
            "summary": f"支付：{10*x}法力，使{target.name}无法经历{x}个回合",
        }

    @staticmethod
    def calculate_huixiang(x: int, target: Entity = None, status_index: int = None) -> dict:
        """回响X：支付：法力5X。使[目标]的一种“持续Y”变为“持续Y＋X”。"""
        return {"dao_wen": "回响", "x": x, "cost_type": CostType.MANA.value,
                "cost": 5 * x, "extend_duration": x, "status_index": status_index,
                "summary": f"支付：{5*x}法力，将目标一种持续时间增加{x}"}

    @staticmethod
    def calculate_chutu(x: int) -> dict:
        """出土X：支付：生命10X。自身接下来X次道纹变化保留原道纹。"""
        return {"dao_wen": "出土", "x": x, "cost_type": CostType.BLEED.value,
                "cost_hp": 10 * x, "preserve_daowen_changes": x,
                "summary": f"生命{10*x}，自身接下来{x}次道纹变化保留原道纹"}

    @staticmethod
    def calculate_busi(x: int, target: Entity = None) -> dict:
        """不死X：支付：冷却X。使[目标]的生命无法降至1以下，持续X。"""
        return {"dao_wen": "不死", "x": x, "cost_type": CostType.COOLDOWN.value,
                "cost": x, "duration": x, "hp_floor": 1,
                "summary": f"冷却{x}，目标生命下限1，持续{x}"}

    @staticmethod
    def calculate_cuangai(x: int, target: Entity = None) -> dict:
        """篡改X：支付：生命3X。使[目标]接下来X次发动道纹的目标由你选择。"""
        return {"dao_wen": "篡改", "x": x, "cost_type": CostType.BLEED.value,
                "cost_hp": 3*x, "tamper_activations": x,
                "summary": f"生命{3*x}，接管目标接下来{x}次道纹的目标选择"}

    @staticmethod
    def calculate_cuihua(x: int, target: Entity = None) -> dict:
        """催化X：支付：冷却2X。使自身或[目标]X种处于【冷却】状态的道纹立即发动一次。"""
        return {"dao_wen": "催化", "x": x, "cost_type": CostType.COOLDOWN.value,
                "cost": 2*x, "catalysis_count": x,
                "summary": f"冷却{2*x}，使目标{x}种冷却中的道纹立即发动一次"}

    # ========== 乱葬岗（二阶）专属道纹 ==========

    @staticmethod
    def calculate_yapo(x: int, target: Entity = None) -> dict:
        """压迫X：支付：法力10X。除[目标]外，所有角色仅能显式选择自身为[目标]，持续X。

        压迫是飞行的反转：持续状态挂在本次显式[目标]身上；除该目标外，
        其他角色仅能显式选择自身为[目标]。不检查生命、不判死。
        """
        target_name = target.name if target is not None else "[目标]"
        return {
            "dao_wen": "压迫", "x": x,
            "cost_type": CostType.MANA.value, "cost": 10 * x,
            "duration": x,
            "summary": f"支付：{10*x}法力；除{target_name}外，所有角色仅能显式选择自身为[目标]，持续{x}",
        }

    @staticmethod
    def calculate_diaoling(x: int, target: Entity = None) -> dict:
        """凋零X：支付：法力10X。除[目标]外，当前生命≤X的角色立即死亡。

        一次性瞬发效果：只在施放当次按场上快照判定，不挂持续状态；后续生命变化
        或新角色入场不会再次触发。判定当前生命而非血限，施法者并非目标时同样
        参与判定；直接判死而非伤害。
        """
        target_name = target.name if target is not None else "[目标]"
        return {
            "dao_wen": "凋零", "x": x,
            "cost_type": CostType.MANA.value, "cost": 10 * x,
            "diaoling_threshold": x,
            "summary": (f"支付：{10 * x}法力，除{target_name}外，"
                        f"当前生命≤{x}的角色立即死亡"),
        }

    @staticmethod
    def calculate_gouhun(x: int, target: Entity = None, daowen_names: list = None) -> dict:
        """勾魂X：支付：法力5X。将［目标］的X种道纹转移至1个［造物］身上，持续∞。

        重做：旧「无法获得[法力]」效果整条撤销（can_gain_mana
        不再读【勾魂】）。转移是把道纹实例从[目标]身上整只搬到指定的一个
        [造物]身上（造物已持有同名时该种不转移）；[目标]有【出土】余次时
        按次保留原道纹、改为复制。持续∞＝转移在本场内不自动返回。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        names = [str(n) for n in (daowen_names or []) if n]
        return {
            "dao_wen": "勾魂", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "transfer_daowen_count": x, "transfer_daowen_names": names,
            "summary": f"支付：法力{5 * x}，将{target_name}的{x}种道纹转移至1个[造物]身上",
        }

    # 删除【镇尸】（支付：法力2X。使一个[目标]无法获得[回复]，持续X）。
    # 它与【坏死】是同一效果的**两套实现**（坏死=effect 字符串状态，镇尸=no_heal 布尔钩子），
    # 属硬重复。保留【坏死】作为「无法获得[回复]」的唯一实现；乱葬岗闭环上这一格
    # 留成空占位符（见 RESERVED_SLOT），不直连、不拿别的道纹顶替。

    @staticmethod
    def calculate_zhaohun(x: int) -> dict:
        """招魂X：支付：法力2X。唤回本场已死亡的X个角色作为[造物]，每个生命为12，持续∞。"""
        return {
            "dao_wen": "招魂", "x": x,
            "cost_type": CostType.MANA.value, "cost": 2 * x,
            "revive_temp_friend": True, "revive_count": x, "temp_hp": 12,
            "summary": f"支付：{2 * x}法力，唤回本场已死亡的{x}个角色作为造物（每个生命12，持续∞）"
        }

    @staticmethod
    def calculate_zhenli(x: int, target: Entity = None) -> dict:
        """真理X：支付：冷却2场。提出X句陈述，要求[目标]逐句言明真理；只有被判定为说谎才命零。

        X 决定陈述句数。拒绝回答或无法回答不等于说谎。DM 的说谎裁定经
        GameEngine.submit_ruling 走统一死亡判定入口（_check_hp_zero_death）。
        """
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "真理", "x": x,
            "cost_type": CostType.COOLDOWN.value, "cost": 2,
            "truth_required": True,
            "truth_sentences": x,
            "summary": (f"冷却2场，向{target_name}提出{x}句陈述，要求其逐句言明真理；"
                        f"只有被判定为说谎才命零"),
        }

    @staticmethod
    def calculate_weiyi(x: int, target: Entity = None) -> dict:
        """唯一X：支付：法力5X。使[目标]无法使用用过的道纹，持续X。

        只要成功使用过就计入历史，不限直接发动、法术步骤、瞬发或其它使用方式。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "唯一", "x": x, "cost_type": CostType.MANA.value,
            "cost": 5 * x, "used_daowen_lock": True, "duration": x,
            "summary": f"支付：法力{5*x}，使{target_name}无法使用用过的道纹，持续{x}",
        }

    # ========== 四副本补齐（每副本 8 纹，第二组） ==========

    @staticmethod
    def calculate_bailian(x: int, target: Entity = None) -> dict:
        """百炼X：支付：法力5X。使[目标]使用遗物的效果数值翻倍，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "百炼", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "consumable_effect_multiplier": 2, "duration": x,
            "summary": f"支付：法力{5 * x}，使{target_name}使用遗物的效果数值翻倍，持续{x}",
        }

    @staticmethod
    def calculate_xiushi(x: int, target: Entity = None) -> dict:
        """锈蚀X：支付：法力5X。使[目标]无法使用遗物，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "锈蚀", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "consumable_use_blocked": True, "duration": x,
            "summary": f"支付：法力{5 * x}，使{target_name}无法使用遗物，持续{x}",
        }

    @staticmethod
    def calculate_chongzhu(x: int, target: Entity = None, item_name: str = "") -> dict:
        """重铸X：支付：法力3X。选择[目标]1个遗物，从X～2X中随机抽取整数作为其当前耐久与耐久上限。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "重铸", "x": x,
            "cost_type": CostType.MANA.value, "cost": 3 * x,
            "recast_item_name": str(item_name or ""),
            "recast_min": x, "recast_max": 2 * x,
            "summary": f"支付：法力{3 * x}，重铸{target_name}的1个遗物，耐久在{x}～{2 * x}间随机",
        }

    @staticmethod
    def calculate_huilu_item(x: int, target: Entity = None, item_name: str = "") -> dict:
        """回炉X：支付：法力3X。销毁[目标]的1个遗物，为其发现1个耐久为X的遗物。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "回炉", "x": x,
            "cost_type": CostType.MANA.value, "cost": 3 * x,
            "reforge_destroy_item_name": str(item_name or ""),
            "reforge_discovery_uses": x,
            "summary": f"支付：法力{3 * x}，销毁{target_name}的1个遗物并为其发现1个耐久{x}的遗物",
        }

    @staticmethod
    def calculate_heti(x: int) -> dict:
        """合体X：支付：法力5X。将X个[造物]合并为1个[造物]，其所有属性与状态取被合并[造物]之和。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        return {
            "dao_wen": "合体", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "merge_creations": x,
            "summary": f"支付：法力{5 * x}，将{x}个造物合并为1个（属性与状态取总和）",
        }

    @staticmethod
    def calculate_huashi(x: int, target: Entity = None) -> dict:
        """化尸X：支付：法力5X。使[目标]视为[造物]，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "化尸", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "treated_as_creation": True, "duration": x,
            "summary": f"支付：法力{5 * x}，使{target_name}视为[造物]，持续{x}",
        }

    @staticmethod
    def calculate_lizhong(x: int, target: Entity = None) -> dict:
        """立冢X：支付：法力3X。以[目标]为模板在场上生成X具已击灭的尸体。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "立冢", "x": x,
            "cost_type": CostType.MANA.value, "cost": 3 * x,
            "corpse_copies": x,
            "summary": f"支付：法力{3 * x}，以{target_name}为模板生成{x}具已击灭的尸体",
        }

    @staticmethod
    def calculate_jieshi(x: int, target: Entity = None, corpse_name: str = "") -> dict:
        """借尸X：支付：法力5X。使[目标]的[法限]、[血限]、当前法力与当前生命变为场上1具尸体生前对应数值，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "借尸", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "borrow_corpse_name": str(corpse_name or ""), "duration": x,
            "summary": f"支付：法力{5 * x}，使{target_name}的[法限]、[血限]、当前法力与当前生命变为一具尸体生前的对应数值，持续{x}",
        }

    @staticmethod
    def calculate_suoqu(x: int, target: Entity = None, resource_type: str = "法力") -> dict:
        """索取X：支付：法力5X。选择一种资源类支付途径，使[目标]强制支付X并由你获得等量该资源。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        kind = normalize_payment_type(resource_type)
        if kind not in RESOURCE_TYPES:
            raise ValueError(f"索取的资源类支付途径非法：{resource_type}；可选{'/'.join(sorted(RESOURCE_TYPES))}")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "索取", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "demand_resource_type": kind, "demand_amount": x,
            "summary": f"支付：法力{5 * x}，使{target_name}强制支付{x}点{kind}并由你获得等量{kind}",
        }

    @staticmethod
    def calculate_nixue(x: int, target: Entity = None) -> dict:
        """逆血X：支付：属性点X。使[目标]的当前生命与已损生命互换（最低保留1点生命），持续X。

        承接原【永生】草案的互换口径：互换造成的生命增加视为回复、减少视为
        失血，均按既有规则结算；持续结束时恢复至本次互换发生前记录的当前
        生命，而不是按届时数值再次互换；不回退期间的回复记录、失血记录
        或已支付代价。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "逆血", "x": x,
            "cost_type": "属性点", "cost_attribute_points": x,
            "swap_hp_with_lost": True, "duration": x,
            "summary": f"支付：属性点{x}，使{target_name}的当前生命与已损生命互换（最低保留1），持续{x}",
        }

    @staticmethod
    def calculate_yongsheng(x: int, target: Entity = None) -> dict:
        """永生X：支付：冷却X。使[目标]受到的伤害改为回复等量生命，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "永生", "x": x,
            "cost_type": CostType.COOLDOWN.value, "cost": x,
            "damage_converted_to_heal": True, "duration": x,
            "summary": f"支付：冷却{x}，使{target_name}受到的伤害改为回复等量生命，持续{x}",
        }

    @staticmethod
    def calculate_chuyong(x: int, target: Entity = None) -> dict:
        """初拥X：支付：生命5X。使[目标]的当前生命与[血限]同你保持一致，持续X。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "初拥", "x": x,
            "cost_type": CostType.BLEED.value, "cost_hp": 5 * x,
            "mirror_caster_vitals": True, "duration": x,
            "summary": f"支付：生命{5 * x}，使{target_name}的当前生命与[血限]同你保持一致，持续{x}",
        }

    @staticmethod
    def calculate_ganran(x: int, target: Entity = None, daowen_names: list = None) -> dict:
        """感染X：支付：异变2X。使[目标]的X种道纹变为【感染】，持续∞。

        替换时保留原道纹信息，供尘封图书馆恢复；后续感染仍须主动发动并
        支付代价，不会自动传播。被替换的道纹不再可用，原位置改记【感染】。
        """
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        names = [str(n) for n in (daowen_names or []) if n]
        return {
            "dao_wen": "感染", "x": x,
            "cost_type": CostType.MUTATION.value, "cost_mutation": 2 * x,
            "infect_daowen_count": x, "infect_daowen_names": names,
            "summary": f"支付：异变{2 * x}，使{target_name}的{x}种道纹变为【感染】",
        }

    @staticmethod
    def calculate_chongyan(x: int, target: Entity = None, replay_name: str = "") -> dict:
        """重演X：支付：法力10X。选择[目标]本场已发动过的一种道纹，以数值X发动。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "重演", "x": x,
            "cost_type": CostType.MANA.value, "cost": 10 * x,
            "replay_numeric": x, "replay_daowen_name": str(replay_name or ""),
            "replay_source_name": target_name,
            "summary": f"支付：法力{10 * x}，重演{target_name}本场已发动过的一种道纹（数值{x}）",
        }

    @staticmethod
    def calculate_yuanchu(x: int, target: Entity = None) -> dict:
        """原初X：支付：异变5X。借用[目标]身上自身未拥有的随机X种道纹，持续∞。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "原初", "x": x,
            "cost_type": CostType.MUTATION.value, "cost_mutation": 5 * x,
            "borrow_daowen_count": x, "duration": -1,
            "summary": f"支付：异变{5 * x}，借用{target_name}身上自身未拥有的随机{x}种道纹",
        }

    @staticmethod
    def calculate_bingbian(x: int, target: Entity = None,
                           from_kind: str = "", to_kind: str = "") -> dict:
        """病变X：支付：法力5X。将[目标]拥有的至多X层数值类代价转化为另一种数值类代价。"""
        if x < 1:
            raise ValueError("X必须为正整数")
        src = normalize_payment_type(from_kind) if from_kind else ""
        dst = normalize_payment_type(to_kind) if to_kind else ""
        if src and src not in PURIFIABLE_COST_KINDS:
            raise ValueError(f"病变源代价仅支持数值类代价：{'/'.join(PURIFIABLE_COST_KINDS)}")
        if dst and dst not in PURIFIABLE_COST_KINDS:
            raise ValueError(f"病变目标代价仅支持数值类代价：{'/'.join(PURIFIABLE_COST_KINDS)}")
        if src and dst and src == dst:
            raise ValueError("病变不能把代价转化为同一种代价")
        target_name = target.name if target is not None else "未选定目标"
        return {
            "dao_wen": "病变", "x": x,
            "cost_type": CostType.MANA.value, "cost": 5 * x,
            "convert_cost_from": src, "convert_cost_to": dst,
            "convert_cost_layers": x,
            "summary": f"支付：法力{5 * x}，将{target_name}至多{x}层数值类代价转化为另一种数值类代价",
        }

    # ========== 统一调度入口 ==========
    
    _registry: dict = {}  # 运行时注册（兼容映射：名字 → 计算函数）
    _contracts: dict[str, DaoWenContract] = {}
    _extra_registry: dict[str, tuple[Any, DaoWenContract]] = {}
    
    @classmethod
    def register_all(cls):
        """注册所有道纹计算函数"""
        # 静态内容统一走“函数 + 注册调用”：不保留独立的 DECLARATIONS 表，
        # 新增道纹只需在同一文件补函数和这一处带 category 的注册。
        CONTRACTS.clear()
        cls._registry = {}
        cls._contracts = CONTRACTS
        cls._register_static("杀伐", cls.calculate_shaifa, category="直接失血", requires_target=True, inputs=("target",))
        cls._register_static("再生", cls.calculate_zaisheng, category="回血", requires_target=True, inputs=("target",))
        cls._register_static("慈悲", cls.calculate_cibei, category="回血", requires_target=True, inputs=("target",))
        cls._register_static("庇护", cls.calculate_bihu, category="无", requires_target=True, inputs=("target",))
        cls._register_static("脆弱", cls.calculate_cuiruo, category="直接失血", requires_target=True, inputs=("target",))
        cls._register_static("波及", cls.calculate_boba, category="无")
        cls._register_static("共罪", cls.calculate_gongzui, category="代价", inputs=("targets",))
        cls._register_static("血契", cls.calculate_xueqi, category="代价", requires_target=True, inputs=("target",))
        cls._register_static("增殖", cls.calculate_zengzhi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("束缚", cls.calculate_shufu, category="无", requires_target=True, inputs=("target",))
        cls._register_static("聚能", cls.calculate_juneng, category="无", inputs=("caster", "attribute_points"))
        cls._register_static("召唤", cls.calculate_zhaohuan, category="无", inputs=("creation_mana_limit",))
        cls._register_static("阴阳", cls.calculate_yinyang, category="伤害", requires_target=True, inputs=("target", "hit_damages"))
        for _name, _calc in (("金行", cls.calculate_jinxing), ("木行", cls.calculate_muxing),
                             ("水行", cls.calculate_shuixing), ("火行", cls.calculate_huoxing),
                             ("土行", cls.calculate_tuxing)):
            cls._register_static(_name, _calc, category="伤害", requires_target=True, inputs=("target",))
        cls._register_static("化力", cls.calculate_huali, category="无", requires_target=True, inputs=("target",))
        cls._register_static("明灭", cls.calculate_mingmie, category="无", requires_target=True, inputs=("target", "relic_names"))
        cls._register_static("操纵", cls.calculate_caozuo, category="无", requires_target=True, inputs=("target",))
        cls._register_static("饥饿", cls.calculate_ji_e, category="无", requires_target=True, inputs=("target",))
        cls._register_static("扭曲", cls.calculate_niuqu, category="回血", requires_target=True, inputs=("target",))
        cls._register_static("淬火", cls.calculate_cuihuo, category="无", requires_target=True, inputs=("target",))
        cls._register_static("炽热", cls.calculate_chire, category="无", requires_target=True, inputs=("target",))
        cls._register_static("熔化", cls.calculate_ronghua, category="无", requires_target=True, inputs=("target",))
        cls._register_static("锻造", cls.calculate_duanzao, category="无")
        cls._register_static("涌潮", cls.calculate_yongchao, category="无", requires_target=True, inputs=("target",))
        cls._register_static("迟滞", cls.calculate_chizhi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("穿梭", cls.calculate_chuansuo, category="无", requires_target=True, inputs=("target",))
        cls._register_static("铸盾", cls.calculate_gedang, category="无", requires_target=True, inputs=("target",))
        cls._register_static("看破", cls.calculate_kanpo, category="无", requires_target=True, inputs=("target",))
        cls._register_static("怜悯", cls.calculate_lianmin, category="无", requires_target=True, inputs=("target", "blocked_type"))
        cls._register_static("全力", cls.calculate_quanli, category="无", requires_target=True, inputs=("target",))
        cls._register_static("强化", cls.calculate_qianghua, category="无", requires_target=True, inputs=("target",))
        cls._register_static("飞行", cls.calculate_feixing, category="无")
        cls._register_static("唯一", cls.calculate_weiyi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("净化", cls.calculate_jinghua, category="代价", requires_target=True, inputs=("target", "cost_choices"))
        cls._register_static("出土", cls.calculate_chutu, category="无")
        cls._register_static("篡改", cls.calculate_cuangai, category="无", requires_target=True, inputs=("target",))
        cls._register_static("催化", cls.calculate_cuihua, category="无", requires_target=True, inputs=("target",))
        cls._register_static("不死", cls.calculate_busi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("必中", cls.calculate_bizhong, category="无", requires_target=True, inputs=("target",))
        cls._register_static("弱化", cls.calculate_ruhua, category="无", requires_target=True, inputs=("target",))
        cls._register_static("破碎", cls.calculate_posui, category="无", requires_target=True, inputs=("target",))
        cls._register_static("传送", cls.calculate_chuansong, category="无", requires_target=True, inputs=("target", "enemy_top_mana_limit"))
        cls._register_static("压迫", cls.calculate_yapo, category="无", requires_target=True, inputs=("target",))
        cls._register_static("变形", cls.calculate_bianxing, category="无", requires_target=True, inputs=("target", "identity", "identities"))
        cls._register_static("坏死", cls.calculate_huaisi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("点金", cls.calculate_dianjin, category="无")
        cls._register_static("典当", cls.calculate_diandang, category="无")
        cls._register_static("豪夺", cls.calculate_haoduo, category="无", requires_target=True, inputs=("target",))
        cls._register_static("烁金", cls.calculate_shuojin, category="无", requires_target=True, inputs=("target",))
        cls._register_static("交易", cls.calculate_jiaoyi, category="无")
        cls._register_static("假钞", cls.calculate_jiachao, category="无")
        cls._register_static("唤潮", cls.calculate_chao, category="无")
        cls._register_static("蜃景", cls.calculate_shenjing, category="无")
        cls._register_static("流动", cls.calculate_liudong, category="无", requires_target=True, inputs=("target",))
        cls._register_static("遗忘", cls.calculate_yiwang, category="无", requires_target=True, inputs=("target",))
        cls._register_static("冰冻", cls.calculate_bingdong, category="无", requires_target=True, inputs=("target",))
        cls._register_static("大梦", cls.calculate_dameng, category="无", requires_target=True, inputs=("target",))
        cls._register_static("沉溺", cls.calculate_chenni, category="无", requires_target=True, inputs=("target",))
        cls._register_static("回响", cls.calculate_huixiang, category="无", requires_target=True, inputs=("target", "status_index"))
        cls._register_static("凋零", cls.calculate_diaoling, category="无", requires_target=True, inputs=("target",))
        cls._register_static("勾魂", cls.calculate_gouhun, category="无", requires_target=True, inputs=("target", "daowen_names"))
        cls._register_static("招魂", cls.calculate_zhaohun, category="无")
        cls._register_static("真理", cls.calculate_zhenli, category="无", requires_target=True, inputs=("target",))
        cls._register_static("百炼", cls.calculate_bailian, category="无", requires_target=True, inputs=("target",))
        cls._register_static("锈蚀", cls.calculate_xiushi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("重铸", cls.calculate_chongzhu, category="无", requires_target=True, inputs=("target", "item_name"))
        cls._register_static("回炉", cls.calculate_huilu_item, category="无", requires_target=True, inputs=("target", "item_name"))
        cls._register_static("合体", cls.calculate_heti, category="无")
        cls._register_static("化尸", cls.calculate_huashi, category="无", requires_target=True, inputs=("target",))
        cls._register_static("立冢", cls.calculate_lizhong, category="无", requires_target=True, inputs=("target",))
        cls._register_static("借尸", cls.calculate_jieshi, category="无", requires_target=True, inputs=("target", "corpse_name"))
        cls._register_static("索取", cls.calculate_suoqu, category="代价", requires_target=True, inputs=("target", "resource_type"))
        cls._register_static("逆血", cls.calculate_nixue, category="直接失血", requires_target=True, inputs=("target",))
        cls._register_static("永生", cls.calculate_yongsheng, category="回血", requires_target=True, inputs=("target",))
        cls._register_static("初拥", cls.calculate_chuyong, category="直接失血", requires_target=True, inputs=("target",))
        cls._register_static("感染", cls.calculate_ganran, category="无", requires_target=True, inputs=("target", "daowen_names"))
        cls._register_static("重演", cls.calculate_chongyan, category="无", requires_target=True, inputs=("target", "replay_name"))
        cls._register_static("原初", cls.calculate_yuanchu, category="无", requires_target=True, inputs=("target",))
        cls._register_static("病变", cls.calculate_bingbian, category="代价", requires_target=True, inputs=("target", "from_kind", "to_kind"))
        # 衍生道纹不属于任何节点组，也不进学习/开局发现池；但它们是正常可发动的
        # 道纹，公式由 engine/derivatives.py 的单途径汇率表生成，避免第二份实现。
        for derived_name in derivative_rules.DERIVED_DAOWEN:
            calculator = derivative_rules.calculator_for(derived_name)
            contract = contract_for_calculator(derived_name, calculator)
            if contract is None:
                raise ValueError(f"衍生道纹 {derived_name} 缺少显式注册契约")
            cls._store_registered(derived_name, calculator, contract)
        # 显式注册的运行期内容在每次静态表重建后仍保留；不依赖函数签名恢复。
        for extra_name, (calculator, contract) in cls._extra_registry.items():
            cls._store_registered(extra_name, calculator, contract)
        missing = [name for name in cls._registry if name not in cls._contracts]
        if missing:
            raise ValueError(f"道纹注册缺少含 category 的显式契约：{missing}")

    @classmethod
    def _store_registered(cls, name: str, calculator: Any,
                          contract: DaoWenContract) -> None:
        """写入兼容注册表和唯一运行时契约缓存。"""
        if not isinstance(contract, DaoWenContract):
            raise TypeError(f"{name} 的注册契约必须是 DaoWenContract")
        cls._registry[name] = calculator
        cls._contracts[name] = contract
        CONTRACTS[name] = contract

    @classmethod
    def _register_static(cls, name: str, calculator: Any, *,
                         category: str, requires_target: bool = False,
                         inputs: tuple[str, ...] = (),
                         selection: str = PER_CAST) -> None:
        """静态道纹也必须走带必填 category 的注册调用。"""
        contract = DaoWenContract(
            category=category, requires_target=requires_target,
            inputs=tuple(inputs), selection=selection,
        )
        cls._store_registered(name, calculator, contract)

    @classmethod
    def register_calculator(cls, name: str, calculator: Any, *,
                            category: str, requires_target: bool = False,
                            inputs: tuple[str, ...] = (),
                            selection: str = PER_CAST) -> None:
        """一次注册“计算函数 + 含必填 category 的显式调用契约”。

        ``inputs`` 必须逐项列出除 x 外的参数；目标是否必选由
        ``requires_target`` 声明，不得再根据函数签名猜测。category 省略或
        非法时不会写入注册表。
        """
        if not isinstance(name, str) or not name:
            raise ValueError("道纹名称不能为空")
        if not callable(calculator):
            raise TypeError("道纹计算函数必须可调用")
        if len(set(inputs)) != len(inputs) or "x" in inputs:
            raise ValueError("inputs 必须是除 x 外的唯一参数名")
        contract = DaoWenContract(
            category=category, requires_target=requires_target,
            inputs=tuple(inputs), selection=selection,
        )
        cls._extra_registry[name] = (calculator, contract)
        cls._store_registered(name, calculator, contract)

    @classmethod
    def contract_for(cls, name: str) -> DaoWenContract:
        """返回注册契约；直接写入注册表但未声明契约的内容必须报错。"""
        if not cls._registry:
            cls.register_all()
        if name not in cls._registry:
            raise ValueError(f"未注册道纹：{name}")
        contract = cls._contracts.get(name)
        if contract is None:
            calculator = cls._registry[name]
            contract = contract_for_calculator(name, calculator)
            if contract is None:
                raise ValueError(
                    f"道纹 {name} 未声明含 category 的显式注册契约；"
                    "请使用 register_calculator(category=...)"
                )
            cls._store_registered(name, calculator, contract)
        return contract

    @classmethod
    def requires_target(cls, name: str) -> bool:
        return cls.contract_for(name).requires_target

    @classmethod
    def accepts_input(cls, name: str, input_name: str) -> bool:
        return cls.contract_for(name).accepts(input_name)
    
    @staticmethod
    def single_round_action_count(entity: Entity) -> int:
        """所有角色基础1出手；禁止用攻击次数冒充，也不按造物/怪物另分基础值。"""
        return max(0, entity.action_count) if entity is not None else 0

    @classmethod
    def migration_status(cls, dao_wen_name: str) -> dict[str, str]:
        """返回该道纹是否已迁入统一数值规则；未迁移项仍走旧行为。"""
        return daowen_migration_status(dao_wen_name)

    @classmethod
    def resolve(cls, dao_wen_name: str, x: int, **kwargs) -> dict:
        """
        统一道纹计算入口
        AI必须通过此接口调用，禁止自行计算
        自动检查X上限
        """
        if not cls._registry:
            cls.register_all()
        
        if dao_wen_name not in cls._registry:
            raise ValueError(f"未知道纹: {dao_wen_name}。可用道纹: {list(cls._registry.keys())}")
        
        # 【唯一】闸门不在这里：计算层只负责算出 calc，不再用异常表达"规则阻断"。
        # 2026-11-02 修复：过去这里 raise ValueError，法术中途撞上【唯一】会被上层
        # 的 `except Exception` 判成 FAILED/INVALID_INPUT（契约错误通道）。现在统一由
        # `Entity.daowen_locked_by_unique()` 判定，各发动入口按自己的语义拒绝：
        #   法术单步 → INTERRUPTED / DAOWEN_UNUSABLE（保留已结算步骤、success=True）
        #   直接发动 → success=False + 明确文案
        #   候选枚举 → 不列入可用反应/可用动作
        caster = kwargs.get("caster")
        # 【聚能】"你的属性点"＝发动者属性点总和（Entity.attribute_points_total，
        # 2026-12-02）：调用方可显式传 attribute_points；否则由 calculate_juneng 从 caster 推导。
        # 不再回退到 GameState.attribute_points（那是局外未分配的池，通常为 0）。

        # 退化X（扭曲都市专属，持续∞）：使目标每次发动道纹时该次数值-X（最低0）。
        # 在 resolve 统一入口削减（玩家/怪物/同伴所有发动路径都经此），与 sim/balance_sim eff_x 同口径。
        if (not kwargs.get("_skip_status_decay", False)
                and caster is not None and hasattr(caster, "has_status")
                and caster.has_status("退化")):
            x = max(0, x - caster.get_status_value("退化"))

        # 获取该道纹的代价类型，检查X上限
        # 先调用一次获取cost_type
        func = cls._registry[dao_wen_name]

        # 波及 X≥2 下限 repealed——X_MIN 装置整套拔除，
        # 不再有「低于下限」的拦截；波及 X=1 合法（单目标全值，见 daowen_effect 分路）。

        contract = cls.contract_for(dao_wen_name)
        params = {"x": x}
        for param_name in contract.inputs:
            if param_name in kwargs:
                params[param_name] = kwargs[param_name]

        result = func(**params)

        # 冷却数额上限（B5）：冷却数额≤发动者法限；真理固定冷却2场除外。
        # 用户裁定（2026-12-25）：怪物不再有特例，与微光者一样有法限/血限面板；
        # 故本校验对所有发动者统一生效，不按实体类型或法限是否为0豁免。
        # 法限为0者冷却数额>0即不可发动——无面板法限的构造体不得发动冷却类道纹。
        if (result.get("cost_type") == "冷却" and dao_wen_name != "真理"
                and caster is not None):
            cooldown_amount = int(result.get("cost", 0) or 0)
            mana_limit = int(getattr(caster, "mana_limit", 0) or 0)
            if cooldown_amount > mana_limit:
                raise ValueError(
                    f"【{dao_wen_name}】冷却数额{cooldown_amount}超过发动者法限{mana_limit}，不能发动")

        # 检查X上限
        cost_type = result.get("cost_type", "支付：")
        if cost_type in cls.X_LIMITS:
            state = kwargs.get("_state", {})
            x_max = cls.X_LIMITS[cost_type](state)
            if x > x_max:
                raise ValueError(
                    f"X={x}超过上限{cost_type}≤{x_max}。"
                    f"道纹: {dao_wen_name}, 代价类型: {cost_type}"
                )
        
        return result
    
    @classmethod
    def list_all(cls) -> list[str]:
        """列出所有已注册道纹"""
        if not cls._registry:
            cls.register_all()
        return list(cls._registry.keys())


# 残韵系统
class ResonanceEngine:
    """
    残韵计算引擎
    转换（平向支流）：平移法则维度
    反转（极性对冲）：逆转因果极性
    曲解（概念腐化）：扭曲代数逻辑

    残韵路径**双向**（自由链边集全 ⇄）。`FREE_EDGES` 里每条边 `(src, 类型, dst)`
    是无向边：两个方向都走同一种残韵、同样消耗残韵核心耐久 1。边表只登记一次，
    不重复登记反向边——双向由 `find_transformations` 在查询时展开。
    自用保留母本并获得新道纹，他人永久替换且施法者同时获得（规则正文·残韵作用）；
    分支、空页与同名唯一校验在发动入口结算，本类只负责边查询与路径合法性。
    """

    # ==================== 自由链边集（2026-12-24 最终版规格 B3/B6/B7/G-2/G-5）====================
    # 单一事实源为《规则正文.md》「残韵作用·自由链边集」（全 ⇄ 双向），此处为其引擎镜像。
    # 迁移硬约束：迁移前快照有效边（91）除操纵/束缚/迟滞关联 6 边按 B6 删除外全量迁入，
    # 再追加 B3 新增 5 边与 B7 转换吞并 10 边，共 100 边；旧分组与占位节点载体已删除。
    # 边表只登记一次无向边，反向由 find_transformations 查询时展开，双向同类型、同支付（核心耐久1）。
    FREE_EDGES = [
        # 反转
        ("杀伐", "反转", "再生"), ("脆弱", "反转", "破碎"), ("强化", "反转", "弱化"),
        ("必中", "反转", "飞行"), ("压迫", "反转", "篡改"), ("点金", "反转", "烁金"),
        ("假钞", "反转", "典当"), ("交易", "反转", "豪夺"), ("增殖", "反转", "饥饿"),
        ("扭曲", "反转", "坏死"), ("化尸", "反转", "勾魂"), ("招魂", "反转", "凋零"),
        ("立冢", "反转", "借尸"), ("血契", "反转", "索取"), ("共罪", "反转", "怜悯"),
        ("不死", "反转", "永生"), ("逆血", "反转", "初拥"), ("淬火", "反转", "炽热"),
        ("百炼", "反转", "锈蚀"), ("锻造", "反转", "熔化"), ("回炉", "反转", "重铸"),
        ("回响", "反转", "遗忘"), ("流动", "反转", "波及"), ("大梦", "反转", "沉溺"),
        ("冰冻", "反转", "涌潮"), ("出土", "反转", "感染"), ("原初", "反转", "唯一"),
        ("净化", "反转", "病变"), ("催化", "反转", "重演"), ("阴阳", "反转", "化力"),
        # 转换
        ("杀伐", "转换", "脆弱"), ("再生", "转换", "破碎"), ("强化", "转换", "全力"),
        ("必中", "转换", "压迫"), ("飞行", "转换", "篡改"), ("点金", "转换", "典当"),
        ("烁金", "转换", "假钞"), ("增殖", "转换", "扭曲"), ("饥饿", "转换", "坏死"),
        ("合体", "转换", "勾魂"), ("招魂", "转换", "立冢"), ("凋零", "转换", "借尸"),
        ("血契", "转换", "共罪"), ("索取", "转换", "怜悯"), ("不死", "转换", "逆血"),
        ("永生", "转换", "初拥"), ("淬火", "转换", "百炼"), ("炽热", "转换", "锈蚀"),
        ("锻造", "转换", "重铸"), ("熔化", "转换", "回炉"), ("回响", "转换", "波及"),
        ("遗忘", "转换", "流动"), ("大梦", "转换", "涌潮"), ("沉溺", "转换", "冰冻"),
        ("出土", "转换", "唯一"), ("感染", "转换", "原初"), ("净化", "转换", "重演"),
        ("病变", "转换", "催化"), ("化力", "转换", "铸盾"), ("杀伐", "转换", "连击"),
        ("杀伐", "转换", "断脉"), ("杀伐", "转换", "买命"),
        ("杀伐", "转换", "冲击"), ("聚能", "转换", "燃命"), ("聚能", "转换", "折年"),
        ("召唤", "转换", "呼唤"), ("再生", "转换", "疯长"), ("再生", "转换", "自愈"),
        ("再生", "转换", "慈悲"),
        # 曲解
        ("杀伐", "曲解", "破碎"), ("再生", "曲解", "脆弱"), ("弱化", "曲解", "全力"),
        ("必中", "曲解", "篡改"), ("飞行", "曲解", "压迫"), ("点金", "曲解", "假钞"),
        ("烁金", "曲解", "典当"), ("增殖", "曲解", "坏死"), ("饥饿", "曲解", "扭曲"),
        ("合体", "曲解", "化尸"), ("招魂", "曲解", "借尸"), ("凋零", "曲解", "立冢"),
        ("血契", "曲解", "怜悯"), ("共罪", "曲解", "索取"), ("不死", "曲解", "初拥"),
        ("永生", "曲解", "逆血"), ("淬火", "曲解", "锈蚀"), ("炽热", "曲解", "百炼"),
        ("锻造", "曲解", "回炉"), ("熔化", "曲解", "重铸"), ("回响", "曲解", "流动"),
        ("遗忘", "曲解", "波及"), ("大梦", "曲解", "冰冻"), ("沉溺", "曲解", "涌潮"),
        ("出土", "曲解", "原初"), ("感染", "曲解", "唯一"), ("净化", "曲解", "催化"),
        ("病变", "曲解", "重演"), ("化力", "曲解", "庇护"), ("阴阳", "曲解", "杀伐"),
        ("传送", "曲解", "穿梭"),
        # 五行（R6）：阴阳经转换新增五条边，发动者指定行
        ("阴阳", "转换", "金行"), ("阴阳", "转换", "木行"), ("阴阳", "转换", "水行"),
        ("阴阳", "转换", "火行"), ("阴阳", "转换", "土行"),
    ]

    # 兼容旧查询入口：全部自由链边归入单一分组「自由链」。
    CLOSED_LOOPS = {"自由链": FREE_EDGES}

    @classmethod
    def tetrahedra_of_region(cls, region: str) -> dict[str, list]:
        """[兼容] 区域自由链边集（旧分组已取消，整区归入单一自由链分组）。"""
        edges = cls.edges_of_region(region)
        return {f"自由链·{region}": edges} if edges else {}

    @classmethod
    def edges_of_region(cls, region: str) -> list:
        """两端同属该区域专属池的自由链边；「通用」取两端均非副本专属的边。"""
        from .gamedata import REGION_EXCLUSIVE_DAOWEN

        owner: dict = {}
        for reg, pool in REGION_EXCLUSIVE_DAOWEN.items():
            for n in pool:
                owner.setdefault(n, reg)

        def _region_of(name: str) -> str:
            return owner.get(name, "通用")

        return [e for e in cls.FREE_EDGES
                if _region_of(e[0]) == region and _region_of(e[2]) == region]

    @classmethod
    def nodes_of_region(cls, region: str) -> list[str]:
        """该区域自由链边涉及的节点（去重、按边表出场序）。"""
        out: list[str] = []
        for src, _rtype, dst in cls.edges_of_region(region):
            for name in (src, dst):
                if name not in out:
                    out.append(name)
        return out

    @classmethod
    def tetrahedron_of(cls, daowen_name: str) -> str:
        """[兼容] 在自由链中返回「自由链」，不在任何边上返回空串。"""
        for src, _rtype, dst in cls.FREE_EDGES:
            if daowen_name in (src, dst):
                return "自由链"
        return ""

    @classmethod
    def find_transformations(cls, source_daowen: str, resonance_type: str) -> list[dict]:
        """
        双向查找残韵变化结果（路径双向）
        source_daowen: 源道纹名
        resonance_type: 残韵类型（转换/反转/曲解）
        返回：[{resonance_type, target_daowen, direction, loop}, ...]

        每条登记边 (src, 类型, dst) 正反两向都可用：正向 src→dst、反向 dst→src，
        支付：同种残韵、同样一次。同一个源道纹在同一个残韵类型上可能通向**两个**
        相邻节点（例：【杀伐】的【反转】同时通向【再生】与【破碎】），此时
        `find_transformation` 不替调用方挑，必须由发动者显式指定走哪一条。
        """
        seen: set = set()
        out: list[dict] = []
        for loop_name, edges in cls.CLOSED_LOOPS.items():
            for src, rtype, dst in edges:
                if rtype != resonance_type:
                    continue
                if src == source_daowen:
                    direction, other = "正向", display_resonance_node(dst)
                elif dst == source_daowen:
                    direction, other = "反向", display_resonance_node(src)
                else:
                    continue
                if other in seen:
                    continue
                seen.add(other)
                item = {
                    "resonance_type": rtype,
                    "target_daowen": other,
                    "direction": direction,
                    "loop": loop_name,
                }
                if is_reserved_slot(other):
                    # 空占位符：结构上保留这一格，但标记出来，调用方不得把它当可获得的道纹。
                    item["reserved"] = True
                out.append(item)
        return out

    @classmethod
    def find_transformation(cls, source_daowen: str, resonance_type: str,
                            target_daowen: str = "") -> Optional[str]:
        """
        单值查找残韵变化结果
        target_daowen: 歧义时指定要走向哪个相邻节点（正向或反向皆可）
        返回：变化后的道纹名；路径不存在、或歧义而未指定时返回 None
        """
        candidates = cls.find_transformations(source_daowen, resonance_type)
        if not candidates:
            return None
        if target_daowen:
            for cand in candidates:
                if cand["target_daowen"] == target_daowen:
                    return target_daowen
            return None
        if len(candidates) > 1:
            return None      # 歧义：不替调用方取第一项，须显式指定
        return candidates[0]["target_daowen"]

    @classmethod
    def is_ambiguous_path(cls, source_daowen: str, resonance_type: str) -> bool:
        """该（源道纹, 残韵类型）是否通向两个相邻节点，需要发动者显式选择。"""
        return len(cls.find_transformations(source_daowen, resonance_type)) > 1

    @classmethod
    def get_available_resonance(cls, source_daowen: str) -> list[dict]:
        """获取某个道纹可用的残韵变化（双向：正向在前，反向在后）"""
        forward: list[dict] = []
        backward: list[dict] = []
        for loop_name, edges in cls.CLOSED_LOOPS.items():
            for src, rtype, dst in edges:
                if src == source_daowen:
                    forward.append({
                        "resonance_type": rtype,
                        "target_daowen": display_resonance_node(dst),
                        "direction": "正向",
                        "loop": loop_name,
                    })
                elif dst == source_daowen:
                    backward.append({
                        "resonance_type": rtype,
                        "target_daowen": display_resonance_node(src),
                        "direction": "反向",
                        "loop": loop_name,
                    })
        out: list[dict] = []
        seen: set = set()
        for item in forward + backward:
            key = (item["resonance_type"], item["target_daowen"])
            if key in seen:
                continue
            seen.add(key)
            if is_reserved_slot(item["target_daowen"]):
                item["reserved"] = True
            out.append(item)
        return out

    @classmethod
    def apply_resonance(
        cls,
        source_daowen: str,
        resonance_type: str,
        caster_has_daowen: bool,
        target_has_daowen: bool,
        resonance_stock=None,
        target_daowen: str = ""
    ) -> dict:
        """
        应用残韵变化（路径合法性与边查询；持有者分支由发动入口按下列规则结算）：
        自用保留母本、永久获得新道纹；他人永久替换、施法者同时永久获得新道纹。
        通过残韵获得的道纹X值按自由规则自选；路径双向同类型、同消耗残韵核心耐久1。
        `caster_has_daowen` 在发动入口表示持有者即施法者（自用），据此标注分支。
        """
        # 检查路径是否存在（双向展开）
        candidates = cls.find_transformations(source_daowen, resonance_type)
        if not candidates:
            return {
                "success": False,
                "error": f"道纹'{source_daowen}'不存在'{resonance_type}'路径"
            }

        # 空占位符：这一格在闭环上留着，但**不能获得**。
        # 走到它 = 无事发生：不支付：残韵、不改写牌面、不授予施法者。
        # 放在这里（而不是 find 层）拦，是为了让闭环结构仍可被验证（环长、入度/出度、
        # roundtrip 可达性都得照常成立），只有真正发动时才拒绝。
        if target_daowen:
            if is_reserved_slot(target_daowen):
                if target_daowen == RELICIZED_SLOT:
                    detail = "是道纹遗物化后保留的闭环占位符，不是可获得的道纹"
                else:
                    detail = "是闭环上的空占位符，尚未补入道纹，无法获得"
                return {
                    "success": False,
                    "error": f"'{target_daowen}'{detail}",
                    "reserved": True,
                }
        else:
            real = [c for c in candidates if not c.get("reserved")]
            placeholders = [c["target_daowen"] for c in candidates if c.get("reserved")]
            if not real and placeholders:
                if RELICIZED_SLOT in placeholders:
                    detail = f"仅通向遗物化道纹占位符{RELICIZED_SLOT}，不可获得"
                else:
                    detail = "仅通向闭环空占位符（待补），尚未补入道纹，无法获得"
                return {
                    "success": False,
                    "error": f"道纹'{source_daowen}'的'{resonance_type}'路径{detail}",
                    "reserved": True,
                }

        names = "／".join(cand["target_daowen"] for cand in candidates)
        if target_daowen:
            chosen = next((c for c in candidates if c["target_daowen"] == target_daowen), None)
            if chosen is None:
                return {
                    "success": False,
                    "error": (f"道纹'{source_daowen}'的'{resonance_type}'路径不通向"
                              f"'{target_daowen}'（可选：{names}）")
                }
        elif len(candidates) > 1:
            return {
                "success": False,
                "error": (f"道纹'{source_daowen}'的'{resonance_type}'通向两个相邻节点"
                          f"（{names}），须显式指定 target_daowen"),
                "ambiguous": True,
                "candidates": [c["target_daowen"] for c in candidates],
            }
        else:
            chosen = candidates[0]

        # 闭环草案节点、种族专属与血族专属都不能通过普通残韵越过获取门禁。
        target_name = chosen["target_daowen"]
        if target_name in UNIMPLEMENTED_DAOWEN:
            owner = UNIMPLEMENTED_DAOWEN[target_name]
            return {
                "success": False,
                "error": f"道纹【{target_name}】属于{owner}草案，尚未接入运行时，不能通过残韵获得",
                "unimplemented": True,
            }
        race_owner = next((race for race, pool in RACE_EXCLUSIVE_DAOWEN.items()
                           if target_name in pool), None)
        if race_owner is not None:
            return {
                "success": False,
                "error": f"道纹【{target_name}】是{race_owner}专属道纹，只能通过{race_owner}专属机制获得，不能通过残韵获得",
                "exclusive": True,
            }
        if target_name in BLOODLINE_EXCLUSIVE_DAOWEN:
            return {
                "success": False,
                "error": f"道纹【{target_name}】是血族专属道纹，只能通过血族专属机制获得，不能通过残韵获得",
                "exclusive": True,
            }

        # 检查残韵核心耐久。三种残韵合并后统一消耗核心耐久；兼容旧调用传入
        # 类型→数量 dict（此时按该类型键取值）。
        if resonance_stock is not None:
            available = (resonance_stock.get(resonance_type, 0)
                         if isinstance(resonance_stock, dict) else resonance_stock)
            if available <= 0:
                return {
                    "success": False,
                    "error": f"没有可用的残韵核心耐久（当前：{resonance_stock}）"
                }

        target = chosen["target_daowen"]
        return {
            "success": True,
            "source": source_daowen,
            "resonance_type": resonance_type,
            "target": target,
            "direction": chosen["direction"],
            "self_use": bool(caster_has_daowen),
            "permanent_change": not bool(caster_has_daowen),
            "caster_gets_daowen": True,
            "summary": f"【{resonance_type}】{source_daowen} → {target}",
        }


# 初始化注册
DaoWenEngine.register_all()
