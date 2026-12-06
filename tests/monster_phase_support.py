"""测试专用：为两阶段怪物API构造完整显式选择；不属于生产决策层。"""
from __future__ import annotations

from engine.gamedata import INNATE_DAOWEN

# 裁定 B（2026-12-02）：攻击＝【太极X】，须持有【太极】且剩余出手 ≥2；出厂出手只有 1，
# 所以"怪物每回合普攻一次"的旧夹具在裁定 B 下等价于"补【太极】＋把剩余出手抬到 2"。
# 这里只在怪物本来就会攻击（没选道纹）时才补；专门验证门禁的用例传 arm=False。
INNATE_DAMAGE = {"日灼", "月蚀"}


def _decline_spells(option):
    return {
        timing: {spell["spell_name"]: {"use": False} for spell in option.get("spell_options", {}).get(timing, [])}
        for timing in ("before", "after")
    }


def _requested_name(actor, daowen_choices):
    return daowen_choices.get(actor["actor_ref"], daowen_choices.get(actor["monster"], "__first__"))


def _pick_requested(actor, requested):
    """按生产决策层（ai_player.PlaceholderBackend / 盟友自主行动）同一原则挑默认道纹。

    能攻击（持有【太极】且预算≥2）时不选先天；攻击不了时只拿先天中的伤害项
    （日灼/月蚀）兜底，聚能/召唤（资源转换）不主动选。返回 None 表示"本回合攻击"。
    """
    if requested != "__first__" or not actor["daowen_options"]:
        return requested
    candidates = actor["daowen_options"]
    if actor["attack_target_options"] and actor["base_attack_actions"] > 0:
        # 能攻击时先天一律不选；若此时只剩先天，则本回合攻击。
        candidates = [o for o in candidates
                      if o.get("resolves_as", o["name"]) not in INNATE_DAOWEN]
    else:
        candidates = ([o for o in candidates if o.get("resolves_as", o["name"]) not in INNATE_DAOWEN]
                      + [o for o in candidates if o.get("resolves_as", o["name"]) in INNATE_DAMAGE])
    return candidates[0]["name"] if candidates else None


def _arm_would_attackers(combat, prepared, daowen_choices) -> bool:
    """给"本次会攻击却攻击不了"的怪物补齐前提（【太极】＋剩余出手 2）。

    prepare 快照里的 actor["monster"] 只是名字，实体要经 actor_ref 回查。
    """
    from tests.attack_support import arm_attacker
    refs = combat._combat_entity_refs()
    armed = False
    for actor in prepared["actors"]:
        if _pick_requested(actor, _requested_name(actor, daowen_choices)) is not None:
            continue  # 本回合发动道纹，不需要攻击预算
        if actor["base_attack_actions"] > 0 or not actor["attack_target_options"]:
            continue
        arm_attacker(refs[actor["actor_ref"]], attacks=1)
        armed = True
    return armed


def resolve_monster_phase(combat, daowen_choices=None, *, dodge=False, target_refs=None, arm=True):
    """直接调用CombatEngine的prepare/resolve，供计算单元测试复用。

    daowen_choices: {actor_ref或怪物名: 道纹名/None}；未提供时选第一个合法项。
    target_refs: {actor_ref或怪物名: 目标ref}，默认取prepare列出的第一个合法目标。
    arm: 默认 True——怪物本会攻击却因裁定 B（无【太极】/出手不足）攻击不了时，先补齐
    夹具再 prepare；验证门禁的用例传 arm=False。
    """
    daowen_choices = daowen_choices or {}
    target_refs = target_refs or {}
    prepared = combat.prepare_monster_phase()
    if arm and _arm_would_attackers(combat, prepared, daowen_choices):
        prepared = combat.prepare_monster_phase()
    choices = []
    for actor in prepared["actors"]:
        key = actor["actor_ref"]
        monster = actor["monster"]
        requested = _pick_requested(actor, _requested_name(actor, daowen_choices))
        dao = None
        action_count = actor["base_attack_actions"]
        hit_count = actor["base_hits_per_attack"]
        if requested is not None and requested != "__first__":
            option = next(o for o in actor["daowen_options"] if o["name"] == requested)
            dao = {"name": requested, "dodge": False, "blood_shadow": False,
                   "trigger_spell_choices": {
                       holder_ref: {spell["spell_name"]: {"use": False} for spell in spells}
                       for holder_ref, spells in option.get("trigger_spell_options", {}).items()
                   }}
            if option["requires_target"]:
                dao["target_ref"] = target_refs.get(
                    key, target_refs.get(monster, option["target_options"][0]["ref"]))
            if option["dodge_submission"] == "per_target":
                # 波及X：恰好提交X个目标（候选全量提交会在候选>X时被拒，2026-08-22）
                from sim.monster_targets import pick_wave_dodge_targets
                dao["dodge_targets"] = pick_wave_dodge_targets(option)
            elif option["resolves_as"] == "冰冻":
                ice_schema = option.get("extra_choice_schema", {}).get("freeze_daowen", {})
                dao["freeze_daowen"] = list(ice_schema.get("options", {}).get(
                    dao.get("target_ref"), []))[:1]  # 怪物冷却型道纹固定X=1
            elif option["resolves_as"] in {"流动", "遗忘"}:
                extra_schema = option.get("extra_choice_schema", {})
                status_options = extra_schema.get("status_indices", {}).get("options", {})
                dao["status_indices"] = {
                    ref: [entry["index"] for entry in entries[:int(option.get("x", 1))]]
                    for ref, entries in status_options.items()
                }
                if option["resolves_as"] == "流动":
                    destination_options = extra_schema.get("flow_target_ref", {}).get(
                        "options", {}).get(dao.get("target_ref"), [])
                    if not destination_options:
                        raise ValueError("流动prepare没有可用接收目标")
                    dao["flow_target_ref"] = destination_options[0]
            elif int(option.get("forget_daowen") or 0) > 0:
                # 失忆代价：提交方显式给出要失去的道纹（引擎不再代选）。
                dao["forget_daowen"] = list(
                    option.get("forget_daowen_options", []))[:int(option["forget_daowen"])]
            elif option["resolves_as"] == "变形":
                enemy_index = int(key.split(":", 1)[1])
                hit_count = combat.state.enemies[enemy_index].attack_power
        attack_target = actor["attack_target_options"][0]["ref"]
        target_option = next(target for target in actor["attack_target_options"]
                             if target["ref"] == attack_target)
        # 当前每次提交恰1个行动：选择道纹时不得再捆绑一组攻击。
        attacks = [{"hits": [{"target_ref": attack_target, "dodge": bool(dodge),
                               "blood_shadow": False,
                               "spell_choices": _decline_spells(target_option)}
                              for _ in range(hit_count)]}
                   for _ in range(action_count if dao is None else 0)]
        choices.append({"actor_ref": key, "daowen": dao, "attack_actions": attacks})
    return combat.resolve_monster_phase(choices, prepared=prepared)
