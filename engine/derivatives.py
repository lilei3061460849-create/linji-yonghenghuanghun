"""普通后天道纹（原衍生池 10 牌）的单途径汇率与计算接口，以及自定义衍生索引。

2026-12-21 用户裁定：连击、虚耗、断脉、买命、冲击、呼唤、燃命、折年、疯长、自愈
这 10 张牌改为**普通后天道纹**（不再属于衍生类别）：
- 存放在角色的 ``dao_wen`` 中、各占 1 张死者之页；
- 通过普通 ``use_daowen`` 按原有费用与原有效果发动；
- 不再进入静态衍生发现池（``pool_of`` 只列自定义衍生）；
- 具体后天获取途径／双向关系网边集按用户后续给出的边表原话接入（不自行补位）。

本模块保留这 10 张牌的 ``DerivativeSpec`` 与 ``calculation``／``calculator_for``
公式实现，作为唯一计算事实源供 ``DaoWenEngine`` 注册与呼唤造物结算复用。
同时，自定义资源系统（``custom_resources.py``）动态声明的衍生道纹仍登记在
``_CUSTOM_DERIVATIVE_PARENTS`` 中——``is_derivative(name)`` **只**对这些动态
自定义衍生返回 True。
"""
from __future__ import annotations

from dataclasses import dataclass

from .enums import CostType
from .daowen_contracts import DaoWenContract


# 一次衍生发现／刷新的代价（局内 0 出手行动，按《规则正文》原文口径）。
# 2026-12-21 用户裁定：三种残韵合并为【残韵核心】，衍生的【转换】×1 改为核心耐久1，
# 血限2 改为属性点2；刷新同样改为属性点2。
DERIVE_CORE_COST = 1         # 残韵核心耐久
DERIVE_ATTRIBUTE_COST = 2    # 属性点
REFRESH_ATTRIBUTE_COST = 2   # 刷新选项的属性点
DISCOVERY_OPTION_COUNT = 3  # 发现＝从随机抽取的 3 个未持有选项中选择 1 个


@dataclass(frozen=True)
class DerivativeSpec:
    """一条衍生道纹：母本、唯一支付途径、汇率、以及它置换出的同域效果。"""

    name: str
    parent: str
    cost_kind: str          # 生命／法限／血限／速度／属性点／攻击力
    rate: int               # 代价 = rate × X
    effect_kind: str        # multi_hit / damage / ignore_shield / life_loss /
    cost_text: str          # 条文「支付：…」的原样短句（X 保留字面）
    effect_text: str        # 条文效果句（X 保留字面）
    note: str = ""          # 汇率裁定理由（只进注释/索引，不进结算）
    effect_rate: int = 0    # 效果量 = effect_rate × X；0 表示按种类取默认（见 _DEFAULT_EFFECT_RATE）
    # 是否进入母本的「衍生发现」池（局内 0 出手【衍生】行动的候选）。
    discoverable: bool = True

    def effect_amount(self, x: int) -> int:
        """这条衍生道纹在 X 下的效果量（段数／伤害／法力／回复同理）。"""
        rate = self.effect_rate or _DEFAULT_EFFECT_RATE[self.effect_kind]
        return rate * x


# 各效果种类的默认每 X 效果量（没写 effect_rate 时用它）。
_DEFAULT_EFFECT_RATE = {
    "multi_hit": 5,          # 5X 段
    "damage": 5,             # 5X 点
    "ignore_shield": 5,      # 5X 点
    "life_loss": 5,          # 5X 点
    "others_life_loss": 5,   # 5X 点
    "summon": 1,
    "mana_gain": 1,          # X 点法力
    "heal": 4,               # 4X 点回复
    "growth_heal": 8,        # 8X 点回复，且计入累计治疗量时按双倍
    "self_heal": 6,          # 6X 点自身回复
}


# ---- 杀伐衍生：效果同在「让目标失去生命」这一法则领域内，形态各不相同 ----
# （第二轮）：
#   ① 取消假属性点途径，属性点途径只留一条，名为【买命】；
#   ② 原「法力通道」改成【法限】——法力本身已经是母本【杀伐】的支付途径，
#      衍生再收法力就等于照抄母本；
#   ③ 只保留一条多段低伤（【连击】），其余改伤害表现：
#      单段／无视格挡／直接失去生命／除目标外全体。
_SHAFA_MULTI_HIT = "选择[目标]5X次，每次对其造成1点伤害。"
_SHAFA_DAMAGE = "对[目标]造成12X点伤害。"
_SHAFA_PIERCE = "对[目标]造成5X点伤害，无视格挡。"
_SHAFA_LIFE_LOSS = "使[目标]直接失去5X点生命。"
_SHAFA_OTHERS = "除[目标]外，所有角色失去5X点生命。"

