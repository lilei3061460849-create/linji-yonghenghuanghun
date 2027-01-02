# 层级：实现层
"""返工第二轮：补齐时机 + 效果记来源（先写会失败的测试，再改引擎）。

覆盖任务清单的三条：
一、回始／回终／敌回终／行动开始／行动完毕／命零／进场／离场／状态获得／状态到期，
    都能在数据里挂触发；非道纹引起的事（回合节点、到期扣血）也走结算单和账本。
二、每个效果记录是谁造成的；触发产生的效果，来源＝触发者；互相反弹时同一条监听
    在一次原始结算里最多触发一次。
三、上述触发造成的改动，倒回一次能还原。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
ENGINE_V2 = ROOT / "engine_v2"
SAMPLES = ENGINE_V2 / "data" / "samples"
TRIGGERS = json.loads((SAMPLES / "trial_triggers.json").read_text(encoding="utf-8"))
BLOCKS = json.loads((SAMPLES / "trial_abilities.json").read_text(encoding="utf-8"))


def make_char(uid: str, name: str, *, faction="A", mana=20, blood=30, hp=20,
              cooldown=5) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana, cooldown=cooldown,
    )


def make_game(specs, *, abilities=None, seed=11) -> Game:
    """specs: [(名字, 阵营)] 或 [(名字, 阵营, 初始命)]。"""
    chars = []
    for index, spec in enumerate(specs):
        name, faction = spec[0], spec[1]
        hp = spec[2] if len(spec) > 2 else 20
        chars.append(make_char(f"c{index}", name, faction=faction, hp=hp))
    game = Game(chars, Registry(), seed=seed)
    for char in chars:
        race = game.registry.race(char.race_key)
        if race.innate is not None:
            relic = game.registry.relic(race.innate)
            game.basic.grant_relic(char, relic.key, relic.durability, who="世界", what="出生自带")
        for key in (abilities or {}).get(char.name, []):
            game.basic.grant_ability(char, key, "acquired", who="世界", what="持有能力")
    return game


def install_all(game: Game) -> None:
    for entry in BLOCKS["entries"] + TRIGGERS["entries"]:
        game.registry.install_ability(entry)


def give(game: Game, char: Character, *keys: str) -> None:
    for key in keys:
        game.basic.grant_ability(char, key, "acquired", who="世界", what="试验能力")


def act(game: Game, char: Character, key: str, x: int, targets, *, params=None):
    game.basic.gain_action(char, 1, what="测试补出手")
    return game.use_ability(char, key, x, targets, params=params)


def event_sheets(game: Game, event: str):
    return [s for s in game.sheets if s.kind == "event" and s.event == event]


# ============================================================ 二、效果记来源
def test_effect_knows_who_caused_it():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    sheet = act(game, a, "dmg_square", 1, [b])
    assert sheet.effects and sheet.effects[0].source_uid == a.uid, "效果要记下是谁造成的"


def test_mutual_reflect_stops_after_each_listener_fires_once():
    """A 打 B 4 点，双方都有反伤：B 掉 4，A 掉 4，B 再掉 4，然后停。"""
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"], "乙": []})
    install_all(game)
    a, b = game.characters
    give(game, a, "trial_thorns")
    give(game, b, "trial_thorns")
    give(game, a, "trial_square_hit")
    game.begin_round()
    act(game, a, "trial_thorns", 4, [a])
    act(game, b, "trial_thorns", 4, [b])
    act(game, a, "trial_square_hit", 2, [b])          # 4 点伤害
    assert (20 - b.hp, 20 - a.hp) == (8, 4), "互相反弹：各弹一次就停，不能自己弹自己"


def test_trigger_effect_source_is_the_triggerer():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    install_all(game)
    a, b = game.characters
    give(game, b, "trial_thorns")
    give(game, a, "trial_square_hit")
    game.begin_round()
    act(game, b, "trial_thorns", 4, [b])
    sheet = act(game, a, "trial_square_hit", 1, [b])
    reflected = [e for e in sheet.effects if e.kind == "damage" and e.target is a]
    assert reflected, "反伤要把攻击者列为目标"
    assert reflected[0].source_uid == b.uid, "触发产生的效果，来源＝触发者"


# ============================================================ 一、补时机
def test_round_end_trigger_heals_its_owner():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    install_all(game)
    a, b = game.characters
    give(game, b, "trial_roundend_heal")
    game.begin_round()
    act(game, b, "trial_roundend_heal", 3, [b])
    game.basic.change_hp(b, -6, who="世界", what="试验前先掉血")
    hp = b.hp
    game.end_round()
    assert b.hp == hp + 3, "回终回血：有触发、有结算单"
    assert event_sheets(game, "round.end"), "回终要开一张事件结算单"


def test_enemy_turn_end_trigger_drains_the_enemy():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={})
    install_all(game)
    a, b = game.characters
    give(game, a, "trial_enemy_end_drain")
    game.begin_round()
    act(game, a, "trial_enemy_end_drain", 2, [a])
    hp_b, hp_a = b.hp, a.hp
    game.open_turn(b)
    game.close_turn(b)                 # 敌对的乙行动完毕 → 甲触发
    assert b.hp == hp_b - 2, "敌回终扣血：扣的是行动完毕的那个敌人"
    assert a.hp == hp_a, "不该扣到自己人"


def test_enemy_turn_end_does_not_fire_for_friendly_turns():
    game = make_game([("甲", "A"), ("乙", "A")], abilities={})
    install_all(game)
    a, b = game.characters
    give(game, a, "trial_enemy_end_drain")
    game.begin_round()
    act(game, a, "trial_enemy_end_drain", 2, [a])
    hp_b = b.hp
    game.open_turn(b)
    game.close_turn(b)
    assert b.hp == hp_b, "同阵营不算敌对"


def test_death_trigger_fires_once_and_spares_its_owner():
    game = make_game([("甲", "A"), ("乙", "B"), ("丙", "B")], abilities={})
    install_all(game)
    a, b, c = game.characters
    give(game, a, "trial_death_burst")
    game.begin_round()
    act(game, a, "trial_death_burst", 2, [a])
    game.basic.change_hp(a, -20, who="世界", what="打到命零")
    game.judge_deaths()
    assert not a.alive and a.hp == 0
    assert b.hp == 18 and c.hp == 18, "命零时触发：其他角色各掉 2"
    assert len(event_sheets(game, "hp.zero")) == 1, "同一次命零只触发一次"


def test_status_expire_trigger_runs_on_a_sheet_and_can_hurt_its_owner():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={})
    install_all(game)
    a, b = game.characters
    give(game, a, "trial_expire_burn")
    game.begin_round()
    act(game, a, "trial_expire_burn", 2, [b])      # 乙获得持续1的焦痕
    hp_b = b.hp
    game.open_turn(b)
    game.close_turn(b)                             # 行动完毕 → 持续 1→0 → 到期
    assert b.hp == hp_b - 2, "状态到期时触发"
    assert event_sheets(game, "status.expire"), "到期扣血也要开结算单"
    assert any("焦痕" in str(change.after) or "焦痕" in change.what
               for change in game.ledger.changes), "到期扣血要落在账本上"


def test_turn_begin_enter_and_status_gain_triggers_are_available():
    """行动开始、进场、状态获得三个时机：数据里挂上就能动（这里都用回血验证）。"""
    game = make_game([("甲", "A")], abilities={})
    install_all(game)
    a = game.characters[0]
    game.registry.install_ability({
        "key": "trial_watch",
        "name": "试验·旁听",
        "text": "试验·旁听：获得时回 1；行动开始时回 1；进场时回 1。",
        "timing": "active",
        "cost": [{"resource": "mana", "expr": "0"}, {"resource": "action", "expr": "0"}],
        "target": {"mode": "explicit", "count": "1"},
        "duration": None,
        "ops": [{"op": "add_status", "kind": "旁听", "remains": "inf", "listen": [
            {"on": "turn.begin", "do": [
                {"action": "add_effect", "kind": "heal", "target": "listener_owner", "amount": 1}]},
            {"on": "enter", "do": [
                {"action": "add_effect", "kind": "heal", "target": "listener_owner", "amount": 1}]},
            {"on": "status.gain", "when": {"subject_is_owner": True}, "do": [
                {"action": "add_effect", "kind": "heal", "target": "listener_owner", "amount": 1}]},
        ]}],
    })
    give(game, a, "trial_watch")
    act(game, a, "trial_watch", 1, [a])             # 状态获得 → 回 1
    game.basic.change_hp(a, -10, who="世界", what="试验前先掉血")
    hp = a.hp
    game.begin_round()                              # 进场 → 回 1
    game.open_turn(a)                               # 行动开始 → 回 1
    marks = {s.event for s in game.sheets if s.kind == "event"}
    assert {"status.gain", "enter", "turn.begin"} <= marks, f"事件点没齐：{marks}"
    assert a.hp == hp + 2


def test_round_begin_and_leave_triggers_are_available():
    """回始、离场两个时机：数据里挂上就能动。"""
    game = make_game([("甲", "A"), ("乙", "B")], abilities={})
    install_all(game)
    a, b = game.characters
    game.registry.install_ability({
        "key": "trial_watch2",
        "name": "试验·守夜",
        "text": "试验·守夜：回合开始回 1；离场时其他人各掉 1。",
        "timing": "active",
        "cost": [{"resource": "mana", "expr": "0"}, {"resource": "action", "expr": "0"}],
        "target": {"mode": "explicit", "count": "1"},
        "duration": None,
        "ops": [{"op": "add_status", "kind": "守夜", "remains": "inf", "listen": [
            {"on": "round.begin", "do": [
                {"action": "add_effect", "kind": "heal", "target": "listener_owner", "amount": 1}]},
            {"on": "leave", "when": {"subject_is_owner": True}, "do": [
                {"action": "add_effect", "kind": "damage", "target": "all_others", "amount": 1}]},
        ]}],
    })
    give(game, a, "trial_watch2")
    act(game, a, "trial_watch2", 1, [a])
    game.basic.change_hp(a, -5, who="世界", what="试验前先掉血")
    hp_a, hp_b = a.hp, b.hp
    game.begin_round()
    assert a.hp == hp_a + 1, "回始要能挂触发"
    game.basic.change_hp(a, -a.hp, who="世界", what="打到命零")
    game.judge_deaths()
    assert b.hp == hp_b - 1, "离场要能挂触发"


# ================================================ 触发也要能被平分、被挡下
def test_triggered_damage_can_be_split_by_spread_group():
    """状态到期造成的伤害，照样被平分组各分一半。"""
    game = make_game([("甲", "A"), ("乙", "B"), ("丙", "B")], abilities={"甲": ["spread_group"]})
    install_all(game)
    a, b, c = game.characters
    give(game, a, "trial_expire_burn")
    game.begin_round()
    act(game, a, "spread_group", 2, [b, c])        # 乙、丙同组
    act(game, a, "trial_expire_burn", 2, [b])      # 乙获得持续1的焦痕（到期掉 2）
    hp_b, hp_c = b.hp, c.hp
    game.open_turn(b)
    game.close_turn(b)                             # 到期触发 → 2 点被平分
    assert (hp_b - b.hp, hp_c - c.hp) == (1, 1), "触发伤害被平分组各分 1"


def test_triggered_damage_can_be_blocked():
    """状态到期造成的伤害，也能被格挡挡下。"""
    game = make_game([("甲", "A"), ("乙", "B")], abilities={})
    install_all(game)
    a, b = game.characters
    give(game, a, "trial_expire_burn")
    give(game, b, "trial_block")
    game.begin_round()
    act(game, b, "trial_block", 2, [b])            # 乙挡 2
    act(game, a, "trial_expire_burn", 2, [b])      # 到期掉 2
    hp_b = b.hp
    game.open_turn(b)
    game.close_turn(b)
    assert b.hp == hp_b, "2 点全被格挡吃掉"


# ============================================================ 三、倒回
def test_rewind_undoes_triggered_changes():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    install_all(game)
    a, b = game.characters
    give(game, b, "trial_roundend_heal")
    game.begin_round()
    act(game, b, "trial_roundend_heal", 3, [b])
    game.end_round()                                # 回终回血 3
    healed = b.hp
    assert healed > 20
    game.rewind_to_round_start()
    assert b.hp == 20, "触发造成的改动能还原"


# ==================================================== 结构：时机只写在数据里
def test_all_required_events_are_registered():
    from engine_v2.registry import EVENTS

    required = {
        "round.begin", "round.end", "turn.begin", "turn.end", "enemy.turn.end",
        "hp.zero", "enter", "leave", "status.gain", "status.expire",
    }
    assert required <= set(EVENTS)


def test_trigger_data_only_uses_registered_events():
    from engine_v2.registry import EVENTS

    for entry in TRIGGERS["entries"]:
        game = Game([make_char("c0", "甲")], Registry())
        spec = game.registry.install_ability(entry)      # 数据对不上就抛错
        for op in spec.ops:
            for item in op.get("listen", ()):
                assert item["on"] in EVENTS


def test_engine_still_has_no_ability_specific_names():
    registry = Registry()
    forbidden = set(registry.abilities) | {"spread", "shared_cost", "resonance_core"}
    offenders = []
    for path in sorted(ENGINE_V2.glob("*.py")):
        if path.name == "acceptance.py":
            continue
        text = path.read_text(encoding="utf-8")
        for name in forbidden:
            if name in text:
                offenders.append(f"{path.name}: {name}")
    assert not offenders, "引擎里出现某个能力的专用记号：" + "; ".join(offenders)
