"""【借尸】到期回滚：当前生命/法力、账本/反应及死亡/救赎边界。"""
from unittest.mock import patch

from engine.combat import CombatEngine
from engine.consumables import make_wing_item
from engine.dice import DiceEngine
from engine.models import Entity, GameState, Relic, StatusEffect


def _player_arena(*, hp=21, current_mana=7):
    player = Entity(
        "借尸者", "轮回者", blood_limit=100, current_hp=hp,
        mana_limit=20, current_mana=current_mana,
        speed_limit=3, current_speed=3, attack_count=1, attack_power=1,
    )
    enemy = Entity("旁观怪", "怪物", blood_limit=100, current_hp=100,
                   mana_limit=10, current_mana=10, speed_limit=1,
                   current_speed=1, attack_count=1, attack_power=1)
    corpse = Entity(
        "高限尸体", "怪物", blood_limit=120, current_hp=0,
        mana_limit=40, current_mana=0, speed_limit=6, current_speed=0,
        attack_count=6, attack_power=40, is_alive=False,
    )
    state = GameState(phase="in_combat", combat_subphase="player_actions", current_round=1)
    state.player = player
    state.enemies = [enemy]
    state.dead_monsters = [corpse]
    combat = CombatEngine(state, DiceEngine())
    return state, combat, player, enemy, corpse


def _borrow(combat, caster, target, corpse, *, duration=1):
    return combat.apply_daowen_effect(
        "借尸",
        {"x": duration, "duration": duration, "borrow_corpse_name": corpse.name},
        caster,
        target,
    )


def _expire_borrow(combat, entity):
    expired = entity.tick_status_effects()
    assert "借尸" in expired
    return combat._settle_daowen_status_expiry(entity, expired)


def test_jieshi_expiry_restores_current_resources_without_loss_side_effects():
    state, combat, player, enemy, corpse = _player_arena()
    # 噬血与血翼都订阅真实失血；恢复借用快照本身不应被误判为另一笔失血。
    player.add_status(StatusEffect(name="噬血", value=1, remaining_rounds=-1, source="test"))
    player.add_status(StatusEffect(name="脆弱", value=2, remaining_rounds=3, source="test"))
    wing = make_wing_item("血翼")
    wing.current_uses = 1
    wing.progress = 7
    state.consumables.append(wing)
    state.relics.append(Relic("回锋刀", ""))
    player.hp_lost_this_round = 3
    player.hp_lost_this_battle = 9
    player._hp_loss_events = [{"amount": 3, "source": "prior_loss"}]
    player.total_healed = 17
    before_events = list(player._hp_loss_events)
    panel_before = (player.speed_limit, player.current_speed,
                    player.attack_count, player.attack_power)

    _borrow(combat, player, player, corpse)
    assert (player.blood_limit, player.current_hp, player.mana_limit, player.current_mana) == (
        120, 120, 40, 40)
    assert (player.speed_limit, player.current_speed,
            player.attack_count, player.attack_power) == panel_before

    with (patch.object(combat, "_fire_after_life_lost",
                       wraps=combat._fire_after_life_lost) as after_life_lost,
          patch.object(combat, "on_mana_changed",
                       wraps=combat.on_mana_changed) as mana_changed):
        _expire_borrow(combat, player)

    assert (player.blood_limit, player.current_hp, player.mana_limit, player.current_mana) == (
        100, 21, 20, 7)
    assert (player.speed_limit, player.current_speed,
            player.attack_count, player.attack_power) == panel_before
    assert after_life_lost.call_count == 0, "快照回滚不是新的失血反应窗口"
    assert mana_changed.call_count == 0, "快照回滚不是规则性的法力获得/支付"
    assert player.hp_lost_this_round == 3
    assert player.hp_lost_this_battle == 9
    assert player._hp_loss_events == before_events
    assert player.total_healed == 17, "回滚不可伪造一笔噬血回复/癌变进度"
    assert wing.progress == 7, "回滚不可增加血翼的累计失血进度"
    assert player.get_status_value("脆弱") == 2, "快照回滚不应消费下次真实失血的脆弱层数"
    assert player.is_alive and enemy.is_alive
    assert not hasattr(player, "_jieshi_snapshot")