# ---- 聚能衍生：沿用已确认的固定收益与各自支付途径 ----
# 生命4X、血限2X、速度X 三条沿用原倍率：生命 4X 支付换 1X 法力保持燃命固定汇率（再生母本现为 X²，X=4 时收支相抵），
# 速度 k=1 是「卖速买速」不永动的硬约束，均不可抬汇率。
_JUNENG_GAIN = "你获得X点法力。"
_JUNENG_GAIN_2X = "你获得2X点法力。"

# ---- 再生衍生：母本只留【法力X】一条途径 ----
_ZAISHENG_HEAL = "为[目标]回复X²点生命。"


# （第三轮）：**汇率一律压成最简整数比**。
# 「连击 10:5」要写成「2:1」——比率不变，但发动门槛低、X 值自由。
# 同一条规则套到衍生道纹：可约分的倍率写成最简比。
# 已裁定移除的衍生关系不再列入下方规格表。
DERIVATIVE_SPECS: tuple[DerivativeSpec, ...] = (
    # 杀伐：效果同在「让目标失去生命」这一法则领域内，形态各不相同。
    DerivativeSpec("连击", "杀伐", "生命", 2, "multi_hit",
                   "支付：生命2X", "选择[目标]X次，每次对其造成1点伤害。",
                   "杀伐池里唯一的低伤多段：单次 1 点，格挡按段结算。"
                   "费率 2生命:1伤害，写成最简比（原 10:5）。", 1),
    DerivativeSpec("虚耗", "杀伐", "法限", 1, "damage",
                   "支付：法限X", _SHAFA_DAMAGE,
                   "原「法力通道」改收法限：法力已是母本杀伐的途径。"
                   "法限库存极薄（初始 3），所以 1 点法限换 12 点伤害（1:12 已是最简比）。", 12),
    DerivativeSpec("断脉", "杀伐", "血限", 1, "ignore_shield",
                   "支付：血限X", "对[目标]造成X点伤害，无视格挡。",
                   "单段伤害但无视格挡：换形态不换总量。费率 1:1（原 5:5）。", 1),
    DerivativeSpec("买命", "杀伐", "属性点", 1, "life_loss",
                   "支付：属性点X", "使[目标]直接失去X点生命。",
                   "属性点是全池唯一的局外资源；直接失去生命不吃格挡。费率 1:1（原 5:5）。", 1),
    DerivativeSpec("冲击", "杀伐", "法力", 1, "others_life_loss",
                   "支付：法力X", _SHAFA_OTHERS,
                   "代价是法力X（不是速度）。除目标外所有角色失去生命；"
                   "把[目标]选成自己就是「敌方与友方全体失血、你不失血」。", 5),
    DerivativeSpec("呼唤", "召唤", "法力", 1, "summon", "支付：法力X", "创造 X 个1/6造物为你而战。",
                   "每个造物法限1、血限6，X决定数量。"),
    # 聚能：基础收益由支付2X次出手取得；衍生收益保持固定倍率。
    DerivativeSpec("燃命", "聚能", "生命", 4, "mana_gain",
                   "支付：生命4X", _JUNENG_GAIN,
                   "生命通道：生命4X换X法力（4:1 最简比）固定不抬；母本再生现为 X²，X=4 时与再生4的法力/生命收支相抵。"),
    DerivativeSpec("折年", "聚能", "血限", 1, "mana_gain",
                   "支付：血限X", _JUNENG_GAIN,
                   "血限通道：费率 1:1（原 2:2 约成最简比，效率不变，门槛减半）。"),
    # 再生：母本只留【法力X】一条途径。
    DerivativeSpec("疯长", "再生", "法限", 1, "growth_heal",
                   "支付：法限X", "为[目标]回复8X点生命；这一发计入本场累计治疗量时按双倍记。",
                   "固定线性产出 8X（母本再生为 X²），代价是同样的回复量按双倍压进【癌变】线——"
                   "**疯长是真的疯长**，回得猛、也更快把自己推到癌变。收法限：法限是极稀缺刻度。", 8),
    DerivativeSpec("自愈", "再生", "血限", 1, "self_heal",
                   "支付：血限X", "你回复6X点生命。",
                   "只能治自己（适用面受限），换取固定 6X 线性回复；母本再生为 X²，此处以血限X支付。", 6),
)

