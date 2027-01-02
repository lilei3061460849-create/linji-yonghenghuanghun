"""生产运行时仍需共享的最小规则集合。

怪物面板、遗物与法术不在这里重复维护：它们分别从副本文档、物品正文和
死者之书读取，或由对应运行时注册表提供。
"""

REGION_EXCLUSIVE_DAOWEN = {
# ·节点组大改：
#   扭曲都市 += 【饥饿】【扭曲】；沉沦海 += 【涌潮】；荒疫古城 -= 【篡改】（移入通用）。
#   遗物化占位（畸变/退化/缄默/冥气/加害/龙鳞/逆鳞/伤痕/裂变/背负）不再占闭环格。
# 2026-12-10 用户裁定：扭曲都市与罪孽都市各保留既定空位，不补替代节点。
# 其空位不补替代道纹，等待用户裁定重排。
"扭曲都市": {"变形", "增殖", "坏死", "饥饿", "扭曲"},
"罪孽都市": {"点金", "烁金", "假钞", "交易", "豪夺", "典当"},
    # 龙心谷一组、二组节点全部实装（炽热/熔化/锻造 由草案升运行时）。
    # 龙心谷/乱葬岗/荒疫古城各补第二组，四副本均满 8 纹。
    "龙心谷": {"锻造", "熔化", "炽热", "淬火", "百炼", "锈蚀", "重铸", "回炉"},
    "乱葬岗": { "凋零", "勾魂", "招魂", "合体", "化尸", "立冢", "借尸"},
    "沉沦海": {"流动", "波及", "遗忘", "冰冻", "大梦", "沉溺", "回响", "涌潮"},
    # 2026-11-08：感染/重演/原初转正并新增病变，荒疫满 8 纹。【篡改】已移入通用。
    "荒疫古城": {"唯一", "净化", "出土", "催化", "感染", "重演", "原初", "病变"},
}

# 种族专属道纹：不计入任何副本专属学习池；怪物面板既有配置不受分类影响，普通残韵不能授予。
RACE_EXCLUSIVE_DAOWEN = {
    "鲛族": {"唤潮", "蜃景"},
}

# 血族专属道纹集合当前为空；原【消灾】已转换为消耗品【逆命筹】。
BLOODLINE_EXCLUSIVE_DAOWEN = frozenset()

# 怪物出厂自带的原始道纹（配置集合，不是道纹分类、不是学习门禁，
# 也**不携带任何专用代价倍率**：代价一律取自各道纹自己的条文）。
MONSTER_MUTATION_COST_DAOWEN = {"全力", "必中", "飞行"}
# 旧代码/测试兼容别名：不再用于归属分类。
ORIGINAL_MONSTER_DAOWEN = MONSTER_MUTATION_COST_DAOWEN
# 【全速】2026-12-07 改名为【破碎】（效果改为伤害复制），集合随之换名。
MONSTER_TRANSFORM_DAOWEN = {"弱化", "强化", "破碎", "压迫"}
MONSTER_DAOWEN = MONSTER_MUTATION_COST_DAOWEN | MONSTER_TRANSFORM_DAOWEN


# 副本阶级（道纹递增机制已于 废止；阶级仍用于出怪公式上界等）
REGION_TIERS = {
    "罪孽都市": 1, "扭曲都市": 1, "龙心谷": 1,
    "乱葬岗": 2, "永夜庭": 2, "沉沦海": 2,
    "荒疫古城": 3,
    "巴别塔": 4,
}


# 通用一组 + 通用二组 的后天节点（现用于标识通用节点组成员；开局 3 选 1 已于
# 2026-12-21 取消，玩家开局不再从这里抽初始道纹）。改名后【封印】为【穿梭】。
SHAFA_LOOP_DAOWEN = (
    "杀伐", "再生", "破碎", "脆弱",
    "操纵", "束缚", "迟滞", "穿梭",
)

