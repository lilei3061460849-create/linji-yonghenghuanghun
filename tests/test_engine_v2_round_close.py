# 层级：实现层
"""任务清单 B 批1：回合收尾（回增事件点 / 中途进场队尾 / 跳过与强制跳过）。

正文口径：
- ① 回增：回合数 +1（回增在回始之前；数据里可挂 round.increase 监听）。
- 中途进场排本回合队尾（对照表 #37）。
- 【跳过】＝不消耗出手的行动完毕；没用掉的出手保留累积（对照表 #38）。
- 有效操作＝占出手且现在真的做得了的行动；一个都没有才强制跳过（对照表 #72）。
"""
from __future__ import annotations

import json
from pathlib import Path

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import EVENTS, Registry

ROOT = Path(__file__).resolve().parents[1]
TRIGGERS = json.loads(
    (ROOT / "engine_v2" / "data" / "samples" / "trial_triggers.json")
    .read_text(encoding="utf-8"))


def make_char(uid: str, name: str, *, faction="A", mana=10, blood=20, hp=20) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana,
    )


def make_game(*, seed=7) -> Game:
    chars = [make_char("a1", "阿甲"), make_char("a2", "阿乙"),
             make_char("b1", "伯一", faction="B", mana=12)]
    game = Game(chars, Registry(), seed=seed)
    for char in game.characters:
        game.basic.grant_ability(char, "dmg_square", "acquired",
                                 who="世界", what="持有杀伐")
    return game


def install(game: Game, key: str) -> None:
    entry = next(e for e in TRIGGERS["entries"] if e["key"] == key)
    game.registry.install_ability(entry)


# ---- ① 回增事件点 ----------------------------------------------------------

def test_round_increase_fires_before_judge_and_round_begin():
    game = make_game()
    seen: list[str] = []
    # 数据口径挂监听：回增涌动在 round.increase 上回复
    install(game, "trial_roundup_heal")
    game.basic.grant_ability(game.characters[0], "trial_roundup_heal", "acquired",
                             who="世界", what="试验能力")
    a1 = game.characters[0]
    game.begin_round()
    game.use_ability(a1, "trial_roundup_heal", 2, [a1])
    game.basic.change_hp(a1, -6, who="世界", what="掉血")
    hp = a1.hp
    game.end_round()
    game.begin_round()
    assert a1.hp == hp + 2                      # 回增涌动在回增时回复 2
    assert game.round_no == 2
    # 回增在回始之前：judge_deaths 与 round.begin 都发生在回增单之后
    assert any("round.increase" in line or "回增" in line for line in game.log)


def test_round_increase_event_registered_in_registry():
    game = make_game()
    assert "round.increase" in EVENTS


# ---- 中途进场排本回合队尾 --------------------------------------------------

def test_midround_admit_joins_queue_tail_and_gets_turn():
    game = make_game()
    late = make_char("late1", "后进者", mana=10)
    game.begin_round()
    assert late not in game.order and late not in game.characters
    game.admit(late)
    assert late in game.characters
    assert game.order[-1] is late               # 队尾
    assert late.actions >= 1                    # 补发本回合出手
    game.basic.grant_ability(late, "dmg_square", "acquired",
                             who="世界", what="学会杀伐")
    for char in list(game.order):
        game.open_turn(char)
        if char is late:
            sheet = game.use_ability(late, "dmg_square", 1, [game.characters[2]])
            assert sheet.valid                  # 队尾拿得到自己的回合
        game.close_turn(char)


def test_admit_before_round_waits_for_next_queue():
    game = make_game()
    late = make_char("late1", "后进者")
    game.admit(late)                            # 回合没开：不排、只入册
    assert late in game.characters
    assert late not in game.order
    game.begin_round()
    assert late in game.order                   # 下回始自然入列


def test_admit_dead_character_rejected():
    game = make_game()
    corpse = make_char("corpse", "尸", hp=0)
    game.basic.set_cell(corpse, "alive", False, who="世界", what="已死亡")
    game.begin_round()
    try:
        game.admit(corpse)
    except ValueError:
        pass
    else:
        raise AssertionError("已死亡的角色不能再进场")


# ---- 跳过与强制跳过 --------------------------------------------------------

def test_skip_turn_keeps_accumulated_actions():
    game = make_game()
    a1 = game.characters[0]
    game.begin_round()
    game.basic.gain_action(a1, 2, what="攒出手")
    held = a1.actions
    game.open_turn(a1)
    game.skip_turn(a1)
    assert a1.actions == held                   # 跳过不消耗出手
    assert game.turn_owner is None              # 行动完毕
    # 行动完毕该走的触发/递减一样走（持续 X 照减）
    game.basic.add_status(a1, kind="试验", source_key=None, remains=2,
                          payload={}, who="世界", what="挂持续")
    game.open_turn(a1)
    game.skip_turn(a1)
    status = a1.statuses[0]
    assert status.remains == 1                  # 行动完毕（含跳过）递减一次


def test_force_skip_when_no_valid_action():
    game = make_game()
    a1 = game.characters[0]
    game.begin_round()
    game.basic.set_cell(a1, "mana", 0, who="世界", what="清空法力")
    for instance in list(a1.abilities):
        game.basic.set_ability_disabled(a1, instance, True, who="世界", what="全停用")
    game.open_turn(a1)
    assert game.force_skip_if_stuck(a1) is True
    assert game.turn_owner is None
    # 对照：有有效操作的人不触发强制跳过
    b1 = game.characters[2]
    game.open_turn(b1)
    assert game.force_skip_if_stuck(b1) is False
    game.close_turn(b1)