BY_NAME: dict[str, DerivativeSpec] = {spec.name: spec for spec in DERIVATIVE_SPECS}
# 原衍生池的 10 张普通后天牌名集合（不是衍生分类；供注册与文档引用）。
DERIVED_DAOWEN: frozenset[str] = frozenset(BY_NAME)
# 历史规格表中的母本参考名（仅作原 10 牌费用/领域资料参考，不代表它们是衍生类别或衍生池母本）。
DERIVATIVE_PARENTS: tuple[str, ...] = tuple(dict.fromkeys(spec.parent for spec in DERIVATIVE_SPECS))

# 运行期自定义衍生道纹：名称 → 所选非衍生母本。声明由 custom_resources 管理，
# 此处只维护衍生身份索引，避免把动态资源写进静态事实源。
_CUSTOM_DERIVATIVE_PARENTS: dict[str, str] = {}


def register_custom_derivative(name: str, parent: str) -> None:
    if not isinstance(name, str) or not name:
        raise ValueError("自定义衍生道纹名称不能为空")
    if not isinstance(parent, str) or not parent or is_derivative(parent):
        raise ValueError(f"自定义衍生道纹母本必须是非衍生道纹：{parent!r}")
    _CUSTOM_DERIVATIVE_PARENTS[name] = parent


def unregister_custom_derivative(name: str) -> None:
    _CUSTOM_DERIVATIVE_PARENTS.pop(name, None)

# 旧名字 → 现名（只用于读档/授予/怪物面板的读入边界，不用于发动提交）。
# 2026-11-09 第二轮改名：连珠→虚耗（并改收法限）、血伐→断脉、碎伐／伪伐→买命、
# 燃血→燃命、折寿→折年；疾贷/搏命已按后续裁定删除，不再映射为可发动道纹。
# 竭伐（枯竭通道）与伪伐（假属性点通道）两条途径被用户取消，旧档按
# 「最接近的现役条目」落地：竭伐→连击、伪伐→买命。
DERIVATIVE_ALIASES: dict[str, str] = {
    "分裂": "呼唤",
    "连珠": "虚耗",
    "血伐": "断脉",
    "竭伐": "连击",
    "碎伐": "买命",
    "伪伐": "买命",
    "燃血": "燃命",
    "折寿": "折年",
}


def is_derivative(name: str) -> bool:
    """是否属于「衍生」类别：只认运行期动态注册的自定义衍生，原 10 牌是普通后天。"""
    return name in _CUSTOM_DERIVATIVE_PARENTS


def parent_of(name: str) -> str | None:
    """衍生类别道纹所属母本（只认动态自定义衍生；原 10 牌是普通后天，返回 None）。"""
    return _CUSTOM_DERIVATIVE_PARENTS.get(name)


def pool_of(parent: str) -> tuple[str, ...]:
    """自定义衍生池（原静态 10 牌已是普通后天，不在任何静态衍生发现池）。"""
    return tuple(sorted(name for name, base in _CUSTOM_DERIVATIVE_PARENTS.items()
                        if base == parent))


def all_derivatives_of(parent: str) -> tuple[str, ...]:
    """该母本名下的自定义衍生道纹（原静态 10 牌已退出衍生类别）。"""
    return tuple(sorted(name for name, base in _CUSTOM_DERIVATIVE_PARENTS.items()
                        if base == parent))


def known_parents() -> tuple[str, ...]:
    """当前拥有自定义衍生池的母本列表（供局内衍生行动列出可选母本）。"""
    return tuple(sorted(set(_CUSTOM_DERIVATIVE_PARENTS.values())))


def spec_of(name: str) -> DerivativeSpec:
    try:
        return BY_NAME[name]
    except KeyError:
        raise KeyError(f"未登记衍生道纹: {name}") from None


# ---- 计算层：所有衍生道纹都只是「母本同域效果 + 一条固定支付途径」 ----

_COST_FIELDS = {
    "生命": (CostType.BLEED.value, "cost_hp"),
    "法力": (CostType.MANA.value, "cost"),
    "法限": (CostType.SHRINK.value, "cost_mana_cap"),
    "血限": (CostType.AGING.value, "cost_blood_limit"),
    "枯竭": (CostType.EXHAUST.value, "cost_mana_limit"),
    # 【买命】走通用【属性点】代价口径（假属性点优先、真属性点补足），不再像旧【碎伐】
    # 那样只认真属性点、也不再保留单独的假属性点途径。
    "属性点": ("属性点", "cost_attribute_points"),
    "假属性点": ("属性点", "cost_fake_attribute_points"),
    "攻击力": ("攻击力", "cost_attack"),
    "出手": (CostType.COOLDOWN.value, "action_cost"),
}

