# 层级：实现层
"""返工第三轮：归零与命零（与《规则正文·生死》对齐）。

正文口径：
- 归零＝当前生命或血限变为 0 的那一刻；“归零时／即将归零／致死”的效果在此刻触发。
- 归零者仍能行动、能被选中、能被回复救回。
- 命零＝到下回合开始（回始）时仍为 0 才死亡；“命零”类触发在此刻结算。
- 血限归零同样适用。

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
SAMPLES = ENGINE_V2 / "data" / "samples"
TRIGGERS = json.loads((SAMPLES / "trial_triggers.json").read_text(encoding="utf-8"))


def make_char(uid: str, name: str, *, faction="A", mana=20, blood=20, hp=8,
              cooldown=5) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana, cooldown=cooldown,
    )


def make_game(specs, *, abilities=None, seed=11) -> Game:
    chars = []
    for index, spec in enumerate(specs):
        name, faction = spec[0], spec[1]
        kwargs = spec[2] if len(spec) > 2 else {}
        chars.append(make_char(f"c{index}", name, faction=faction, **kwargs))
    game = Game(chars, Registry(), seed=seed)
    for char in chars:
        race = game.registry.race(char.race_key)
        if race.innate is not None:
            relic = game.registry.relic(race.innate)
            game.basic.grant_relic(char, relic.key, relic.durability, who="世界", what="出生自带")
        for key in (abilities or {}).get(char.name, []):
            game.basic.grant_ability(char, key, "acquired", who="世界", what="持有能力")
    for entry in TRIGGERS["entries"]:
        game.registry.install_ability(entry)
    return game


def give(game: Game, char: Character, *keys: str) -> None:
    for key in keys:
        game.basic.grant_ability(char, key, "acquired", who="世界", what="试验能力")


def act(game: Game, char: Character, key: str, x: int, targets, *, params=None):
    game.basic.gain_action(char, 1, what="测试补出手")
    return game.use_ability(char, key, x, targets, params=params)


def events(game: Game, name: str):
    return [s for s in game.sheets if s.kind == "event" and s.event == name]


# ---------------------------------------------------------------- 归零≠命零
def test_zeroing_does_not_kill_and_zeroed_character_can_still_act():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"], "乙": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])          # 9 点打在 8 点上 → 归零
    assert b.hp == 0 and b.alive, "归零不是当场死亡"
    assert b in game.legal_targets(a, game.registry.abilities["dmg_square"], 1), "归零者仍能被选中"
    assert b in game.order, "归零者仍在场、还在排队里"
    hp_a = a.hp
    sheet = act(game, b, "dmg_square", 1, [a])  # 归零者仍能还手
    assert sheet.valid, "归零者仍能行动"
    assert a.hp == hp_a - 1


def test_zeroed_character_saved_by_heal_survives_the_round_start():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square", "heal_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])
    act(game, a, "heal_square", 2, [b])         # 队友回血救回 4 点
    assert b.hp == 4
    game.end_round()
    game.begin_round()
    assert b.alive and b.hp == 4, "救回来的人活到下一回合"


def test_zeroed_character_dies_at_the_next_round_start():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])
    assert b.alive and b.hp == 0
    assert not events(game, "hp.zero"), "归零那一刻不结算命零"
    game.end_round()
    game.begin_round()                          # 回始：先判命零
    assert not b.alive, "到下回合开始仍为 0 才死亡"
    assert any("命零" in line for line in game.log), "命零判定在回始那一步"
    assert b not in game.order, "死了就退出排队"


def test_death_trigger_fires_only_at_round_start():
    """命零类触发（这里用余响）在回始死掉的那一刻结算，而不是归零那一刻。"""
    game = make_game([("甲", "A"), ("乙", "B"), ("丙", "B")], abilities={"甲": ["dmg_square"]})
    a, b, c = game.characters
    give(game, b, "trial_death_burst")
    game.begin_round()
    act(game, b, "trial_death_burst", 3, [b])
    hp_c = c.hp
    act(game, a, "dmg_square", 3, [b])          # 乙归零
    assert c.hp == hp_c, "归零时不结算命零触发"
    game.end_round()
    game.begin_round()
    assert not b.alive
    assert c.hp == hp_c - 3, "回始死了，命零触发才打"


# ---------------------------------------------------------------- 血限归零
def test_blood_limit_zero_follows_the_same_flow():
    game = make_game([("甲", "A")], abilities={})
    a = game.characters[0]
    give(game, a, "trial_wither")
    game.begin_round()
    act(game, a, "trial_wither", 20, [a])       # 血限 20 → 0，当前生命同步降到 0
    assert a.blood_limit == 0 and a.hp == 0
    assert a.alive, "血限归零也不是当场死亡"
    game.end_round()
    game.begin_round()
    assert not a.alive, "血限到下回合开始仍为 0 → 死亡"


# ------------------------------------------------- 归零那一刻的触发
def test_zero_event_fires_at_the_moment_of_zeroing():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    give(game, b, "trial_border_heal")
    game.begin_round()
    act(game, b, "trial_border_heal", 3, [b])   # 归零时回 3
    act(game, a, "dmg_square", 3, [b])          # 9 点 → 归零 → 立刻回 3
    assert b.hp == 3, "归零那一刻的触发要当场结算"
    assert events(game, "zero"), "归零要开事件单"
    game.end_round()
    game.begin_round()
    assert b.alive, "当场救回来了，就不该死"


# -------------------------------------------------------------- 倒回
def test_rewind_undoes_zeroing():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])
    assert b.hp == 0 and b.alive
    game.rewind_to_round_start()
    assert b.hp == 8 and b.alive, "归零能被倒回撤销"


def test_rewind_undoes_death():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])
    game.end_round()
    game.begin_round()
    assert not b.alive, "回始判命零：死"
    game.rewind_to_round_start()
    assert b.alive and b.hp == 0, "倒回把命零撤销（回到回始判命零之前）"


def test_rewind_puts_revived_character_back_into_this_rounds_queue():
    """封冻收尾 bug：倒回撤销命零后，归零者要回到本回合队列里，按顺序拿到自己的回合。"""
    game = make_game([("甲", "A"), ("乙", "B")],
                     abilities={"甲": ["dmg_square"], "乙": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])          # 乙 8→0：归零但没死
    game.end_round()
    game.begin_round()                          # 回始判命零：乙 死，不进本回合队列
    assert not b.alive and b not in game.order

    game.rewind_to_round_start()                # 倒回到本回合开始
    assert b.alive and b.hp == 0, "命零被撤销"
    assert b in game.order, "倒回后归零者要回到本回合队列里"
    assert all(c.alive for c in game.order), "队列里只放在场角色"
    assert b.actions >= 1, "重排后要补回本回合的出手"

    game.open_turn(b)
    sheet = game.use_ability(b, "dmg_square", 1, [a])
    assert sheet.valid, "归零者倒回后能按队列顺序拿到自己的回合"
    game.close_turn(b)


def test_rewind_restores_zeroed_marker_so_zero_fires_again():
    """倒回也要把“已经归零过”的标记退回去，否则同一回合再归零不触发。"""
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    zero_hits = lambda: [line for line in game.log if "归零（生命）" in line]  # noqa: E731
    game.begin_round()
    act(game, a, "dmg_square", 3, [b])
    assert len(zero_hits()) == 1
    game.rewind_to_round_start()
    act(game, a, "dmg_square", 3, [b])          # 同一次归零再来一遍
    assert len(zero_hits()) == 2, "倒回后应重新触发归零"


# --------------------------------------------------- 上限与临时加值（对照表里修的两条）
def test_heal_cannot_exceed_blood_limit():
    game = make_game([("甲", "A"), ("乙", "B", {"hp": 18})], abilities={"甲": ["heal_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "heal_square", 3, [b])         # +9，但上限 20
    assert b.hp == 20, "上限封顶：溢出丢弃"


def test_temp_boost_gives_back_only_what_is_left():
    """再生是“只加当前值”的临时效果：到期只清还剩下的，不额外扣真实生命。"""
    game = make_game([("甲", "A"), ("乙", "B", {"hp": 18})],
                     abilities={"甲": ["heal_square", "dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "heal_square", 2, [b])          # +4，封顶后实际只加 2（18→20）
    boost = [s for s in b.statuses if s.values.get("clawback")]
    assert boost and boost[0].values["clawback"] == 2
    act(game, a, "dmg_square", 2, [b])           # 打掉 4：临时池先被消耗
    assert b.hp == 16 and boost[0].values["clawback"] == 0, "临时加值先被消耗"
    game.end_status(boost[0], reason="到期")
    assert b.hp == 16, "到期只清还剩下的（已经花光就不额外扣）"


def test_temp_boost_takes_the_remainder_when_it_expires():
    game = make_game([("甲", "A"), ("乙", "B", {"hp": 12})],
                     abilities={"甲": ["heal_square", "dmg_square"]})
    a, b = game.characters
    game.begin_round()
    act(game, a, "heal_square", 2, [b])          # 12→16，临时池 4
    act(game, a, "dmg_square", 1, [b])           # 打掉 1 → 15，池剩 3
    boost = [s for s in b.statuses if s.values.get("clawback")][0]
    assert boost.values["clawback"] == 3
    game.end_status(boost, reason="到期")
    assert b.hp == 12, "到期只清还剩下的 3"


# ------------------------------------------------- 目标不足时 X 降到实际数量
def test_targets_short_of_x_lowers_x_instead_of_voiding():
    game = make_game([("甲", "A"), ("乙", "B"), ("丙", "B")],
                     abilities={"甲": ["spread_group"]})
    a, b, c = game.characters
    game.begin_round()
    game.basic.gain_action(a, 1, what="测试补出手")
    mana = a.mana
    sheet = game.use_ability(a, "spread_group", 3, [b, c])   # 说 3 个，只给 2 个
    assert sheet.valid, "目标不足时 X 降到实际数量，不整单作废"
    assert sheet.x == 2, "X 跟着降到 2"
    assert a.mana == mana - 4, "按降后的 X 付代价（2×2）"


def test_no_target_at_all_still_means_no_activation():
    game = make_game([("甲", "A"), ("乙", "B")], abilities={"甲": ["dmg_square"]})
    a = game.characters[0]
    game.begin_round()
    game.basic.gain_action(a, 1, what="测试补出手")
    mana, actions = a.mana, a.actions
    sheet = game.use_ability(a, "dmg_square", 2, [])
    assert sheet.valid is False
    assert a.mana == mana and a.actions == actions
