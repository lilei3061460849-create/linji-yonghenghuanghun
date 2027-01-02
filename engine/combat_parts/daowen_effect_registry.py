"""阶段6：三种道纹效果的普通函数注册表。

这些函数只负责效果落地，不承担数值计算或校验；对应的 calculate_xxx 仍是
数值结果与输入合法性的唯一来源。生命变化经 CombatEngine/GameState 统一入口，
庇护状态则经 Entity.add_status 合并入口。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..resolution import note_delta
from ..daowen_contracts import (
    PER_CAST, PER_HIT, SELECTION_GRANULARITIES, validate_settlement_category,
)


EffectHandler = Callable[..., set[str]]


def apply_shaifa_effect(
    combat: Any,
    *,
    calc: dict,
    target: Any,
    result: dict,
    daowen_ctx: Any,
    wave_status_targets: list,
    has_wave_targets: bool,
    target_effect_allowed: Callable[[Any], bool],
    **_unused: Any,
) -> set[str]:
    """【杀伐】直接失去生命；真正写入只经统一 _raw_hp_loss 入口。"""
    if "target_life_loss" not in calc:
        return set()

    life_targets = wave_status_targets if has_wave_targets else [target]
    amount = calc["target_life_loss"]
    pieces = (combat._divide_flat(amount, len(life_targets))
              if len(life_targets) > 1 else [amount])
    for life_target, piece in zip(life_targets, pieces):
        if (not target_effect_allowed(life_target)
                or life_target is None or not life_target.is_alive):
            continue
        hp_before = life_target.current_hp
        loss = combat._raw_hp_loss(life_target, piece, ctx=daowen_ctx)
        note_delta(combat, "hp", hp_before, life_target.current_hp)
        result["effects"].append({
            "type": "target_life_loss", "target": life_target.name,
            "requested": piece, **loss,
        })
    return {"target_life_loss"}


def apply_yinyang_effect(
    combat: Any,
    *,
    calc: dict,
    caster: Any,
    target: Any,
    result: dict,
    wave_status_targets: list,
    wave_pieces: dict,
    has_wave_targets: bool,
    target_effect_allowed: Callable[[Any], bool],
    selection_sequence=None,
    on_selection=None,
    **_unused: Any,
) -> set[str]:
    """【阴阳】逐击选中并逐击伤害；选中、伤害、庇护均走统一结算入口。"""
    if "hit_damages" not in calc or "hits" not in calc:
        return set()

    all_values = [int(value) for value in calc["hit_damages"]]
    hit_groups: list[tuple[Any, list[int]]] = []
    if "hits" in wave_pieces:
        # 波及时按分到各目标的击数取连续逐击值；分摊规则仍由统一波及计算提供。
        offset = 0
        for wave_target, piece in zip(wave_status_targets, wave_pieces["hits"]):
            hit_groups.append((wave_target, all_values[offset:offset + int(piece)]))
            offset += int(piece)
    else:
        hit_groups = [(target, all_values)]

    selection_sequence = selection_sequence or combat.begin_selection_sequence(
        caster, source="daowen:阴阳")
    for hit_target, values in hit_groups:
        if hit_target is None or not target_effect_allowed(hit_target):
            continue
        total_actual = 0
        total_absorbed = 0
        landed = 0
        raw_total = 0
        hit_reductions: list[dict] = []
        trigger_stopped = False
        for per_hit in values:
            if not hit_target.is_alive or not target_effect_allowed(hit_target):
                break
            # 施法者中途死亡/离场（如千荆甲反噬，第2批§3扩到道纹伤害）→剩余命中作废，
            # 优雅停手而非抛错回滚整次行动（含已落地命中）。
            if not caster.is_alive or getattr(caster, "is_departed", False):
                trigger_stopped = True
                break
            landed += 1
            raw_total += per_hit
            # 阴阳X击＝X次选中；0伤击也消耗一次庇护。
            selection = combat.resolve_selection(
                caster, hit_target, selection_sequence=selection_sequence,
                source="daowen:阴阳")
            if on_selection is not None and on_selection(hit_target, selection) is False:
                trigger_stopped = True
                hit_reductions.append({"hit": landed, "interrupted_by_trigger": True,
                                       "reaction_logs": []})
                break
            if not selection["selected"]:
                if selection.get("shelter") is not None:
                    hit_reductions.append({
                        "hit": landed, "shelter": selection["shelter"],
                        "reaction_logs": [],
                    })
                    continue
                if selection.get("blocked_by") == "actor_unavailable":
                    # 施法者已离场（多半被反噬打死）：停手，不回滚整次行动。
                    trigger_stopped = True
                    hit_reductions.append({
                        "hit": landed, "caster_unavailable": True,
                        "reaction_logs": [],
                    })
                    break
                raise ValueError(f"{hit_target.name}当前不可被选中")
            damage = combat._apply_hostile_damage(
                hit_target, per_hit, source=caster,
                ctx={
                    "timing": "monster_action" if caster.entity_type == "怪物" else "player_action",
                    "source": "阴阳", "source_type": "daowen", "actor": caster,
                    "target": hit_target, "mechanic": "damage",
                    "subtype": "daowen_hit", "amount": per_hit,
                    "tags": {"daowen", "multi_hit"},
                },
            )
            total_actual += damage.get("actual_damage", 0)
            total_absorbed += damage.get("shield_absorbed", 0)
            if damage.get("reaction_logs") or damage.get("shelter"):
                hit_reductions.append({
                    "hit": landed,
                    "shelter": damage.get("shelter"),
                    "reaction_logs": damage.get("reaction_logs", []),
                })
        if total_actual > 0:
            caster.damage_dealt_this_round += total_actual
        hit_entry = {
            "type": "damage", "target": hit_target.name, "hits": landed,
            "per_hit": values, "raw_damage": raw_total,
            "actual_damage": total_actual, "shield_absorbed": total_absorbed,
            "hp_after": hit_target.current_hp, "died": not hit_target.is_alive,
        }
        if hit_reductions:
            hit_entry["hit_reductions"] = hit_reductions
        result["effects"].append(hit_entry)
        if trigger_stopped:
            break

    return {"hits", "hit_damages"}


def apply_bihu_effect(
    combat: Any,
    *,
    calc: dict,
    caster: Any,
    result: dict,
    wave_status_targets: list,
    has_wave_targets: bool,
    daowen_order: int,
    target: Any,
    target_effect_allowed: Callable[[Any], bool],
    **_unused: Any,
) -> set[str]:
    """【庇护】施加次数状态；状态叠加只经 Entity.add_status。"""
    if "shelter_charges" not in calc:
        return set()

    shelter_targets = wave_status_targets if has_wave_targets else [target]
    charges_total = calc["shelter_charges"]
    pieces = (combat._divide_flat(charges_total, len(shelter_targets))
              if len(shelter_targets) > 1 else [charges_total])
    for shelter_target, charges in zip(shelter_targets, pieces):
        if not target_effect_allowed(shelter_target) or shelter_target is None:
            continue
        # remaining_rounds=-1 表示次数不按回合递减；value 保存实际剩余选中次数。
        shelter_target.add_status(combat._daowen_status(
            daowen_order=daowen_order, name="庇护", value=charges,
            remaining_rounds=-1, source=caster.name,
        ))
        result["effects"].append({
            "type": "shelter", "target": shelter_target.name,
            "charges": charges,
        })
    return {"shelter_charges"}


def _wuxing_hit(combat, caster, target, amount, name):
    damage = combat._apply_hostile_damage(
        target, amount, source=caster,
        ctx={"timing": "monster_action" if caster.entity_type == "怪物" else "player_action",
             "source": name, "source_type": "daowen", "actor": caster, "target": target,
             "mechanic": "damage", "subtype": "daowen", "amount": amount,
             "tags": {"daowen"}})
    if damage.get("actual_damage", 0) > 0:
        caster.damage_dealt_this_round += damage["actual_damage"]
    return damage


def _wuxing_pieces(combat, total, target, wave_status_targets, has_wave_targets,
                   target_effect_allowed):
    """波及时按目标数平分；返回本次实际可结算的 (目标, 数值)。"""
    targets = wave_status_targets if has_wave_targets else [target]
    pieces = combat._divide_flat(total, len(targets)) if len(targets) > 1 else [total]
    for one, piece in zip(targets, pieces):
        if one is not None and one.is_alive and target_effect_allowed(one):
            yield one, piece


def apply_muxing_effect(combat, *, calc, caster, target, result, wave_status_targets,
                        has_wave_targets, target_effect_allowed, **_unused) -> set[str]:
    """【木行】伤害后按实际失血吸血；自疗照常判癌变。"""
    if "drain_damage" not in calc:
        return set()
    for one, piece in _wuxing_pieces(combat, calc["drain_damage"], target, wave_status_targets,
                                     has_wave_targets, target_effect_allowed):
        hp_before_hit = max(0, one.current_hp)
        damage = _wuxing_hit(combat, caster, one, piece, "木行")
        result["effects"].append({"type": "damage", "target": one.name, **damage})
        # 超杀部分不算吸血
        gained = min(damage.get("actual_damage", 0), hp_before_hit)
        if gained > 0 and caster.is_alive:
            hp_before = caster.current_hp
            heal = combat.state.apply_heal(caster, gained)
            note_delta(combat, "hp", hp_before, caster.current_hp)
            combat.check_cancer(caster)
            if caster.is_alive and heal.get("actual_heal", 0) > 0:
                combat.check_redemption(caster)
            result["effects"].append({"type": "heal", "target": caster.name, **heal})
    return {"drain_damage"}


def apply_huoxing_effect(combat, *, calc, caster, target, result, wave_status_targets,
                         has_wave_targets, target_effect_allowed, daowen_order,
                         **_unused) -> set[str]:
    """【火行】临时伤害：实际失血记入状态，到期由 Entity.restore_temporary_damage 还回。"""
    if "temp_damage" not in calc:
        return set()
    for one, piece in _wuxing_pieces(combat, calc["temp_damage"], target, wave_status_targets,
                                     has_wave_targets, target_effect_allowed):
        damage = _wuxing_hit(combat, caster, one, piece, "火行")
        result["effects"].append({"type": "damage", "target": one.name, **damage})
        if damage.get("actual_damage", 0) > 0:
            one.add_status(combat._daowen_status(
                daowen_order=daowen_order, name="火行", value=damage["actual_damage"],
                remaining_rounds=calc["temp_duration"], source=caster.name))
    return {"temp_damage", "temp_duration"}


def apply_tuxing_effect(combat, *, calc, caster, target, result, target_effect_allowed,
                        **_unused) -> set[str]:
    """【土行】除[目标]外所有在场角色（含敌我与施法者）平分伤害，份额向上取整。"""
    if "split_damage" not in calc:
        return set()
    others = [e for e in combat.state.get_all_player_side() + combat.state.get_all_enemy_side()
              if e is not target and e.is_alive and target_effect_allowed(e)]
    if others:
        share = -(-calc["split_damage"] // len(others))
        for one in others:
            if not one.is_alive:
                continue
            damage = _wuxing_hit(combat, caster, one, share, "土行")
            result["effects"].append({"type": "damage", "target": one.name, "aoe": "others", **damage})
    return {"split_damage"}


@dataclass(frozen=True)
class EffectRegistration:
    """效果函数、必填结算类别及注册时声明的选中粒度。"""

    handler: EffectHandler
    selection: str
    category: str

    def __post_init__(self) -> None:
        validate_settlement_category(self.category)


# 注册表只收本阶段迁移的三项；其他道纹仍沿用现有通用结算路径。
# DAOWEN_EFFECTS 保留普通函数映射的兼容接口，政策只读 DAOWEN_EFFECT_REGISTRY，
# 不再比较函数身份。
DAOWEN_EFFECT_REGISTRY: dict[str, EffectRegistration] = {}
DAOWEN_EFFECTS: dict[str, EffectHandler] = {}
_SELECTION_GRANULARITY: dict[str, str] = {}


def register_effect(name: str, handler: EffectHandler, *,
                    category: str, selection: str = PER_CAST) -> None:
    """注册效果，并显式声明必填 ``category`` 和选中粒度。"""
    if selection not in SELECTION_GRANULARITIES:
        raise ValueError(f"选中粒度必须是 per_cast/per_hit，收到：{selection!r}")
    if not callable(handler):
        raise TypeError("效果处理函数必须可调用")
    registration = EffectRegistration(
        handler=handler, selection=selection, category=category,
    )
    DAOWEN_EFFECT_REGISTRY[name] = registration
    DAOWEN_EFFECTS[name] = handler
    _SELECTION_GRANULARITY[name] = selection


# 兼容叫法：新增内容统一使用 register_effect，旧调用仍可使用此别名。
register_daowen_effect = register_effect


register_effect("杀伐", apply_shaifa_effect, category="直接失血", selection=PER_CAST)
register_effect("阴阳", apply_yinyang_effect, category="伤害", selection=PER_HIT)
register_effect("庇护", apply_bihu_effect, category="无", selection=PER_CAST)
register_effect("木行", apply_muxing_effect, category="伤害", selection=PER_CAST)
register_effect("火行", apply_huoxing_effect, category="伤害", selection=PER_CAST)
register_effect("土行", apply_tuxing_effect, category="伤害", selection=PER_CAST)


def effect_selection_granularity(name: str) -> str:
    """返回注册声明；未迁入函数注册表的通用路径沿用 per_cast。

    纯计算器注册的内容没有独立 effect handler，其选中粒度仍保存在同一份
    ``DaoWenContract`` 中；不能因为没有 handler 就静默降回 per_cast。
    """
    if name in _SELECTION_GRANULARITY:
        return _SELECTION_GRANULARITY[name]
    from ..daowen import DaoWenEngine
    if not DaoWenEngine._registry or name in DaoWenEngine._registry:
        return DaoWenEngine.contract_for(name).selection
    return PER_CAST


def selection_is_per_hit(name: str) -> bool:
    return effect_selection_granularity(name) == PER_HIT


def effect_uses_per_hit_selection(name: str) -> bool:
    """旧API兼容包装；政策来源是注册元数据，不是函数身份。"""
    return selection_is_per_hit(name)