# 效果形态 → calc 键。每种形态都给引擎一份**唯一**的伤害表达，不能靠名字硬编码：
#   multi_hit       多段低伤（5X 次各 1 点）
#   damage          单段伤害
#   ignore_shield   单段伤害、无视格挡（走 damage_type="无视格挡"）
#   life_loss       直接失去生命（不吃格挡，走 target_life_loss）
#   others_life_loss  除目标外所有角色失去生命（群体，含自己与友方）
#   mana_gain / heal  同母本同域收益
_EFFECT_FIELDS = {
    "summon": "summon_creations",
    "multi_hit": "hits",
    "damage": "target_damage",
    "ignore_shield": "target_damage",
    "life_loss": "target_life_loss",
    "others_life_loss": "others_life_loss",
    "mana_gain": "mana_gain",
    "heal": "target_heal",
    "growth_heal": "target_heal",
    "self_heal": "target_heal",
}

# 衍生内容的结算类别也是显式声明，不根据函数签名或名称猜测。新增效果形態
# 必须同时补这一张表，否则注册时会被 DaoWenContract 的必填校验拒绝。
DERIVATIVE_SETTLEMENT_CATEGORIES = {
    "summon": "无",
    "multi_hit": "伤害",
    "damage": "伤害",
    "ignore_shield": "伤害",
    "life_loss": "直接失血",
    "others_life_loss": "直接失血",
    "mana_gain": "无",
    "heal": "回血",
    "growth_heal": "回血",
    "self_heal": "回血",
}


def calculation(name: str, x: int, target=None) -> dict:
    """生成一条衍生道纹的标准 calc（与 DaoWenEngine 其它条目同形）。"""
    spec = spec_of(name)
    if spec.effect_kind == "summon":
        if type(x) is not int or x < 0:
            raise ValueError(f"{name}X必须是非负整数")
        calc = {
            "dao_wen": name, "x": x,
            "summon_creations": spec.effect_amount(x),
            "creation_mana_limit": 1, "creation_blood_limit": 6,
            "summary": spec.effect_text.replace("X", str(x)),
        }
        if spec.cost_kind:
            # Q04：呼唤按条文「支付：法力X」结算（与正文:300一致）。
            cost_type, cost_key = _COST_FIELDS[spec.cost_kind]
            calc["cost_type"] = cost_type
            calc[cost_key] = spec.rate * x
            calc["summary"] = (f"{spec.cost_text.replace('X', str(x))}。"
                               f"{calc['summary']}")
        return calc
    cost_type, cost_key = _COST_FIELDS[spec.cost_kind]
    amount = spec.rate * x
    target_name = target.name if target is not None else "未选定目标"
    calc: dict = {
        "dao_wen": name,
        "x": x,
        "cost_type": cost_type,
        cost_key: amount,
    }
    kind = spec.effect_kind
    assert kind in _EFFECT_FIELDS, f"衍生道纹{name}的效果种类非法：{kind}"
    if kind == "multi_hit":
        hits = spec.effect_amount(x)
        calc["hits"] = hits
        calc["damage_per_hit"] = 1
        calc["total_damage"] = hits
        effect = f"选择{target_name}{hits}次，每次造成1点伤害"
    elif kind == "damage":
        calc["target_damage"] = spec.effect_amount(x)
        effect = f"对{target_name}造成{spec.effect_amount(x)}点伤害"
    elif kind == "ignore_shield":
        calc["target_damage"] = spec.effect_amount(x)
        # 引擎按 damage_type 判定格挡：这一条走「无视格挡」，规则正文同步写明。
        calc["ignore_shield"] = True
        effect = f"对{target_name}造成{spec.effect_amount(x)}点伤害（无视格挡）"
    elif kind == "life_loss":
        calc["target_life_loss"] = spec.effect_amount(x)
        effect = f"使{target_name}直接失去{spec.effect_amount(x)}点生命"
    elif kind == "others_life_loss":
        calc["others_life_loss"] = spec.effect_amount(x)
        effect = f"除{target_name}外，所有角色失去{spec.effect_amount(x)}点生命"
    elif kind == "mana_gain":
        calc["mana_gain"] = spec.effect_amount(x)
        effect = f"获得{spec.effect_amount(x)}点法力"
    elif spec.effect_kind == "heal":
        calc["target_heal"] = spec.effect_amount(x)
        effect = f"为{target_name}回复{spec.effect_amount(x)}点生命"
    elif spec.effect_kind == "growth_heal":
        calc["target_heal"] = spec.effect_amount(x)
        # 实际回血照常，只有**记账**翻倍：累计治疗量翻倍会更快撞上【癌变】线。
        calc["heal_count_multiplier"] = 2
        effect = (f"为{target_name}回复{spec.effect_amount(x)}点生命"
                  f"（计入累计治疗量时按双倍记）")
    elif spec.effect_kind == "self_heal":
        calc["target_heal"] = spec.effect_amount(x)
        calc["self_target_only"] = True
        effect = f"你回复{spec.effect_amount(x)}点生命"
    else:  # pragma: no cover - 事实源自检兜底
        raise ValueError(f"衍生道纹{name}的效果种类非法：{spec.effect_kind}")
    # 摘要里写的是**实际金额**，不是把字面 "X" 替换成 X 值：
    # 「法力4X」在 X=7 时应为「法力28」，若用 str.replace 会得到「法力47」。
    if spec.cost_kind == "出手":
        calc["summary"] = f"支付{amount}次出手，{effect}"
    else:
        cost_label = "本回合攻击力" if spec.cost_kind == "攻击力" else spec.cost_kind
        calc["summary"] = f"支付：{cost_label}{amount}，{effect}"
    return calc


