# 层级：规则层
"""【破碎】（原【全速】）与【变形】。

2026-12-07 用户裁定：【全速】改名为【破碎】，效果从「攻击次数锁定＝[速限]」
整体换成「使目标接下来受到的每次伤害额外复制X次，持续1」，支付法力X。
旧状态覆盖（models.effective_attack_count 的「全速」分支）与 effect_overrides
里的攻击次数域登记一并删除；本文件的旧断言改为「不再存在攻击次数覆盖」＋
【破碎】复制结算的两组检查。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.daowen import DaoWenEngine
from engine.models import Entity, GameState, StatusEffect


def _arena():
    state = GameState(phase="in_combat", combat_subphase="player_actions")
    player = Entity("轮回者", "轮回者", blood_limit=200, current_hp=200,
                    mana_limit=20, current_mana=20,  
                    )
    state.player = player
    state.friends = []
    state.employees = []
    state.enemies = []
    state.current_round = 2
    return state, CombatEngine(state, DiceEngine()), player


def _monster(name="靶怪", speed=3, speed_limit=3, mana=10, mana_limit=10, hp=100):
    return Entity(name, "怪物", blood_limit=hp, current_hp=hp,
                  mana_limit=mana_limit, current_mana=mana,
                   
                  )


def test_bianxing_rejects_non_race_identity():
    """错误输入：不在种族清单里的值一律拒绝，并列出全部可选。"""
    import pytest
    from engine.enums import RACE_IDENTITIES
    # 亚种（朋友/员工/轮回者/造物/妖怪/赤族/特殊角色）不是种族，一律拒绝。
    for bad in ("赤族", "造物", "朋友", "员工", "轮回者", "妖怪", "特殊角色",
                "商人", "临时朋友", "", "Monster"):
        with pytest.raises(ValueError) as exc:
            DaoWenEngine.resolve("变形", 1, identities={"enemy:0": bad})
        assert "种族必须是以下之一" in str(exc.value)
        assert all(name in str(exc.value) for name in RACE_IDENTITIES)


def test_bianxing_into_monster_lifts_death_page_capacity():
    """变形成怪物＝种族变成怪物：死者之页按怪物口径不受限制；到期恢复原种族。"""
    from engine.death_pages import resource_keys
    from engine.models import Entity
    state, combat, player = _arena()
    # 起点：一个真正的微光者（种族由身份标签＋先天件决定，不能只改标签）
    target = Entity("靶怪", "微光者", blood_limit=100, current_hp=100,
                    mana_limit=10, current_mana=10)
    target.relics.append(_make_relic())
    state.enemies.append(target)
    pages = len(resource_keys(target))
    assert pages >= 1, "微光者的遗物逐件占页"

    combat.apply_daowen_effect("变形", DaoWenEngine.resolve("变形", 1, target=target, identity="怪物"),
                               player, target)
    assert target.entity_type == "怪物"
    assert resource_keys(target) == set(), "变形期间按怪物口径免页"

    target.tick_status_effects()
    assert target.entity_type == "微光者", "持续1到期后恢复原种族"
    assert len(resource_keys(target)) == pages


def _make_relic():
    from engine.models import Relic
    return Relic("测试遗物", "效果")


# ==================== 【破碎】：伤害复制（取代旧【全速】）====================

def test_posui_replaces_quansu_registry_entry():
    """【全速】已从注册表消失，改名为【破碎】；不再有攻击次数锁定的计算键。"""
    from engine.daowen import DaoWenEngine as D
    D.register_all()
    assert "破碎" in D._registry and "全速" not in D._registry
    calc = D.resolve("破碎", 2)
    assert calc["damage_copy_times"] == 2
    assert calc["duration"] == 1
    assert calc["cost_type"] == "消耗" and calc["cost"] == 2      # 法力X
    assert "attack_count_to_speed_limit" not in calc
    # 新【迟滞】仍是另一条道纹：只做出手加价。
    chizhi = D.resolve("迟滞", 1)
    assert chizhi["action_cost_penalty"] == 1


def test_posui_no_longer_locks_attack_count_to_speed_limit():
    """旧【全速】的攻击次数覆盖已废止：被削速的角色不会因此补满。"""
    state, combat, player = _arena()
    calc = DaoWenEngine.resolve("破碎", 2, target=player)
    combat.apply_daowen_effect("破碎", calc, player, player)
    assert not player.has_status("全速")
    assert player.has_status("破碎")


def test_posui_copies_each_incoming_damage_x_more_times():
    """原伤害100、X=3 → 共承受 4 次 100（复制份数值与原伤害完全相同）。"""
    state, combat, player = _arena()
    m = _monster(hp=1000)
    state.enemies.append(m)
    calc = DaoWenEngine.resolve("破碎", 3, target=m)
    combat.apply_daowen_effect("破碎", calc, player, m)
    assert m.get_status_value("破碎") == 3

    detail = combat._apply_hostile_damage(m, 100, source=player)
    assert detail["actual_damage"] == 100
    copies = detail["posui"]["effects"]
    assert detail["posui"]["copies"] == 3
    assert [c["amount"] for c in copies] == [100, 100, 100]
    assert m.current_hp == 1000 - 400          # 1 份原件 + 3 份复制
    assert m.current_hp != 1000 - 103          # 不是【灼罪钉】式的"每次+1"


def test_posui_layers_are_single_window_and_copied_life_loss_is_recorded():
    """层数在入口一次性消费（不是逐次递减的次数量）；复制份计入失血账。"""
    state, combat, player = _arena()
    m = _monster(hp=1000)
    state.enemies.append(m)
    combat.apply_daowen_effect("破碎", DaoWenEngine.resolve("破碎", 2, target=m), player, m)
    first = combat._apply_hostile_damage(m, 50, source=player)
    assert first["posui"]["copies"] == 2 and len(first["posui"]["effects"]) == 2
    assert not m.has_status("破碎")            # 窗口已结束
    before_hp = m.current_hp
    second = combat._apply_hostile_damage(m, 50, source=player)
    assert "posui" not in second               # 不再复制
    assert m.current_hp == before_hp - 50
    assert any(record.get("subtype") == "damage_copy"
               for record in getattr(m, "_hp_loss_events", []))


def test_bianxing_uses_race_identity_list_and_expires_without_rewriting_resources():
    """2026-12-28 定稿：变形候选＝6 个种族；到期恢复原种族与原先天遗物。"""
    from engine.enums import RACE_IDENTITIES
    from engine.models import INNATE_RELIC_NAMES
    state, combat, player = _arena()
    target = _monster()
    state.enemies.append(target)
    assert target.race == "怪物"
    for identity in RACE_IDENTITIES:
        calc = DaoWenEngine.resolve(
            "变形", 2, target=target, identities={str(target.runtime_id): identity})
        combat.apply_daowen_effect("变形", calc, player, target)
        assert target.entity_type == identity
        assert target.race == identity
        assert target.to_dict()["entity_type"] == identity
        assert target.base_entity_type == "怪物"
        target.tick_status_effects()
        assert target.entity_type == identity
        target.current_mana = 4
        target.tick_status_effects()
        assert target.entity_type == "怪物"
        assert target.race == "怪物"
        assert target.current_mana == 4
        # 到期后先天遗物换回原种族：只剩怪物自己的偏爱件
        assert {r.name for r in target.relics} & INNATE_RELIC_NAMES == {"痛苦的偏爱"}


def test_bianxing_swaps_innate_relics_with_target_race():
    """换种族＝交换先天遗物：失原得新，普通遗物不动。【变形】同样如此。"""
    from engine.models import (BLOOD_CLAN_RELIC, DRAGON_BLOOD_RELIC,
                               MERFOLK_BLOOD_RELIC, RESONANCE_CORE_NAME)
    state, combat, player = _arena()
    target = _monster()
    target.relics.append(_make_relic())      # 普通遗物，不该被动
    state.enemies.append(target)

    def names(entity):
        return {relic.name for relic in entity.relics}

    combat.apply_daowen_effect(
        "变形", DaoWenEngine.resolve("变形", 3, target=target, identity="血族"),
        player, target)
    assert BLOOD_CLAN_RELIC in names(target)
    assert "痛苦的偏爱" not in names(target)      # 失去怪物的先天件
    assert "测试遗物" in names(target)            # 普通遗物不受影响
    assert target.race == "血族" and target.identity == "血族"

    target.current_mana = 0
    target.tick_status_effects(); target.tick_status_effects()
    target.tick_status_effects()
    assert target.race == "怪物" and "痛苦的偏爱" in names(target)
    assert BLOOD_CLAN_RELIC not in names(target)

    # 鲛族／龙族同理，血脉件本身就是该族的判定依据
    for race, relic in (("鲛族", MERFOLK_BLOOD_RELIC), ("龙族", DRAGON_BLOOD_RELIC)):
        combat.apply_daowen_effect(
            "变形", DaoWenEngine.resolve("变形", 1, target=target, identity=race),
            player, target)
        assert relic in names(target) and target.race == race
        target.tick_status_effects()
        assert target.race == "怪物" and RESONANCE_CORE_NAME not in names(target)


def test_bianxing_schema_asks_for_target_and_race_per_target():
    """提交契约：恰好X个目标，每个目标各写一个种族；候选不含遗物统称。"""
    from engine.enums import RACE_IDENTITIES
    state, combat, player = _arena()
    target = _monster()
    state.enemies.append(target)
    schema = combat.daowen_extra_choice_schema(player, "变形")["targets"]
    choices = schema["identity_options"]
    assert choices == list(RACE_IDENTITIES)
    assert {"微光者", "怪物", "鲛族", "血族", "龙族", "NPC"} == set(choices)
    # 亚种不是变形目标
    assert not {"赤族", "造物", "朋友", "员工", "轮回者", "妖怪", "特殊角色"} & set(choices)
    assert schema["exact_count"].startswith("X")
    assert "target_ref" in schema["format"] and "identity" in schema["format"]


def test_bianxing_gives_each_of_the_x_targets_its_own_race():
    """变形X＝无为转变：一次发动改X个目标，每个目标可以各自变成不同种族。"""
    from tests.test_resource_daowen import _engine, _cast, _give
    engine, player, first, second = _engine()
    _give(player, "变形")
    result = _cast(engine, "变形", 2, targets=[
        {"target_ref": "enemy:0", "identity": "NPC"},
        {"target_ref": "enemy:1", "identity": "鲛族"},
    ])
    assert result["success"], result
    assert (first.entity_type, second.entity_type) == ("NPC", "鲛族")
    assert player.entity_type == "轮回者"      # 没提交自己就不动自己
    assert player.current_mana == 98           # 法力X，一次付清
    # 到期各自恢复原种族
    for entity in (first, second):
        entity.tick_status_effects()
    first.tick_status_effects()
    second.tick_status_effects()
    assert (first.entity_type, second.entity_type) == ("怪物", "怪物")
    assert (first.race, second.race) == ("怪物", "怪物")


def test_bianxing_may_target_the_caster_itself():
    """目标可以包含自己（无为转变也能改自己）。"""
    from tests.test_resource_daowen import _engine, _cast, _give
    engine, player, first, _second = _engine()
    _give(player, "变形")
    result = _cast(engine, "变形", 2, targets=[
        {"target_ref": "player:0", "identity": "怪物"},
        {"target_ref": "enemy:0", "identity": "NPC"},
    ])
    assert result["success"], result
    assert (player.entity_type, first.entity_type) == ("怪物", "NPC")
    assert player.race == "怪物" and "痛苦的偏爱" in {r.name for r in player.relics}
    player.tick_status_effects()
    player.tick_status_effects()
    assert player.entity_type == "轮回者"
    assert player.race == "微光者"
    assert "痛苦的偏爱" not in {r.name for r in player.relics}


def test_bianxing_validates_before_spending_and_roundtrips():
    """提交形状错误一律在任何支付之前拒绝：不扣法力、不消耗出手。"""
    from tests.test_resource_daowen import _engine, _cast, _give
    engine, player, first, second = _engine()
    _give(player, "变形")
    two = [{"target_ref": "enemy:0", "identity": "NPC"},
           {"target_ref": "enemy:1", "identity": "NPC"}]
    bad_cases = [
        {},                                                            # 没交目标
        {"targets": two[:1]},                                          # X=2 只交1个
        {"targets": [two[0], dict(two[1], target_ref="enemy:0")]},      # 同一目标重复
        {"targets": [dict(two[0], identity="赤族"), two[1]]},           # 不是种族
        {"targets": [dict(two[0], identity=""), two[1]]},               # 少写一个种族
        {"targets": [two[0], dict(two[1], target_ref="enemy:9")]},      # 不存在的引用
    ]
    for params in bad_cases:
        assert not _cast(engine, "变形", 2, **params)["success"], params
        assert player.current_mana == 100 and player.actions_used_this_round == 0
        assert (first.entity_type, second.entity_type) == ("怪物", "怪物")
    result = _cast(engine, "变形", 2, targets=two)
    assert result["success"], result
    assert player.current_mana == 98 and first.entity_type == "NPC"
    restored = engine._deserialize_entity_full(engine._serialize_entity_full(first))
    assert restored.entity_type == "NPC"
    restored.status_effects.clear()
    assert restored.entity_type == "怪物"


def test_monster_bianxing_transforms_each_submitted_target():
    """怪物侧同一契约：提交X个目标＋各自的种族，逐个改写（怪物也走无为转变）。"""
    from engine.models import DaoWen, DaoWenInstance
    import pytest
    state, combat, player = _arena()
    boss = Entity("骨天使", "怪物", blood_limit=100, current_hp=100,
                  mana_limit=20, current_mana=20)
    first = Entity("甲", "微光者", blood_limit=60, current_hp=60)
    second = Entity("乙", "微光者", blood_limit=60, current_hp=60)
    boss.dao_wen["变形"] = DaoWenInstance(DaoWen(
        name="变形", formula="", cost_type="", cost_formula="", effect_formula=""),
        x_value=0, x_free=True)
    state.friends = [first, second]
    state.enemies = [boss]
    refs = combat._combat_entity_refs()

    def submit(entries, x=2):
        return combat._resolve_monster_daowen_choice(
            boss, {"name": "变形", "x": x, "targets": entries}, refs, set(), {})

    for bad in (
        [{"target_ref": "friend:0", "identity": "赤族"},
         {"target_ref": "friend:1", "identity": "NPC"}],
        [{"target_ref": "friend:0", "identity": "NPC"},
         {"target_ref": "friend:0", "identity": "鲛族"}],
        [{"target_ref": "friend:0", "identity": "NPC"}],       # X=2 只交1个
    ):
        with pytest.raises(ValueError):
            submit(bad)
        assert (first.entity_type, second.entity_type) == ("微光者", "微光者")

    out = submit([{"target_ref": "friend:0", "identity": "NPC"},
                  {"target_ref": "friend:1", "identity": "鲛族"}])
    assert out.get("daowen_activated") == "变形", out
    assert (first.entity_type, second.entity_type) == ("NPC", "鲛族")


def test_bianxing_follows_transferred_status_not_original_target():
    state, combat, player = _arena()
    target = _monster()
    state.enemies.append(target)
    calc = DaoWenEngine.resolve("变形", 1, target=target, identity="鲛族")
    combat.apply_daowen_effect("变形", calc, player, target)
    player.add_status(target.status_effects.pop())
    assert (target.entity_type, player.entity_type) == ("怪物", "鲛族")
    player.tick_status_effects()
    assert player.entity_type == "轮回者" and player.race == "微光者"
