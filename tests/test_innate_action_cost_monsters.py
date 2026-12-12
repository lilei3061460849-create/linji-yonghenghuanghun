"""先天道纹的出手记账在怪物阶段与条文同口径（2026-12-02 用户裁定，任何角色一致）。

* 【聚能】X 支付 **2X 次出手**：怪物剩余出手不足以一次付清时 prepare 不公布，发动后记 2X。
* 【召唤】X **不占出手**（只付法力 2X）：发动后出手记账不变，同一回合剩余出手照常可用。
"""
from engine.api import GameEngine
from engine.models import Entity

from tests.setup_support import grant_extra_actions
from tests.test_resource_daowen import _give

INNATE_ONLY = ("聚能", "召唤", "阴阳")


def _engine(monster_mana=0, monster_speed=1, monster_mana_limit=10):
    engine = GameEngine(autosave=False)
    player = Entity("轮回者", "轮回者", blood_limit=80, current_hp=80,
                    mana_limit=100, current_mana=100, speed_limit=3, current_speed=3)
    monster = Entity("甲", "怪物", blood_limit=60, current_hp=60,
                     mana_limit=max(monster_mana_limit, 1), current_mana=monster_mana,
                     speed_limit=monster_speed, current_speed=monster_speed)
    engine.state.player = player
    engine.state.enemies = [monster]
    engine.state.friends = []
    engine.state.employees = []
    engine.state.temp_friends = []
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.combat._bind_existing_hp_hooks()
    return engine, player, monster


def _only(entity, *names):
    entity.dao_wen.clear()
    for name in names:
        _give(entity, name)


def _resolve(engine, prepared, monster, dao=None, attack=False):
    actor = next(a for a in prepared["actors"] if a["monster"] == monster.name)
    choice = {"actor_ref": actor["actor_ref"], "daowen": dao, "attack_actions": []}
    if attack:
        hits = [{"target_ref": "player:0", "dodge": False, "parry": False, "blood_shadow": False,
                 "spell_choices": {"before": {}, "after": {}}, "damage": monster.attack_power}
                for _ in range(actor["base_hits_per_attack"])]
        choice["attack_actions"] = [{"hits": hits} for _ in range(actor["base_attack_actions"])]
    return engine.combat.resolve_monster_phase([choice], prepared)


def test_monster_juneng_pays_2x_actions():
    engine, _, monster = _engine(monster_mana=2, monster_mana_limit=10)
    _only(monster, "聚能")
    grant_extra_actions(monster, 1)                 # 预算 1+1 = 2 → 恰好付 X=1
    prepared = engine.combat.prepare_monster_phase()
    actor = next(a for a in prepared["actors"] if a["monster"] == "甲")
    option = next(o for o in actor["daowen_options"] if o["name"] == "聚能")
    assert option["x"] == 1, "预算 2 → 聚能 X 上限 1（每次 2X 出手）"

    results = _resolve(engine, prepared, monster, dao={"name": "聚能"})

    assert results[0]["daowen_activated"] == "聚能", results
    assert monster.actions_used_this_round == 2, "【聚能】X=1 付 2 次出手（怪物同口径）"
    assert monster.current_mana > 0


def test_monster_juneng_not_offered_when_one_action_cannot_cover_2x():
    engine, _, monster = _engine(monster_mana=2, monster_mana_limit=10)
    _only(monster, "聚能")
    # 基础出手 1：付不起 X=1 的 2 出手 → 不得公布，否则驱动方每次挑中都被拒/跳过。
    prepared = engine.combat.prepare_monster_phase()
    actor = next((a for a in prepared["actors"] if a["monster"] == "甲"), None)
    if actor is not None:
        assert "聚能" not in {o["name"] for o in actor["daowen_options"]}, actor["daowen_options"]


def test_monster_zhaohuan_costs_zero_actions():
    engine, _, monster = _engine(monster_mana=4)
    _only(monster, "召唤")
    monster.mana_limit, monster.current_mana = 4, 4
    prepared = engine.combat.prepare_monster_phase()
    actor = next(a for a in prepared["actors"] if a["monster"] == "甲")
    option = next(o for o in actor["daowen_options"] if o["name"] == "召唤")
    assert option["x"] == 2, "法力 4 → 召唤 X 上限 2（法力 2X）"

    results = _resolve(engine, prepared, monster, dao={"name": "召唤"})

    assert results[0]["daowen_activated"] == "召唤", results
    assert monster.actions_used_this_round == 0, "【召唤】不占出手"
    assert monster.current_mana == 0
    assert [e.name for e in engine.state.enemies if e.entity_type == "造物"] == ["甲·胚兽"]
    creation = next(e for e in engine.state.enemies if e.entity_type == "造物")
    assert (creation.mana_limit, creation.blood_limit) == (0, 12)
    assert creation.speed_limit == 0
    assert set(INNATE_ONLY) <= set(creation.dao_wen), "胚兽天生持有先天道纹"

    # 同一回合：召唤没花掉出手——剩余出手仍等于完整预算（2026-12-09 攻击流程删除，
    # 剩余出手只能再走一手道纹；本夹具双召唤后法力为0，场面上已无可支付的行动）。
    assert monster.actions_used_this_round == 0
    assert engine.combat.single_round_action_count(monster) == 1


def test_monster_summon_allocation_is_advertised_and_honored():
    engine, _, monster = _engine(monster_mana=6)
    _only(monster, "召唤")
    prepared = engine.combat.prepare_monster_phase()
    option = prepared["actors"][0]["daowen_options"][0]
    assert "creation_mana_limit" in option["extra_choice_schema"]
    _resolve(engine, prepared, monster, dao={"name": "召唤", "creation_mana_limit": 1})
    creation = next(e for e in engine.state.enemies if e.entity_type == "造物")
    assert (creation.mana_limit, creation.blood_limit) == (1, 6)


def test_monster_submission_provides_distinct_mingmie_choices():
    from engine.models import Relic
    from engine.monster_phase_submit import daowen_submission
    engine, _, monster = _engine()
    _only(monster, '明灭')
    engine.state.relics = [Relic('甲'), Relic('甲'), Relic('乙', tags=['偏执'])]
    prepared = engine.combat.prepare_monster_phase()
    option = prepared['actors'][0]['daowen_options'][0]
    dao = daowen_submission(option, target_ref='player:0')
    assert len(set(dao['relic_names'])) == dao['x'] == 2
    _resolve(engine, prepared, monster, dao=dao)
    assert [r.enabled for r in engine.state.relics] == [False, False, True]
    assert monster.current_hp == 36


def test_monster_yinyang_can_use_all_mana_and_consumes_control_per_hit():
    from engine.daowen import DaoWenEngine
    engine, player, monster = _engine(monster_mana=4)
    _only(monster, '阴阳')
    calc = DaoWenEngine.calculate_caozuo(4, monster)
    engine.combat.apply_daowen_effect('操纵', calc, player, monster)
    prepared = engine.combat.prepare_monster_phase()
    assert prepared['actors'][0]['daowen_options'][0]['max_x'] == 4
    _resolve(engine, prepared, monster, dao={'name': '阴阳', 'target_ref': 'player:0',
             'controller_ref': 'player:0', 'dodge': False, 'blood_shadow': False})
    assert monster.current_mana == 0 and player.current_hp == 64
    assert not monster.has_status('操纵')