# 2026-12-24 最终版规格：先天 6（聚能、召唤、阴阳、传送、明灭、看破）来路＝出生配置
# （阴阳＋其余 5 随机 1，玩家）/绝境觉醒（DM裁定）/残韵反向；先天一律不占死者之页。
# 【铸盾】为普通后天道纹（原【格挡】道纹改名，状态名仍为格挡）；【化力】【庇护】为普通后天。
INNATE_DAOWEN = ("聚能", "召唤", "阴阳", "传送", "明灭", "看破")
# 出生自带道纹：所有角色（含怪物、造物）构造时仅自带【阴阳】；先天全员不占页。
BIRTH_DAOWEN = ("阴阳",)
# 原衍生池 9 张牌（第2批§5 删【虚耗】后后天池 10→9）：2026-12-21 起不再是衍生类别，而是普通后天道纹，各占 1 张死者之页，
# 经 use_daowen 按原费用原效果发动。它们不在局外【学习】与【典当】发现池内。
FORMER_DERIVATIVE_DAOWEN = (
    "连击", "断脉", "买命", "冲击",
    "呼唤", "燃命", "折年", "疯长", "自愈",
)
# 化力、庇护为普通后天；铸盾为普通后天（原格挡道纹改名）——同样不在【典当】原有发现池内。
WUXING_DAOWEN = ("金行", "木行", "水行", "火行", "土行")
NON_DIANDANG_EXTRA_DAOWEN = ("化力", "庇护", "铸盾", "慈悲") + WUXING_DAOWEN
# 2026-12-09 用户裁定：删除【太极】（攻击行动随之退出）。原后天武学/攻击入口集合保留为空，
# 只为旧调用方的集合语义（成员判断）不变；不得再登记新的攻击行动道纹。
MARTIAL_DAOWEN: tuple = ()


def non_page_daowen() -> frozenset:
    """不占死者之页的道纹集合（全部 6 先天）。

    2026-12-24 最终版规格：先天道纹一律不占页；后天道纹与遗物各占 1 页。
    """
    return frozenset(INNATE_DAOWEN) | frozenset(MARTIAL_DAOWEN)


# 经局外【学习】获得的非出生先天牌展示元数据（实际发动仍走 DaoWenEngine 计算器）。
INNATE_LEARNED_CARD_META = {
    "聚能": ("出手", "2X", "获得等同你20X%属性点的法力"),
    "召唤": ("消耗", "2X", "召唤1只X属性点的[造物]为你而战，持续∞"),
    "传送": ("消耗", "X", "使[目标]获得X层脱离进度；层数达敌方法限−目标法限时立刻脱离"),
    "明灭": ("生命", "12X", "目标的X件遗物变为相反状态"),
    "看破": ("消耗", "X", "目标可以看到所有数值，持续X"),
}
# 2026-12-09 用户裁定：删除【太极】，非玩家角色不再构造即持有任何攻击道纹。
MONSTER_DEFAULT_MARTIAL: tuple = ()


def daowen_classification(name: str) -> str:
    """道纹的正式分类：先天／后天（按获取方式，只有这两类）。"""
    return "先天" if name in INNATE_DAOWEN else "后天"