def docstring_of(name: str) -> str:
    """供 `全道纹索引` 生成器解析的单行条文（格式与其它 calculate_* 一致）。"""
    spec = spec_of(name)
    if not spec.cost_text:
        return f"{name} X：{spec.effect_text}"
    return f"{name}X：{spec.cost_text}。{spec.effect_text}"


def calculator_for(name: str):
    """返回一个带正确签名/docstring 的计算函数，供 DaoWenEngine 注册。

    【自身】类衍生（产法力）没有 target 形参：这里用 ``__signature__`` 把
    对外可见的签名收成 ``(x)``，既让生成器标「自身」，又避免 mypy 对同一
    函数名在两个分支里定义不同签名的报错。
    """
    import inspect

    spec = spec_of(name)

    def calc(x: int, target=None) -> dict:
        return calculation(name, x, target=target)

    calc.__name__ = f"calculate_{name}"
    calc.__doc__ = docstring_of(name)
    self_contained = spec.effect_kind in ("mana_gain", "self_heal", "summon")
    calc.__daowen_contract__ = DaoWenContract(
        category=DERIVATIVE_SETTLEMENT_CATEGORIES.get(spec.effect_kind),
        requires_target=not self_contained,
        inputs=() if self_contained else ("target",),
    )
    if self_contained:
        setattr(calc, "__signature__", inspect.Signature([
            inspect.Parameter("x", inspect.Parameter.POSITIONAL_OR_KEYWORD,
                              annotation=int),
        ]))
    return calc


def validate() -> None:
    """事实源自检：名字二字、母本非衍生、途径唯一、池内不重名。"""
    assert len(DERIVATIVE_SPECS) == len(BY_NAME), "衍生道纹重名"
    for spec in DERIVATIVE_SPECS:
        assert len(spec.name) == 2, f"衍生道纹名必须二字：{spec.name}"
        if spec.cost_kind:
            assert spec.cost_kind in _COST_FIELDS and spec.rate >= 1, f"非法支付途径：{spec.name}"
        else:
            assert spec.rate == 0 and not spec.cost_text and spec.effect_kind == "summon"
        assert spec.effect_kind in _EFFECT_FIELDS, f"非法效果形态：{spec.name}"
        assert not is_derivative(spec.parent), f"母本不得是衍生道纹：{spec.parent}"
        # 母本与衍生必须同域：杀伐域只产出「失去生命」，聚能域只产法力，再生域只回复，
        domain = {"summon": "召唤", "multi_hit": "杀伐", "damage": "杀伐", "ignore_shield": "杀伐",
                  "life_loss": "杀伐", "others_life_loss": "杀伐",
                  "mana_gain": "聚能", "heal": "再生",
                  "growth_heal": "再生", "self_heal": "再生",
                  }[spec.effect_kind]
        assert domain == spec.parent, f"{spec.name}的效果越过母本法则领域：{domain}≠{spec.parent}"
    # 旧名一个都不能还留在现役表里，否则改名等于没改。
    for legacy, current in DERIVATIVE_ALIASES.items():
        assert legacy not in BY_NAME, f"旧名仍在现役表：{legacy}"
        assert current in BY_NAME, f"旧名映射到不存在的道纹：{legacy}→{current}"


validate()
