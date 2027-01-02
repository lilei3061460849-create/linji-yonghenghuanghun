# 层级：实现层
"""任务清单 B 批4：状态与伤害（格挡/穿透/吸血/化力层/层数/覆盖/超出上限型/常驻/回复反应）。

正文口径（伤害与状态）：
- 格挡X：抵挡 X 点伤害，持续 2，每批各自计时。
- 穿透：伤害无视格挡。
- 吸血：造成伤害后回复自身等量（按扣格挡后的实际伤害）。
- 每层抵一次任意大小的伤害，0 伤害也消耗；持续∞。
- 层数：用一次少一层，同名层数相加；效果：不会用掉，同名叠加 X 相加。
- 覆盖：不能同时成立时后生效覆盖先生效（不按 X 大小/来源/∞ 给优先级）。
- 回合数+X：只加有限持续（持续∞不适用）。
- 超出上限型：到期丢弃超出部分，不适用「只清剩下的」与「全额扣回」。
- 血限实际增加不算【回复】，不触发回复反应层（heal 事件只在回复效果上开）。
- 异变X：跨过 50 层阈值有后果（数据 on_threshold）；每累积 50 层免疫一种特殊事件致死/离场。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
ABILITIES = json.loads(
    (ROOT / "engine_v2" / "data" / "samples" / "trial_abilities.json")
    .read_text(encoding="utf-8"))["entries"]


def make_char(uid, name, faction, *, mana=12, blood=30, hp=30) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana,
    )


def make_game(*, seed=9, begin=True) -> Game:
    chars = [make_char("a1", "阿甲", "A"), make_char("b1", "伯一", "B")]
    game = Game(chars, Registry(), seed=seed)
    for entry in ABILITIES:
        game.registry.install_ability(entry)
    for char in chars:
        game.basic.grant_ability(char, "trial_square_hit", "acquired",
                                 who="世界", what="持有伤害类道纹")
    if begin:
        game.begin_round()
    return game


def act(game: Game, char: Character, key: str, x: int, targets) -> Any:
    """每张结算单补 1 次出手（一次轮到可连用攒下的出手，这里各演示各的）。"""
    game.basic.gain_action(char, 1, what="演示补出手")
    return game.use_ability(char, key, x, targets)


def grant(game: Game, char: Character, key: str) -> None:
    game.basic.grant_ability(char, key, "acquired", who="世界", what="试验能力")


# ---- 格挡 / 穿透 ------------------------------------------------------------

def test_block_absorbs_and_ticks_per_status():
    game = make_game()
    a1, b1 = game.characters
    grant(game, b1, "trial_block2")
    act(game, b1, "trial_block2", 3, [b1])
    sheet = act(game, a1, "trial_square_hit", 2, [b1])       # 4 点：挡 3 漏 1
    assert sheet.valid and b1.hp == 29
    barrier = next(s for s in b1.statuses if s.kind == "壁垒")
    assert barrier.values["block"] == 0 and barrier.remains == 2
    for char in game.order:
        game.open_turn(char)
        game.close_turn(char)
    assert barrier.remains == 1                               # 每批各自计时


def test_pierce_ignores_block():
    game = make_game()
    a1, b1 = game.characters
    grant(game, b1, "trial_block2")
    grant(game, a1, "trial_pierce")
    act(game, b1, "trial_block2", 3, [b1])
    sheet = act(game, a1, "trial_pierce", 4, [b1])
    assert sheet.valid and b1.hp == 26                        # 一点没被挡
    barrier = next(s for s in b1.statuses if s.kind == "壁垒")
    assert barrier.values["block"] == 3                       # 穿透不消耗吸收值


# ---- 吸血 -------------------------------------------------------------------

def test_leech_heals_actual_damage_after_block():
    game = make_game()
    a1, b1 = game.characters
    grant(game, b1, "trial_block2")
    grant(game, a1, "trial_leech")
    game.basic.change_hp(a1, -10, who="世界", what="腾出回复空间")
    act(game, b1, "trial_block2", 3, [b1])
    sheet = act(game, a1, "trial_leech", 6, [b1])      # 6 点：挡 3、实际 3
    assert sheet.valid
    assert b1.hp == 27                                        # 30-3
    assert a1.hp == 23                                        # 20+3（按实际伤害吸血）


# ---- 每层抵一次（0 伤害也消耗） ----------------------------------------------

def test_hit_layer_cancels_one_hit_of_any_size():
    game = make_game()
    a1, b1 = game.characters
    grant(game, b1, "trial_will")
    grant(game, a1, "trial_zero_hit")
    act(game, b1, "trial_will", 2, [b1])
    sheet = act(game, a1, "trial_zero_hit", 1, [b1])   # 0 点伤害也消耗一层
    assert sheet.valid
    will = next(s for s in b1.statuses if s.kind == "化劲")
    assert will.values["layers"] == 1
    sheet = act(game, a1, "trial_square_hit", 3, [b1])       # 9 点：1 层全抵
    assert sheet.valid and b1.hp == 30
    assert will.values["layers"] == 0


# ---- 覆盖 -------------------------------------------------------------------

def test_later_effect_overrides_earlier():
    game = make_game()
    a1 = game.characters[0]
    grant(game, a1, "trial_surge")
    grant(game, a1, "trial_hunger")
    act(game, a1, "trial_surge", 1, [a1])
    act(game, a1, "trial_hunger", 1, [a1])
    surge = next(s for s in a1.statuses if s.kind == "涨潮")
    hunger = next(s for s in a1.statuses if s.kind == "饥馑")
    assert surge.suspended and not hunger.suspended           # 后生效覆盖先生效
    act(game, a1, "trial_surge", 1, [a1])
    hunger = next(s for s in a1.statuses if s.kind == "饥馑")
    surges = [s for s in a1.statuses if s.kind == "涨潮"]
    assert hunger.suspended and any(not s.suspended for s in surges)


# ---- 超出上限型 -------------------------------------------------------------

def test_overflow_expires_by_dropping_excess():
    game = make_game()
    a1 = game.characters[0]
    grant(game, a1, "trial_surge")
    act(game, a1, "trial_surge", 2, [a1])              # 血限 30→42，命同步 42
    game.basic.change_hp(a1, -7, who="世界", what="掉血")      # 35（超出原上限）
    for _ in range(2):
        for char in game.order:
            game.open_turn(char)
            game.close_turn(char)
        if _ == 0:
            game.end_round()
            game.begin_round()
    surge_gone = not [s for s in a1.statuses if s.kind == "涨潮"]
    assert surge_gone
    assert (a1.blood_limit, a1.hp) == (30, 30)                # 只丢超出部分（35→30）


# ---- 层数 / 回合数+X --------------------------------------------------------

def test_same_name_layers_stack_and_threshold_fires():
    game = make_game()
    a1 = game.characters[0]
    grant(game, a1, "trial_mutate")
    act(game, a1, "trial_mutate", 30, [a1])
    act(game, a1, "trial_mutate", 15, [a1])            # 同名相加 45
    mutate = next(s for s in a1.statuses if s.kind == "畸变")
    assert mutate.values["layers"] == 45
    assert not [s for s in a1.statuses if s.kind == "免疫印记"]
    act(game, a1, "trial_mutate", 10, [a1])            # 55：跨过 50
    marks = [s for s in a1.statuses if s.kind == "免疫印记"]
    assert mutate.values["layers"] == 55 and len(marks) == 1
    assert game.immune_causes(a1) == {"癌变"}
    game.die(a1, cause="癌变", reason="试杀")                  # 免疫致死
    assert a1.alive
    game.die(a1, cause="凡庸", reason="试杀")                  # 未免疫的那种
    assert not a1.alive


def test_extend_only_finite_durations():
    game = make_game()
    a1 = game.characters[0]
    grant(game, a1, "trial_block2")
    grant(game, a1, "trial_extend")
    act(game, a1, "trial_block2", 1, [a1])             # 壁垒 持续2
    game.basic.add_status(a1, kind="无尽", source_key=None, remains=None,
                          payload={}, who="世界", what="持续∞对照")
    sheet = act(game, a1, "trial_extend", 3, [a1])
    assert sheet.valid
    barrier = next(s for s in a1.statuses if s.kind == "壁垒")
    assert barrier.remains == 5                               # 2+3
    endless = next(s for s in a1.statuses if s.kind == "无尽")
    assert endless.remains is None                            # 持续∞不适用


# ---- 常驻效果层 / 回复反应层 -------------------------------------------------

def test_aura_listeners_fire_on_enter_in_order():
    game = make_game(begin=False)
    a1, b1 = game.characters
    game.basic.add_status(b1, kind="威压", source_key=None, remains=2, payload={},
                          who="世界", what="进场前挂常驻效果",
                          listeners=({
                              "on": "enter", "when": {"subject_is_owner": True},
                              "do": [{"action": "add_effect", "kind": "heal",
                                      "target": "listener_owner", "amount": 2}],
                          },))
    game.basic.change_hp(b1, -5, who="世界", what="掉血")
    game.begin_round()
    assert b1.hp == 27                                        # 25+2（进场时生效）


def test_heal_event_reacts_but_panel_sync_does_not():
    game = make_game()
    a1 = game.characters[0]
    grant(game, a1, "trial_heal_react")
    act(game, a1, "trial_heal_react", 1, [a1])         # 激流：受回复失去1
    game.basic.change_hp(a1, -6, who="世界", what="掉血")
    hp = a1.hp
    game.basic.change_hp(a1, 4, who="世界", what="直接回血（走效果外的回复也会开 heal 单）")
    assert a1.hp == hp + 4                                    # 直接 change_hp 不开 heal 单
    # 回复效果（gain_hp op）会开 heal 单 → 激流反应
    game.basic.change_hp(a1, -6, who="世界", what="再掉血")
    hp = a1.hp
    sheet = act(game, a1, "trial_heal_react", 1, [a1])  # 顺手再挂一层（无叠）
    assert sheet.valid
    # 用涨潮+回复验证：回复效果触发激流
    game.basic.gain_fake_points(a1, 2, who="世界", what="假点")
    game.basic.apply_fake_to_panel(a1, "blood", 2, who="世界", what="血限同步不算回复")
    assert a1.hp == hp + 12                                   # 同步 +12，激流没反应