def daowen_origin(name: str) -> dict:
    """道纹的来源／修习途径／获取条件（与分类分列；供索引与规则文档渲染）。

    只描述获取方式，不带数值效果；未知条目按后天通用口径处理。
    """
    if name in BIRTH_DAOWEN:
        return {
            "class": "先天",
            "source": "出生自带（先天道纹）",
            "path": "出生自带",
            "acquire": "任意角色（含怪物、造物）出生即持有；先天道纹不占死者之页",
        }
    if name in INNATE_DAOWEN:
        return {
            "class": "先天",
            "source": "先天道纹（出生配置／绝境觉醒／残韵反向）",
            "path": "出生配置／绝境觉醒／残韵反向",
            "acquire": "先天来路三条：出生配置（阴阳＋其余5随机1）、绝境觉醒（DM裁定）、残韵反向；不占死者之页",
        }
    if name in FIRST_EMBRACE_DAOWEN:
        return {"class": "后天", "source": "初拥之夜", "path": "初拥之夜选项",
                "acquire": "仅由初拥之夜对应选项授予；不可经残韵或【典当】获得"}
    race_owner = next((race for race, pool in RACE_EXCLUSIVE_DAOWEN.items() if name in pool), None)
    if race_owner is not None:
        return {"class": "后天", "source": f"{race_owner}专属机制", "path": f"{race_owner}专属获取途径",
                "acquire": f"仅通过{race_owner}专属机制获得；普通残韵不能授予"}
    if name in BLOODLINE_EXCLUSIVE_DAOWEN:
        return {"class": "后天", "source": "血族专属机制", "path": "血族专属获取途径",
                "acquire": "仅通过血族专属机制获得"}
    unimpl_owner = UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.get(name)
    if unimpl_owner is not None:
        return {"class": "后天", "source": unimpl_owner, "path": f"{unimpl_owner}专属（副本未开放）",
                "acquire": "所属副本尚未开放：当前不可获得"}
    region_owner = next((r for r, pool in REGION_EXCLUSIVE_DAOWEN.items() if name in pool), None)
    if region_owner is not None:
        return {"class": "后天", "source": region_owner, "path": "残韵（本副本怪物）",
                "acquire": "经残韵从本副本怪物处转化获得；其它副本专属道纹不可经残韵获得"}
    if name in FORMER_DERIVATIVE_DAOWEN:
        return {"class": "后天", "source": "通用后天（原衍生池 10 牌）", "path": "后天获取（普通后天道纹）",
                "acquire": "普通后天道纹，占 1 张死者之页，经 use_daowen 按原费用与效果发动；仅经残韵获得"}
    if name in NON_DIANDANG_EXTRA_DAOWEN:
        return {"class": "后天", "source": "通用后天", "path": "后天获取（普通后天道纹）",
                "acquire": "普通后天道纹，占 1 张死者之页；仅经残韵获得"}
    if name in SHAFA_LOOP_DAOWEN:
        return {"class": "后天", "source": "通用（一·二组）", "path": "【典当】发现／残韵",
                "acquire": "可经【典当】发现或残韵获得"}
    if name in ("全力", "必中", "飞行", "破碎", "强化", "弱化", "压迫", "篡改"):
        return {"class": "后天", "source": "通用（三·四组）", "path": "【典当】发现／残韵",
                "acquire": "可经【典当】发现或残韵获得"}
    from .derivatives import is_derivative
    if is_derivative(name):
        return {"class": "后天", "source": "自定义衍生机制", "path": "自定义资源衍生",
                "acquire": "由自定义资源系统声明的衍生效果获得"}
    return {"class": "后天", "source": "通用", "path": "残韵／后天获取", "acquire": "按所属关系网或副本专属途径获得"}


# 2026-12-21 用户裁定：开局取消后天初始道纹 3 选 1（原 has_chosen_initial_daowen 与
# setup_choose_initial_daowen / _offer_initial_daowen_discovery 一并取消）；所有角色出生只自带【阴阳】，
# 并照常获得 1 件 3/3 耐久的【残韵核心】。


# 所属副本尚未接入运行时，但计算已实现；局外学习仍按专属道纹拒绝。
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN = {
    "不死": "永夜庭",
}

# 已有规则草案节点，但尚未注册运行时效果；不可通过学习或残韵获取。
# 2026-10-30用户选择：炽热/熔化/锻造只进入龙心谷正文，支付待定，保持未实装。
UNIMPLEMENTED_DAOWEN = {
    # 2026-11-02：龙心谷【炽热】【熔化】【锻造】已实装，草案清单清空。
}

# 血契、共罪、不死已有战斗结算，但永夜庭尚未作为可学习区域开放。
# 永夜庭节点组 = 血契／共罪／不死／怜悯，四纹同按永夜庭专属门禁
# 拒绝局外学习（【怜悯】由通用移入永夜庭）。
# 永夜庭补第二组（索取/逆血/永生/初拥），同按永夜庭门禁。
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["血契"] = "永夜庭"
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["共罪"] = "永夜庭"
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["怜悯"] = "永夜庭"
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["索取"] = "永夜庭"
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["逆血"] = "永夜庭"
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["永生"] = "永夜庭"
UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["初拥"] = "永夜庭"