def test_jieshi_borrow_is_absolute_resource_sync_not_loss_or_payment():
    state, combat, player, target, corpse = _player_arena()
    corpse.blood_limit, corpse.mana_limit = 1, 2
    target.current_hp = 80
    target.add_status(StatusEffect(name="脆弱", value=2, remaining_rounds=3, source="test"))
    target.hp_lost_this_round = target.hp_lost_this_battle = 6
    target._hp_loss_events = [{"amount": 6, "source": "before"}]
    before_loss_events = list(target._hp_loss_events)

    with (patch.object(combat, "_fire_after_life_lost",
                       wraps=combat._fire_after_life_lost) as after_life_lost,
          patch.object(combat, "on_mana_changed",
                       wraps=combat.on_mana_changed) as mana_changed):
        _borrow(combat, player, target, corpse)

    assert (target.blood_limit, target.current_hp, target.mana_limit,
            target.current_mana) == (1, 1, 2, 2)
    assert after_life_lost.call_count == 0
    assert mana_changed.call_count == 0
    assert target.get_status_value("脆弱") == 2
    assert (target.hp_lost_this_round, target.hp_lost_this_battle) == (6, 6)
    assert target._hp_loss_events == before_loss_events


def test_jieshi_expiry_never_restores_hp_after_target_dies():
    _state, combat, player, _enemy, corpse = _player_arena()
    _borrow(combat, player, player, corpse)
    assert player.current_hp == 120

    death = combat._raw_hp_loss(player, player.current_hp, ctx={
        "timing": "player_action", "source": "测试致死失血", "source_type": "test",
        "actor": player, "target": player, "mechanic": "hp_loss",
        "subtype": "test_death", "amount": player.current_hp, "tags": {"test"},
    })
    assert death["died"]
    assert player.current_hp == 0 and not player.is_alive
    assert player._death_triggers_emitted
    dead_count = sum(entity is player for entity in combat.state.dead_monsters)
    assert dead_count == 1

    _expire_borrow(combat, player)

    assert player.current_hp == 0 and not player.is_alive, "状态到期不能复活已死亡目标"
    assert player._death_triggers_emitted
    assert sum(entity is player for entity in combat.state.dead_monsters) == dead_count


def test_jieshi_expiry_restores_all_saved_fields_before_redemption_check():
    state, combat, caster, _enemy, corpse = _player_arena()
    monster = Entity(
        "低血借尸怪", "怪物", blood_limit=100, current_hp=20,
        mana_limit=12, current_mana=4, speed_limit=2, current_speed=1,
        attack_count=1, attack_power=1, mutation_count=49,
    )
    state.enemies.append(monster)
    panel_before = (monster.speed_limit, monster.current_speed,
                    monster.attack_count, monster.attack_power)

    _borrow(combat, caster, monster, corpse)
    assert (monster.blood_limit, monster.current_hp, monster.mana_limit,
            monster.current_mana) == (120, 120, 40, 40)
    assert (monster.speed_limit, monster.current_speed,
            monster.attack_count, monster.attack_power) == panel_before
    assert not state.pending_redemption

    effects = _expire_borrow(combat, monster)

    assert (monster.blood_limit, monster.current_hp, monster.mana_limit,
            monster.current_mana) == (100, 20, 12, 4)
    assert (monster.speed_limit, monster.current_speed,
            monster.attack_count, monster.attack_power) == panel_before
    assert monster.departure_reason == "救赎"
    assert [effect["type"] for effect in effects] == ["jieshi_expired", "redemption"]


def test_jieshi_expiry_keeps_snapshot_while_redemption_is_pending():
    state, combat, caster, _enemy, corpse = _player_arena()
    monster = Entity(
        "待决借尸怪", "怪物", blood_limit=100, current_hp=20,
        mana_limit=12, current_mana=4, speed_limit=2, current_speed=1,
        attack_count=1, attack_power=1, mutation_count=49,
    )
    state.enemies.append(monster)
    _borrow(combat, caster, monster, corpse)
    state.pending_redemption_candidates = [{"runtime_id": monster.runtime_id, "force": False}]
    borrowed_fields = (monster.blood_limit, monster.current_hp,
                       monster.mana_limit, monster.current_mana)
    snapshot = dict(monster._jieshi_snapshot)

    effects = combat._settle_daowen_status_expiry(monster, ["借尸"])

    assert effects == []
    assert (monster.blood_limit, monster.current_hp,
            monster.mana_limit, monster.current_mana) == borrowed_fields
    assert monster._jieshi_snapshot == snapshot, "救赎待决期间继续保留尚未应用的快照"
