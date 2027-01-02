# 层级：实现层
"""任务清单 B 批6：法术系统（定义／步骤推进＋敌方空档／触发循环／中断保留／安全阀）。

正文口径（「法术」＋「战斗行动·法术空档」）：
- 法术＝一个触发时机＋一串道纹发动；持有所需道纹即可定义；定义流程固定支付 1 次主动出手。
- 每一步都是一次发动。一步做完再做下一步；发动不了就停在这里，已发生的保留（出手不退）。
- 主动施放时每步占 1 次出手，每个效果步骤之后留敌方空档：队列里施法者之后的
  下一个敌对角色可做一个行动或【跳过】，只给这一个角色一次机会；没有敌对角色直接让过。
- 触发：时机出现一次，登记在该时机的法术可以发动一次（自动发动不耗持有者出手）；
  所有在场角色都适用；同条件触发顺序＝法术定义完成的先后。
- 循环：某一步又造成自己的触发时机＝无限循环合法；任意一步 X=0 即停，已结算的保留；
  深度安全阀只防程序卡死——触发时保留已结算结果并停下，不报错、不回滚。
- 生命周期：默认本场有效（战终清除），显式跨战保留。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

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


def make_game(*, seed=9) -> Game:
    chars = [make_char("a1", "阿甲", "A"), make_char("b1", "伯一", "B"),
             make_char("b2", "伯二", "B")]
    game = Game(chars, Registry(), seed=seed)
    for entry in ABILITIES:
        game.registry.install_ability(entry)
    for char in chars:
        game.basic.grant_ability(char, "dmg_square", "acquired",
                                 who="世界", what="持有伤害类道纹")
        game.basic.grant_ability(char, "heal_square", "acquired",
                                 who="世界", what="持有回复类道纹")
        game.basic.grant_ability(char, "trial_free_heal", "acquired",
                                 who="世界", what="持有无偿回复")
    game.begin_round()
    return game


def act(game: Game, char: Character, key: str, x: int, targets) -> Any:
    game.basic.gain_action(char, 1, what="测试补出手")
    return game.use_ability(char, key, x, targets)


def define(game: Game, char: Character, name, steps, **kw):
    game.basic.gain_action(char, 1, what="定义流程出手")
    return game.define_spell(char, name, steps, **kw)


# ---- 定义 --------------------------------------------------------------------

def test_define_requires_held_abilities_and_one_action():
    game = make_game()
    a1 = game.characters[0]
    game.basic.gain_action(a1, 1, what="定义流程出手")
    with pytest.raises(ValueError):
        game.define_spell(a1, "试法·甲", [{"ability": "random_volley", "x": "1"}])
    with pytest.raises(ValueError):
        game.define_spell(a1, "试法·乙", [{"ability": "dmg_square", "x": "1"}],
                          trigger={"event": "nope"})
    before = a1.actions
    binding = game.define_spell(a1, "试法·丙", [{"ability": "dmg_square", "x": "1"}])
    assert binding is not None and a1.actions == before - 1
    assert [b["name"] for b in a1.spells] == ["试法·丙"]
    # 没有出手时定义被拒
    game.basic.set_cell(a1, "actions", 0, who="世界", what="耗光")
    assert game.define_spell(a1, "试法·丁", [{"ability": "dmg_square", "x": "1"}]) is None


def test_define_steps_may_not_use_double_charged_actions():
    game = make_game()
    a1 = game.characters[0]
    define(game, a1, "试法·步", [{"ability": "dmg_square", "x": "1"}])
    game.basic.gain_action(a1, 1, what="步骤出手")
    mana = a1.mana
    enemy = game.characters[1]
    game.cast_spell(a1, "试法·步")
    assert a1.actions == 1                       # 定义+步骤各花 1 出手（2-1-1... 净剩1）
    assert a1.mana == mana - 1                   # 道纹自己的法力照付


# ---- 主动施放：逐步推进＋敌方空档 ---------------------------------------------

def test_cast_runs_steps_in_order_with_enemy_gap():
    game = make_game()
    a1, b1, b2 = game.characters
    define(game, a1, "试法·双环", [
        {"ability": "dmg_square", "x": "1", "target": "caster_enemy"},
        {"ability": "heal_square", "x": "1", "target": "caster"},
    ])
    game.basic.gain_action(a1, 2, what="步骤出手")
    game.basic.change_hp(a1, -4, who="世界", what="腾回复空间")
    gaps: list[str] = []

    def gap(enemy):
        gaps.append(enemy.name)

    game.cast_spell(a1, "试法·双环", gap=gap)
    assert b1.hp == 29 and a1.hp == 27           # 步骤1 打伯一、步骤2 回自己
    assert len(gaps) == 2 and gaps[0] is gaps[1]  # 每步之后都有空档（含最后一步）


def test_gap_skips_when_no_enemy_after_caster_in_queue():
    game = make_game()
    a1, b1, b2 = game.characters
    define(game, b2, "试法·尾", [{"ability": "dmg_square", "x": "1",
                                  "target": "caster_enemy"}])
    game.basic.gain_action(b2, 1, what="步骤出手")
    game.order = [a1, b1, b2]                    # 施法者排最后：身后无敌对
    gaps: list[str] = []

    def gap(enemy):
        gaps.append(enemy.name)

    game.cast_spell(b2, "试法·尾", gap=gap)
    assert gaps == [] and b1.hp == 30


def test_interrupted_step_keeps_settled_and_actions_not_refunded():
    game = make_game()
    a1 = game.characters[0]
    define(game, a1, "试法·断章", [
        {"ability": "heal_square", "x": "1", "target": "caster"},
        {"ability": "dmg_square", "x": "9", "target": "caster_enemy"},
    ])
    game.basic.gain_action(a1, 5, what="步骤出手")
    game.basic.set_cell(a1, "mana", 1, who="世界", what="法力只剩1")
    game.basic.change_hp(a1, -4, who="世界", what="腾回复空间")
    hp = a1.hp
    game.cast_spell(a1, "试法·断章")
    assert a1.hp == hp + 1                       # 步骤1 已结算保留
    assert a1.mana == 0 and a1.actions == 4      # 出手不退（已花的两步不退）


# ---- 触发与循环 ----------------------------------------------------------------

def test_event_spell_auto_fires_without_owner_action():
    game = make_game()
    a1, b1, _b2 = game.characters
    define(game, b1, "试法·应声", [
        {"ability": "trial_free_heal", "x": "1 - count", "target": "caster"},
    ], trigger={"event": "heal"}, x=1)
    game.basic.change_hp(b1, -4, who="世界", what="腾回复空间")
    actions = b1.actions
    act(game, a1, "trial_free_heal", 1, [b1])    # 回复1 → 触发 → 法术自动回1
    assert b1.hp == 26 + 1 + 1                   # 26 是上限内：30-4+1+1
    assert b1.actions == actions                 # 自动发动不耗出手


def test_loop_stops_when_step_resolves_to_zero():
    game = make_game()
    a1, b1, _b2 = game.characters
    define(game, b1, "试法·回环", [
        {"ability": "heal_square", "x": "X - count", "target": "caster"},
    ], trigger={"event": "heal"}, x=2)
    game.basic.change_hp(b1, -8, who="世界", what="腾空间")
    act(game, a1, "trial_free_heal", 1, [b1])    # +1 触发段 → 回4(X=2) → 回1(X=1) → X=0 停
    assert b1.hp == 22 + 1 + 4 + 1
    assert not any("深度安全阀" in line for line in game.log)


def test_infinite_loop_hits_valve_without_error_or_rollback():
    game = make_game()
    a1, b1, _b2 = game.characters
    define(game, b1, "试法·空转", [
        {"ability": "trial_free_heal", "x": "1", "target": "caster"},
    ], trigger={"event": "heal"})
    game.basic.change_hp(b1, -29, who="世界", what="留1点空间")
    act(game, a1, "trial_free_heal", 1, [b1])    # 无限循环 → 阀停，不报错
    assert b1.hp == 1 + 1 + 20                   # 触发段+循环段有界（燃料 20 次）
    assert any("深度安全阀" in line for line in game.log)


def test_bindings_fire_in_definition_order():
    game = make_game()
    a1, b1, b2 = game.characters
    for char, name in ((b1, "试法·先"), (b2, "试法·后")):
        define(game, char, name, [
            {"ability": "trial_free_heal", "x": "1", "target": "caster"},
        ], trigger={"event": "zero"})
    order: list[str] = []
    original = game._run_spell

    def spy(char, binding, **kw):
        order.append(binding["name"])
        return original(char, binding, **kw)

    game._run_spell = spy                        # 观察触发顺序
    game.basic.change_hp(a1, -a1.hp, who="世界", what="触发归零时机")
    assert order[:2] == ["试法·先", "试法·后"]   # 按定义完成先后


# ---- 生命周期 ------------------------------------------------------------------

def test_battle_end_clears_battle_spells_keeps_permanent():
    game = make_game()
    a1, b1, b2 = game.characters
    define(game, b1, "试法·本场", [{"ability": "trial_free_heal", "x": "1"}])
    define(game, a1, "试法·跨战", [{"ability": "trial_free_heal", "x": "1"}],
           lifecycle="permanent")
    for victim in (b1, b2):
        game.die(victim, killer_uid=a1.uid, reason="直接死亡（收尾）")
    assert game.battle_over
    assert b1.spells == []
    assert [b["name"] for b in a1.spells] == ["试法·跨战"]