# 初拥之夜选项5授予的血族专属道纹；不进入局外学习或残韵获取池。
FIRST_EMBRACE_DAOWEN = frozenset({"真理"})


def innate_learnability_error(name, *, owned_daowen) -> str | None:
    """先天道纹不可学习：局外【学习】只收普通后天道纹。

    先天来路＝出生配置（阴阳＋其余5随机1）/绝境觉醒（DM裁定）/残韵反向；
    不可学习、不花属性点、先天不占页（G-3）。
    """
    if name in INNATE_DAOWEN:
        return f"【{name}】是先天道纹，不可学习：先天来路为出生配置、绝境觉醒或残韵反向"
    if name in owned_daowen:
        return f"已经掌握道纹: {name}"
    return None


def innate_learnable_pool(*, owned_daowen) -> list:
    """先天道纹没有学习候选（出生配置/绝境觉醒/残韵反向之外无学习途径）。"""
    return []


def learnability_error(name, *, owned, region, known) -> str | None:
    """【典当】发现池的单名校验（与 learnable_daowen_pool 同口径，供典当发放与领取校验）。

    注意：2026-12-21 起局外【学习】改用 ``innate_learnability_error``，不再走本函数。
    【典当】发现池规则保持不变：仍为原来的 15 个通用后天（其中【封印】随改名换为【穿梭】）。
    原 10 张衍生牌本来就是普通后天牌，但它们**原本就不在典当发现池**（旧走衍生身份拦截），
    因此这里在排除自定义衍生的同时显式排除 FORMER_DERIVATIVE_DAOWEN，避免去衍生后「新进」典当池；
    化力、庇护虽退出先天、格挡虽是新普通后天，同样不加入典当池。
    """
    from .derivatives import is_derivative
    if is_derivative(name) or name in FORMER_DERIVATIVE_DAOWEN:
        return (f"【{name}】是衍生道纹或原衍生牌，只能在战斗中获取，"
                "不能通过【典当】发现获得")
    if name in INNATE_DAOWEN or name in NON_DIANDANG_EXTRA_DAOWEN:
        return f"【{name}】不在【典当】发现池内（典当池保持原15项通用后天口径）"
    if name in UNIMPLEMENTED_DAOWEN:
        owner = UNIMPLEMENTED_DAOWEN[name]
        return f"【{name}】是{owner}专属道纹，尚未接入运行时，当前不能学习或通过残韵获得"
    if name not in known:
        return f"未知道纹: {name}"
    if name in owned:
        return f"已经掌握道纹: {name}"
    if name in FIRST_EMBRACE_DAOWEN:
        return f"【{name}】是初拥之夜专属道纹，只能通过初拥之夜获得"
    race_owner = next((race for race, pool in RACE_EXCLUSIVE_DAOWEN.items() if name in pool), None)
    if race_owner is not None:
        return f"【{name}】是{race_owner}专属道纹，只能通过{race_owner}专属机制获得"
    if name in BLOODLINE_EXCLUSIVE_DAOWEN:
        return f"【{name}】是血族专属道纹，只能通过血族专属机制获得"
    owner = next((r for r, pool in REGION_EXCLUSIVE_DAOWEN.items() if name in pool), None)
    if owner is not None:
        if owner != region:
            return f"【{name}】是{owner}专属道纹，当前副本无法习得"
        if not (REGION_EXCLUSIVE_DAOWEN[owner] & set(owned)):
            return f"【{name}】须先经残韵获得本副本一种专属道纹后才能学习"
    unimpl_owner = UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.get(name)
    if unimpl_owner is not None:
        return f"【{name}】是{unimpl_owner}专属道纹，当前副本无法习得"
    return None


def learnable_daowen_pool(*, owned, region, known) -> list:
    """【典当】发现池候选（排序稳定；规则保持不变，仅封印→穿梭随注册表自然变化）。"""
    return sorted(n for n in known if learnability_error(n, owned=owned, region=region, known=known) is None)
