# 层级：实现层
"""小样返工：四个实测 bug + 通用触发机制的三条硬约束。

先写会失败的测试，再改引擎。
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
TRIALS = json.loads((ENGINE_V2 / "data" / "samples" / "trial_abilities.json").read_text(encoding="utf-8"))


def make_char(uid: str, name: str, *, mana=20, blood=30, hp=20, cooldown=5) -> Character:
    return Character(
        uid,
        name,
        race_key="race_microlight",
        faction_key="A",
        mana_limit=mana,
        blood_limit=blood,
        hp=hp,
        mana=mana,
        cooldown=cooldown,
    )


def make_game(names, *, abilities=None, seed=11) -> Game:
    chars = [make_char(f"c{i}", name) for i, name in enumerate(names)]
    game = Game(chars, Registry(), seed=seed)
    for char in chars:
        race = game.registry.race(char.race_key)
        if race.innate is not None:
            relic = game.registry.relic(race.innate)
            game.basic.grant_relic(char, relic.key, relic.durability, who="世界", what="出生自带")
        for key in (abilities or {}).get(char.name, []):
            game.basic.grant_ability(char, key, "acquired", who="世界", what="持有能力")
    return game


def act(game: Game, char: Character, key: str, x: int, targets, *, params=None):
    game.basic.gain_action(char, 1, what="测试补出手")
    return game.use_ability(char, key, x, targets, params=params)


def core_of(char: Character) -> int:
    return [r.durability for r in char.relics if r.key == "resonance_core"][0]


# ------------------------------------------------------------ bug 1：平分取整
def test_spread_split_rounds_each_share_up():
    """波及 9 点两人分：每份各自向上取整 → 5/5（不是 4/5）。"""
    game = make_game(["甲", "乙", "丙"], abilities={"甲": ["spread_group", "dmg_square"]})
    a, b, c = game.characters
    game.begin_round()
    act(game, a, "spread_group", 2, [b, c])
    act(game, a, "dmg_square", 3, [b])
    assert (20 - b.hp, 20 - c.hp) == (5, 5)


def test_shared_cost_rounds_each_share_up():
    """共罪 3 法力两人付：每份各自向上取整 → 2/2（不是 1/2）。"""
    game = make_game(["甲", "乙"], abilities={"甲": ["shared_cost_group", "dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "shared_cost_group", 1, [b])       # 组 = 甲 + 乙
    mana_a, mana_b = a.mana, b.mana
    act(game, a, "dmg_square", 3, [b])
    assert (mana_a - a.mana, mana_b - b.mana) == (2, 2)


# ------------------------------------------------------- bug 2：倒回后不再递减
def test_duration_ticks_again_after_rewind():
    """持续2 减到 1 → 倒回变回 2 → 同一角色再次行动完毕应再减到 1。"""
    game = make_game(["甲"])
    char = game.characters[0]
    game.basic.add_status(char, kind="试验", source_key=None, remains=2, payload={},
                          who="测试", what="挂持续2")
    status = char.statuses[0]
    game.begin_round()
    game.close_turn(char)
    assert status.remains == 1
    game.rewind_to_round_start()
    assert status.remains == 2, "倒回照账本还原"
    game.open_turn(char)
    game.close_turn(char)
    assert status.remains == 1, "倒回之后同一回合仍要能再减一次"


def test_no_status_bookkeeping_bypasses_the_ledger():
    """递减用的回合号也必须走账本（不能直接改 payload）。"""
    game = make_game(["甲"])
    char = game.characters[0]
    game.basic.add_status(char, kind="试验", source_key=None, remains=3, payload={},
                          who="测试", what="挂持续3")
    status = char.statuses[0]
    game.begin_round()
    before = len(game.ledger.changes)
    game.close_turn(char)
    touched = [c for c in game.ledger.changes[before:] if "试验" in str(c.after) or c.field_name.startswith("status")]
    assert touched, "递减与回合号都要落在账本上"
    assert status.last_tick_round == game.round_no


# ------------------------------------------------------------ bug 3：流动崩溃
def test_move_status_without_receiver_is_invalid_and_free():
    game = make_game(["甲", "乙"], abilities={"甲": ["transfer_status"]})
    a, b = game.characters
    game.basic.add_status(b, kind="试验", source_key=None, remains=2, payload={},
                          who="测试", what="挂状态")
    game.begin_round()
    game.basic.gain_action(a, 1, what="测试补出手")
    mana, actions = a.mana, a.actions
    sheet = game.use_ability(a, "transfer_status", 1, [b])   # 没给接收人
    assert sheet.valid is False
    assert a.mana == mana and a.actions == actions, "目标不合法：整单无效、不扣代价"


# ------------------------------------------------------ bug 4：残韵口径与正文
def test_resonance_window_allows_multiple_insertions_in_queue_order():
    game = make_game(
        ["甲", "乙", "丙", "丁"],
        abilities={"甲": ["dmg_square"], "乙": ["dmg_square"], "丙": ["dmg_square"]},
    )
    a, b, c, d = game.characters
    game.begin_round()
    order = [ch.name for ch in game.order]
    want = {"乙": ("反转", "再生"), "丙": ("转换", "慈悲")}

    def policy(responder, sheet, options):
        if responder.name not in want:
            return None
        if want[responder.name] in options:
            return want[responder.name]
        return None

    game.set_resonance_policy(policy)
    core_b, core_c = core_of(b), core_of(c)
    act(game, a, "dmg_square", 1, [d])
    assert core_of(b) == core_b - 1 and core_of(c) == core_c - 1, "同一窗口可以插多次（按先来后到）"
    assert len([x for x in order if x in (b.name, c.name)]) == 2


def test_resonance_can_be_used_by_the_caster_on_its_own_ability():
    """自用残韵：保留母本，另外学会新道纹。"""
    game = make_game(["甲", "乙"], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    game.basic.gain_action(a, 2, what="测试补出手")

    def policy(responder, sheet, options):
        if responder is a:
            for resonance, name in options:
                if resonance == "反转" and name == "再生":
                    return (resonance, name)
        return None

    game.set_resonance_policy(policy)
    act(game, a, "dmg_square", 2, [b])
    assert a.has_ability("dmg_square"), "自用保留母本"
    assert a.has_ability("heal_square"), "另外学会新道纹"
    assert b.hp == 24, "改成再生后 X 与目标不变（20 + 2²）"


def test_resonance_by_others_permanently_replaces_and_teaches():
    game = make_game(["甲", "乙"], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()

    def policy(responder, sheet, options):
        if responder is b:
            for resonance, name in options:
                if resonance == "反转" and name == "再生":
                    return (resonance, name)
        return None

    game.set_resonance_policy(policy)
    act(game, a, "dmg_square", 2, [b])
    assert not a.has_ability("dmg_square"), "他人用：目标道纹永久变成新的"
    assert a.has_ability("heal_square")
    assert b.has_ability("heal_square"), "插手者同时永久学会新道纹"


# --------------------------------------------------- 结构：通用触发机制（数据）
def test_trial_abilities_are_data_only_and_work():
    """格挡、反伤、封锁三个试验能力：只写数据，不改引擎。"""
    game = make_game(["甲", "乙"], abilities={"甲": ["dmg_square"], "乙": ["dmg_square"]})
    a, b = game.characters
    for entry in TRIALS["entries"]:
        game.registry.install_ability(entry)
    for key in ("trial_block", "trial_thorns", "trial_seal"):
        game.basic.grant_ability(b, key, "acquired", who="世界", what="试验能力")

    game.basic.grant_ability(a, "trial_square_hit", "acquired", who="世界", what="试验伤害")
    game.begin_round()
    # 格挡：挡掉一部分伤害
    act(game, b, "trial_block", 3, [b])
    act(game, a, "trial_square_hit", 2, [b])          # 4 点伤害，挡 3 → 只掉 1
    assert b.hp == 19

    # 反伤：受到伤害后让攻击者掉血
    act(game, b, "trial_thorns", 1, [b])
    hp_a = a.hp
    act(game, a, "trial_square_hit", 1, [b])
    assert a.hp < hp_a, "反伤要打在攻击者身上"

    # 封锁：目标在自己行动之外不能发动道纹
    game.open_turn(b)
    act(game, b, "trial_seal", 1, [a])
    game.close_turn(b)
    game.open_turn(b)
    mana = a.mana
    sheet = act(game, a, "dmg_square", 1, [b])
    assert sheet.valid is False
    assert a.mana == mana, "被封锁：不扣代价"


# ---------------------------------------------- 结构：引擎里没有某个能力的专用分支
def test_engine_has_no_branch_dedicated_to_one_ability():
    """能力键、组种类、遗物插手点都只出现在数据里；引擎源码里的动词表除外。"""
    registry = Registry()
    forbidden = set(registry.abilities) | {"spread", "shared_cost", "resonance_core"}
    offenders: list[str] = []
    for path in sorted(ENGINE_V2.glob("*.py")):
        if path.name == "acceptance.py":      # 验收剧本是驱动脚本，不是引擎
            continue
        text = path.read_text(encoding="utf-8")
        for name in forbidden:
            if name in text:
                offenders.append(f"{path.name}: {name}")
    assert not offenders, "引擎里出现某个能力的专用记号：" + "; ".join(offenders)


def test_interference_points_are_declared_in_data_only():
    """插手点（事件名）出现在数据里；引擎只提供事件点词表。"""
    registry = Registry()
    relic_listen = registry.relic("resonance_core").listen
    assert relic_listen and relic_listen[0]["on"] == "sheet.before"
    group_ops = [
        op for spec in registry.abilities.values() for op in spec.ops
        if op["op"] == "make_group"
    ]
    assert group_ops and all(op.get("listen") for op in group_ops), "组的平分也写在数据里"
    events_used = {item["on"] for item in relic_listen}
    for op in group_ops:
        events_used |= {item["on"] for item in op["listen"]}
    assert events_used <= {"sheet.before", "cost.before", "effect.before", "effect.after"}
