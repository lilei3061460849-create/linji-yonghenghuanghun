# 层级：规则层
"""呼唤 X：创造 X 个1/6造物为你而战。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Relic, StatusEffect
from tests.attack_support import resolve_yinyang, NONPLAYER_DEFAULT_DAOWEN_SET


def _engine(actor_is_monster: bool = False):
    engine = GameEngine(autosave=False)
    player = Entity("轮回者", "轮回者", blood_limit=200, current_hp=200,
                    mana_limit=99, current_mana=99,
                     
                    )
    monster = Entity("怪", "怪物", blood_limit=300, current_hp=300,
                     mana_limit=10, current_mana=10,
                      
                     )
    engine.state.player = player
    engine.state.friends = []
    engine.state.employees = []
    engine.state.temp_friends = []
    engine.state.enemies = [monster]
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.current_round = 2
    actor = monster if actor_is_monster else player
    actor.dao_wen["呼唤"] = DaoWenInstance(
        DaoWen(name="呼唤", formula="", cost_type="",
               cost_formula="", effect_formula="创造 X 个1/6造物为你而战。"),
        x_value=0, x_free=True)
    return engine, player, monster, actor


def _cast(engine, *, x=3, actor_ref=""):
    extra = {"actor_ref": actor_ref} if actor_ref else {}
    return engine.execute_action("use_daowen", {
        **extra, "daowen_name": "呼唤", "x": x,
        "target_ref": "enemy:0" if actor_ref else "player:0",
          "trigger_spell_choices": {},
    })


def _assert_minimal_creation(creation, creator):
    assert creation.entity_type == "造物"
    assert creation.mana_limit == creation.current_mana == 1
    assert creation.blood_limit == creation.current_hp == 6
    assert not hasattr(creation, "speed_limit") and not hasattr(creation, "current_speed")
    assert creation.action_count == 1
    assert creation.copy_creator_runtime_id == creator.runtime_id
    assert creation.is_created_being is False  # 呼唤造物不是【造生】妖怪
    assert set(creation.dao_wen) == NONPLAYER_DEFAULT_DAOWEN_SET
    assert creation.preferences == []
    # §6（2026-12-28）：造物召唤时自带功能遗物《长明芯》，除此之外不带任何遗物。
    assert [relic.name for relic in creation.relics] == ["长明芯"]
    assert creation.artifacts == []


def test_call_creates_x_units_costing_x_mana():
    for x in (1, 2, 3, 5):
        calc = DaoWenEngine.resolve("呼唤", x)
        assert calc["cost"] == x  # 法力X（Q04）
        assert calc["summon_creations"] == x
        assert (calc["creation_mana_limit"], calc["creation_blood_limit"]) == (1, 6)


@pytest.mark.parametrize("x", [-1, True, 1.5, "3"])
def test_call_rejects_invalid_effective_x(x):
    with pytest.raises(ValueError, match="呼唤X必须是非负整数"):
        DaoWenEngine.resolve("呼唤", x)


def test_decay_can_reduce_effective_count_to_zero_after_valid_submission():
    caster = Entity("施法者", "轮回者", blood_limit=20, current_hp=20)
    caster.add_status(StatusEffect(name="退化", value=2, remaining_rounds=1))
    calc = DaoWenEngine.resolve("呼唤", 2, caster=caster)
    assert calc["x"] == 0
    assert calc["summon_creations"] == 0


def test_cast_uses_one_action_and_creates_exactly_x_minimal_creations():
    engine, player, _, _ = _engine()
    result = _cast(engine, x=3)
    assert result["success"] is True, result
    assert player.current_hp == 200 and player.current_mana == 96  # 呼唤3 付法力3
    assert player.actions_used_this_round == 1
    assert player.blood_limit == 200
    assert len(engine.state.temp_friends) == 3
    assert len({creation.runtime_id for creation in engine.state.temp_friends}) == 3
    assert len({creation.name for creation in engine.state.temp_friends}) == 3
    for creation in engine.state.temp_friends:
        _assert_minimal_creation(creation, player)
    effect = next(effect for effect in result["execution"]["effects"]
                  if isinstance(effect, dict) and effect.get("type") == "summon" and effect["source"] == "呼唤")
    assert effect["creations"] == 3
    assert len(effect["names"]) == 3


def test_creation_is_inertial_meat_shield():
    """造物是纯肉身：可被集火、吃回始/回终结算，但不可被命令/自主出手（行尸
    2026-10-14 审计F4 口径，与【招魂】的造物一致；2026-12-09 攻击流程删除后
    再无独立攻击入口，use_daowen 同样拒绝以造物为行动者）。"""
    engine, player, monster, _ = _engine()
    assert _cast(engine, x=1)["success"] is True
    creation = engine.state.temp_friends[0]
    hp_before = monster.current_hp

    # 施法者已让出优先权；敌方跳过后，造物不占双方任何出手。
    assert engine.execute_action("skip", {"actor_ref": "enemy:0"})["success"]
    # 直接伤害入口对造物关闭：不能被当作行动者提交【阴阳】。
    denied = resolve_yinyang(engine, creation.name, arm=False)
    assert denied["success"] is False
    assert "行动者" in denied.get("error", "")
    assert monster.current_hp == hp_before
    assert creation.actions_used_this_round == 0


def test_creations_do_not_inherit_caster_build():
    engine, player, _, _ = _engine()
    player.dao_wen["庇护"] = DaoWenInstance(
        DaoWen(name="庇护", formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=0, x_free=True)
    player.preferences = ["痛苦的偏爱", "时间的偏爱"]
    player.relics = [Relic(name="测试遗物", effect="不应继承")]
    player.artifacts = ["测试法器"]

    result = _cast(engine, x=2)
    assert result["success"] is True, result
    for creation in engine.state.temp_friends:
        _assert_minimal_creation(creation, player)


def test_monster_call_adds_x_minimal_creations_to_enemy_side():
    engine, _, monster, _ = _engine(actor_is_monster=True)
    enemies_before = len(engine.state.enemies)
    creations = engine.combat._spawn_huhuan_creations(monster, 3)
    assert len(creations) == 3
    assert len(engine.state.enemies) == enemies_before + 3
    assert engine.state.enemies[-3:] == creations
    assert all(creation not in engine.state.temp_friends for creation in creations)
    for creation in creations:
        _assert_minimal_creation(creation, monster)


def test_repeated_casts_append_distinct_units_x_per_call():
    engine, _, monster, _ = _engine(actor_is_monster=True)
    first = engine.combat._spawn_huhuan_creations(monster, 2)
    second = engine.combat._spawn_huhuan_creations(monster, 3)
    assert len(first) == 2 and len(second) == 3
    assert not ({entity.runtime_id for entity in first}
                & {entity.runtime_id for entity in second})
    assert len({entity.name for entity in first + second}) == 5


def test_no_creation_on_caster_death_without_casting():
    engine, player, _, _ = _engine()
    player.current_hp = 0
    player.is_alive = False
    engine.combat._on_entity_death(player, ctx={})
    assert engine.state.temp_friends == []


def test_call_does_not_consume_last_hit_points():
    engine, player, _, _ = _engine()
    player.current_hp = 1
    result = _cast(engine, x=3)
    assert result["success"] and player.is_alive and player.current_hp == 1
    assert len(engine.state.temp_friends) == 3


def test_all_creations_disperse_at_battle_end():
    engine, player, monster, _ = _engine()
    result = _cast(engine, x=3)
    assert result["success"] is True, result
    assert len(engine.state.temp_friends) == 3
    monster.current_hp = 0
    monster.is_alive = False
    ended = engine.execute_action("battle_end", {})
    assert ended["success"] is True, ended
    assert engine.state.temp_friends == []


def test_discover_from_summon_then_cast():
    """2026-12-21：呼唤已转为普通后天，不再由【召唤】衍生；持有后走普通 use_daowen 发动。"""
    from engine import derivatives
    engine, player, _, _ = _engine()
    del player.dao_wen["呼唤"]
    assert derivatives.is_derivative("呼唤") is False
    assert "呼唤" not in derivatives.pool_of("召唤")
    # 未持有【呼唤】时不能发动；经普通后天途径持有后，不占页豁免（普通后天占1页）。
    assert _cast(engine, x=2)["success"] is False
    player.dao_wen["呼唤"] = DaoWenInstance(
        DaoWen(name="呼唤", formula="", cost_type="",
               cost_formula="", effect_formula="创造 X 个1/6造物为你而战。"),
        x_value=0, x_free=True)
    core_before = engine.state.resonance_core
    ap_before = engine.state.attribute_points
    assert _cast(engine, x=2)["success"] is True
    assert len(engine.state.temp_friends) == 2
    assert player.blood_limit == 200 and player.actions_used_this_round == 1
    assert engine.state.resonance_core == core_before
    assert engine.state.attribute_points == ap_before
    assert "呼唤" in player.acquired_daowen


def test_legacy_name_is_read_only_not_a_second_ability():
    engine, player, _, _ = _engine()
    player.dao_wen["分裂"] = player.dao_wen.pop("呼唤")
    old = player.dao_wen["分裂"].dao_wen
    old.name, old.cost_type, old.cost_formula = "分裂", "生命", "3X"
    assert engine._migrate_legacy_xuezhai_names()
    assert "分裂" not in player.dao_wen and "呼唤" in player.dao_wen
    assert not old.cost_formula and not old.cost_type
    assert not engine._migrate_legacy_xuezhai_names()
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("分裂", 2)
