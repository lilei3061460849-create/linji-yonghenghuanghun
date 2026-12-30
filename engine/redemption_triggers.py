"""救赎触发时机登记表（唯一事实源：data/rules/special_events.toml「救赎」条）。

条文原话：**每次生命、血限、法限或异变变化后立即检查，中间状态符合也触发。**
这句话把「什么时候查救赎」定成了四条通路，而不是任意代价/任意数值变化：

| 登记项 | 含义 |
| --- | --- |
| `生命` | 生命下降或上升（伤害、直接失血、治疗、血限压顶导致的生命变化） |
| `血限` | 血限变化（上升同样可能让“≤20%血限”重新成立或失效） |
| `法限` | 动态迷失阈值变化，可能使怪物进入或离开救赎条件 |
| `异变` | 异变上升或下降（含偿还/净化导致的下降） |

本表只登记**通用通路**。派生情形（血限变化后生命被重新压顶、无限血限到期、
强制救赎类消耗品的结算后检查）分别落在 `血限`/`生命` 两条通路上，不各自开新通路。

使用约定：
- 判定永远只有一个入口 `check_redemption()`；本表只回答“在哪些点调用它”。
- 新增效果若改变生命/血限/法限/异变，必须走统一入口（`_apply_hostile_damage`、
  `_raw_hp_loss`、`_apply_blood_limit_change`、`CombatEngine.change_mutation`），由这些入口按表触发，
  不得在效果函数里另写一份“如果目标是怪物就查一下”。
- 道纹种类、代价类型、行动阶段、提交者身份都不影响本表。
"""
from __future__ import annotations

# 四条通路：与条文「生命、血限、法限或异变变化后」逐字对应。
REDEMPTION_TRIGGERS: tuple[str, ...] = ("生命", "血限", "法限", "异变")

# 触发通路 → 统一入口（供审查时对照；字符串为函数限定名）。
REDEMPTION_ENTRY_POINTS: dict[str, tuple[str, ...]] = {
    "生命": (
        "CombatEngine._apply_hostile_damage",              # 伤害（含【永生】转化出的治疗）
        "CombatEngine._raw_hp_loss",                       # 直接失血
        "GameState.apply_heal",                            # 治疗
        "CombatEngine._apply_blood_limit_change",          # 血限变化引发的压顶
        "CombatEngine._check_hp_zero_death",               # 命零前的最后检查
    ),
    "血限": (
        "CombatEngine._apply_blood_limit_change",
        "Entity.notify_threshold_input_changed",
        "CombatEngine._apply_numeric_cost_part",
    ),
    "法限": (
        "Entity.notify_threshold_input_changed",
        "CombatEngine._apply_numeric_cost_part",
    ),
    "异变": (
        "CombatEngine.change_mutation",
        "CostBus.pay_daowen_numeric_cost",                 # 道纹异变代价（付完即查）
        "CombatEngine._monster_post_payment_redemption",   # 怪物阶段代价付完的统一检查点
    ),
}

# 派生情形：不新开通路，落到上面对应通路。
REDEMPTION_DERIVED_CASES: dict[str, str] = {
    "无限血限到期": "血限",      # 状态到期 → 血限回落 → 生命被压顶
    "自由结晶强制救赎": "生命",   # 代价结算后再查一次（条文明确保留的强制例外）
    "熄灭/熄事解除后重检": "生命",  # 事件解除点重检，仍按当前生命/血限/法限/异变判定
}


def trigger_of_change(*, hp_changed: bool = False, blood_limit_changed: bool = False,
                      mutation_changed: bool = False, mana_limit_changed: bool = False) -> str | None:
    """把一次数值变化映射到登记的通路名；都不涉及则返回 None（不该查）。

    只用于审查/自检，不改变判定本身。
    """
    if hp_changed or blood_limit_changed:
        return "血限" if blood_limit_changed else "生命"
    if mana_limit_changed:
        return "法限"
    if mutation_changed:
        return "异变"
    return None


def assert_declared(trigger: str) -> str:
    """自检：调用点必须使用登记表里的通路名。"""
    if trigger not in REDEMPTION_TRIGGERS:
        raise ValueError(f"未登记的救赎触发通路：{trigger}（已登记 {REDEMPTION_TRIGGERS}）")
    return trigger
