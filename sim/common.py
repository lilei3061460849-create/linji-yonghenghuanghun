"""sim 内被复制了多份的公共助手（2026-11-03 体检去重）。

背景：体检发现 `best_cultivate_tier` 有 7 份、`_resolve_monster_turn_smart` 有 6 份、
`_learn` 有 7 份（还夹着一份自己调用自己的死代码），散在 sim/ 的 8 个脚本里。
它们不是"不同策略"，而是同一天复制出去的同一种写法——改一处、忘六处，
跑出来的对比数据就没人能解释。

本模块只放**逐字相同**的那几份；差分过的不合并（见文件末尾说明）。
sim/ 的定位不变：一次性探针与实验脚本，只是别再各自写一份。
"""
from __future__ import annotations


def best_cultivate_tier(shards):
    if shards >= 150:
        return 6, 150, 6
    if shards >= 100:
        return 5, 100, 5
    if shards >= 65:
        return 4, 65, 4
    if shards >= 35:
        return 3, 35, 3
    if shards >= 15:
        return 2, 15, 2
    return 1, 0, 1


def _resolve_monster_turn_smart(engine):
    prepared = engine.execute_action("prepare_monster_phase", {})
    if not prepared.get("success"):
        return prepared
    choices = []
    for actor in prepared["result"]["actors"]:
        dao = None
        action_count = actor["base_attack_actions"]
        hit_count = actor["base_hits_per_attack"]
        from sim.duel_common import _pick_monster_daowen
        option = _pick_monster_daowen(engine, actor) if actor["daowen_options"] else None
        if option is not None:
            if option.get("resolves_as") == "疯狂":
                action_count += int(option.get("x", 0) or 0)
            elif option.get("resolves_as") == "狂暴":
                action_count += 1
            elif option.get("resolves_as") == "变形":
                index = int(str(actor["actor_ref"]).split(":", 1)[1])
                hit_count = int(engine.state.enemies[index].attack_power)
            dao = {
                "name": option["name"],
                "trigger_spell_choices": {
                    holder: {spell["spell_name"]: {"use": False} for spell in spells}
                    for holder, spells in option.get("trigger_spell_options", {}).items()
                },
            }
            if option["requires_target"]:
                dao["target_ref"] = option["target_options"][0]["ref"]
                from engine.monster_phase_submit import choose_daowen_extras
                choose_daowen_extras(option, dao)
            if option["target_submission"] == "per_target":
                from sim.monster_targets import pick_wave_targets
                dao["targets"] = pick_wave_targets(option)

        refs = engine.combat._combat_entity_refs()
        from engine.ai_tactics import choose_attack_target
        target_ref = choose_attack_target(actor["attack_target_options"], refs)
        target_option = next(
            (candidate for candidate in actor["attack_target_options"]
             if candidate["ref"] == target_ref), None)
        attacks = []
        if dao is None and target_option is not None and action_count > 0:
            from sim.build_learner import _decline_spells
            attacks = [
                {"hits": [
                    {"target_ref": target_ref,
                     "spell_choices": _decline_spells(target_option)}
                    for _ in range(hit_count)
                ]}
                for _ in range(action_count)
            ]
        choices.append({"actor_ref": actor["actor_ref"], "daowen": dao,
                        "attack_actions": attacks})
    return engine.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"],
        "choices": choices,
    })


def learn_spell_probe_shortcut(e, definition):
    """探针专用：直接写入玩家法术列表（跳过 define_spell 的 1 次出手消耗）。

    局外【学习】自定义法术入口已于 2026-09-16 取消（法术一律在战斗中用
    define_spell 自创）；探针只关心触发管线是否接线，故此捷径保留"学习"语义：
    仍然走同一个 _build_custom_spell/parse_spell_definition 校验与 wired 标注。
    """
    built = e._build_custom_spell(e.state.player, definition)
    if "error" in built:
        return {"success": False, "error": built["error"]}
    e.state.player.spells.append(built["spell"])
    parsed = built["parsed"]
    wired = parsed.trigger in e.combat._WIRED_TRIGGERS
    result = {"spell": built["spell"].to_dict(), "wired": wired, "cost": "0（探针捷径）"}
    if not wired:
        result["warning"] = (f"触发时机【{parsed.trigger}】已通过句式校验，"
                             "但该时机暂未接入战斗结算管线，本法术目前不会实际触发")
    return {"success": True, "action": "自定义法术(探针)", "result": result}

# `sim.duels.manual_handplay` 与 `sim.duels.multi_reincarnation_duel` 直接导入
# 上面的公共构造器，保证怪物阶段提交统一使用同一份选择与行动构造逻辑。
