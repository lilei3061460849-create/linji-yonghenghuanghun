"""凡庸复用法术中断指纹时不能让自己的计数造成假进展。"""
from types import SimpleNamespace

from engine.models import Entity
from tests.setup_support import grant_extra_actions
from engine.spell_execution import battlefield_fingerprint


def test_mediocrity_fingerprint_ignores_only_own_clock():
    actor = Entity(name="角色", entity_type="轮回者", blood_limit=100, current_hp=100)
    enemy = Entity(name="目标", entity_type="怪物", blood_limit=100, current_hp=100)
    engine = SimpleNamespace(state=SimpleNamespace(player=actor, enemies=[enemy]))
    before = battlefield_fingerprint(engine, exclude_mediocrity=True)
    actor.no_action_rounds += 1
    enemy.no_damage_rounds += 1
    assert battlefield_fingerprint(engine, exclude_mediocrity=True) == before
    enemy.shield += 1
    assert battlefield_fingerprint(engine, exclude_mediocrity=True) != before


def test_spell_fingerprint_still_tracks_existing_counters():
    actor = Entity(name="角色", entity_type="轮回者", blood_limit=100, current_hp=100)
    engine = SimpleNamespace(state=SimpleNamespace(player=actor))
    before = battlefield_fingerprint(engine)
    actor.no_action_rounds += 1
    assert battlefield_fingerprint(engine) != before


def test_mediocrity_five_no_change_rounds_and_reset():
    from tests.test_redemption_and_setup import _engine, _ready_combat
    engine = _ready_combat(_engine("mediocrity_new_tick"))
    actor = engine.state.player
    actor.no_net_change_rounds = 3
    actor.net_change_this_round = True
    assert engine.combat._tick_mediocrity_counters(actor) is None
    assert actor.no_net_change_rounds == 0
    actor.net_change_this_round = False
    for _ in range(4):
        assert engine.combat._tick_mediocrity_counters(actor) is None
    assert "连续五回合" in engine.combat._tick_mediocrity_counters(actor)


def _ensure_juneng(actor):
    from engine.models import DaoWen, DaoWenInstance
    if "聚能" not in actor.dao_wen:
        actor.dao_wen["聚能"] = DaoWenInstance(
            DaoWen(name="聚能", formula="", cost_type="", cost_formula="", effect_formula=""))


def test_mediocrity_tracks_real_focus_without_crediting_other_actor():
    from tests.test_redemption_and_setup import _engine, _ready_combat
    engine = _ready_combat(_engine("mediocrity_new_focus"))
    actor = engine.state.player
    # 夹具的"只留偏好道纹"旁路会清掉出生自带的【聚能】，这里显式补回。
    _ensure_juneng(actor)
    grant_extra_actions(actor, 1)  # 裁定 B 后【聚能X】付 2X 出手：预算抬到 2 才付得起 X=1
    actor.current_mana = 1
    monster = Entity(name="未行动怪", entity_type="怪物", blood_limit=100, current_hp=100,
                     attack_count=1, attack_power=1)
    engine.state.enemies[:] = [monster]
    actor.net_change_this_round = False
    # 旧【focus】入口已随【聚能】迁移删除（Issue #150）；改用现行道纹
    # 【聚能】：支付 2X 次出手换法力与速度（2026-12-02），是真的战场净变化。
    result = engine.execute_action("use_daowen", {"daowen_name": "聚能", "x": 1})
    assert result["success"], result
    assert actor.net_change_this_round
    assert not monster.net_change_this_round


def test_mediocrity_empty_focus_does_not_count_as_progress():
    from tests.test_redemption_and_setup import _engine, _ready_combat
    engine = _ready_combat(_engine("mediocrity_empty_focus"))
    actor = engine.state.player
    _ensure_juneng(actor)
    grant_extra_actions(actor, 1)  # 同上：预算抬到 2
    actor.current_mana = actor.mana_limit   # 法力已满：聚能换不到任何东西
    actor.current_speed = actor.speed_limit  # 速度也满：2026-12-02 起聚能还给速度，满了才算"换不到任何东西"
    actor.net_change_this_round = False
    result = engine.execute_action("use_daowen", {"daowen_name": "聚能", "x": 1})
    assert result["success"], result
    assert not actor.net_change_this_round, "法力已满的聚能不算战场净变化"


def test_monster_action_credits_monster_not_player():
    from tests.test_monster_phase_transaction import _arena
    engine, monster, prepared = _arena()
    actor = prepared["result"]["actors"][0]
    monster.net_change_this_round = False
    engine.state.player.net_change_this_round = False
    option = next(d for d in actor["daowen_options"] if d["name"] == "烁金")
    choice = {"actor_ref": actor["actor_ref"],
              "daowen": {"name": "烁金", "dodge": False, "blood_shadow": False,
                          "trigger_spell_choices": {}, "target_ref": "player:0"},
              "attack_actions": []}
    result = engine.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"], "choices": [choice]})
    assert result["success"], (result, option)
    assert monster.net_change_this_round
    assert not engine.state.player.net_change_this_round
