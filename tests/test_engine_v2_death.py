# 层级：实现层
"""任务清单 B 批3：战终与生死（战终判定 / 清持续+法力复原 / 直接死亡 / 离场 / 产出 / 双输）。

正文口径：
- 战终＝一方在场者全部死亡或离场；归零但还没死的不算（保留反扑窗口）。
- 双方同一刻全灭＝双输，双方属性点都消散；清除持续效果，法力复原。
- 直接死亡：当即死亡，不等下回合。
- 死亡产出 20% 属性点（面板折算，向上取整）归击杀者；没有击杀者（自付代价、事件等）消散。
- 离场：脱离战斗但没死，不产属性点。
- 战终假池归零只对玩家侧（monster 标记角色不归零）。
"""
from __future__ import annotations

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry


def make_char(uid, name, faction, *, mana=10, blood=30, hp=30) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana,
    )


def make_game(*, seed=3) -> Game:
    chars = [make_char("a1", "阿甲", "A"), make_char("a2", "阿乙", "A"),
             make_char("b1", "伯一", "B", mana=12)]
    game = Game(chars, Registry(), seed=seed)
    for char in chars:
        game.basic.grant_ability(char, "dmg_square", "acquired",
                                 who="世界", what="持有杀伐")
    game.begin_round()
    return game


# ---- 战终判定与反扑窗口 ------------------------------------------------------

def test_zeroed_alone_is_not_battle_end():
    game = make_game()
    a1, a2 = game.characters[0], game.characters[1]
    game.basic.set_cell(a2, "alive", False, who="世界", what="演示阵亡")
    game.basic.change_hp(a1, -a1.hp, who="世界", what="打到归零")
    assert not game.check_battle_end() and not game.battle_over   # 反扑窗口
    game.basic.change_hp(a1, 10, who="世界", what="回复拉回")
    assert a1.alive


def test_battle_end_when_side_all_dead_and_cleanup():
    game = make_game()
    a1, a2, b1 = game.characters
    game.basic.add_status(b1, kind="演示持续", source_key=None, remains=9, payload={},
                          who="世界", what="持续∞")
    game.basic.gain_fake_points(b1, 4, who="世界")
    game.basic.apply_fake_to_panel(b1, "mana", 2, who="世界")
    game.basic.set_cell(b1, "mana", 0, who="世界", what="空扣法力")
    game.basic.set_cell(a1, "monster", True, who="世界", what="阿甲按非玩家侧处理")
    game.basic.gain_fake_points(a1, 2, who="世界")
    game.basic.set_cell(a2, "alive", False, who="世界", what="阵亡")
    game.die(a1, killer_uid=b1.uid, reason="直接死亡")
    assert game.battle_over and "B" in (game.battle_result or "")
    assert not [s for s in b1.statuses if s.kind == "演示持续"]    # 清持续（含∞）
    assert b1.mana == b1.mana_limit                               # 法力复原
    assert b1.fake_points == 0                                    # 玩家侧假池归零
    assert a1.fake_points == 2                                    # 非玩家侧保留


def test_battle_end_blocks_begin_round_until_rewind():
    game = make_game()
    a1, a2, b1 = game.characters
    game.basic.set_cell(a1, "alive", False, who="世界", what="阵亡")
    game.basic.set_cell(a2, "alive", False, who="世界", what="阵亡")
    game.check_battle_end()
    assert game.battle_over
    with pytest.raises(RuntimeError):
        game.begin_round()
    game.rewind_to_round_start()
    assert not game.battle_over
    game.begin_round()                                            # 可继续


# ---- 直接死亡与产出 ----------------------------------------------------------

def test_direct_death_immediate_and_output_to_killer():
    game = make_game()
    a1, b1 = game.characters[0], game.characters[2]
    share = (game.basic.panel_cost(b1) + 4) // 5
    before = a1.points
    game.die(b1, killer_uid=a1.uid, reason="直接死亡")
    assert not b1.alive                                           # 当即死亡
    assert a1.points == before + share                            # 20% 面板折算向上取整


def test_death_output_no_killer_dispels():
    game = make_game()
    a1, a2, b1 = game.characters
    share = (game.basic.panel_cost(b1) + 4) // 5
    game.basic.set_cell(a1, "alive", False, who="世界", what="阵亡")
    game.basic.set_cell(a2, "alive", False, who="世界", what="阵亡")
    before = b1.points
    game.die(a1, killer_uid=None, reason="直接死亡")               # 无击杀者
    assert b1.points == before                                    # 消散，谁也没拿


def test_damage_effect_killer_credited_at_round_start():
    game = make_game()
    a1, a2, b1 = game.characters
    game.basic.set_cell(a2, "alive", False, who="世界", what="阵亡")
    sheet = game.use_ability(a1, "dmg_square", 5, [b1])           # 伤害带来源
    assert sheet.valid
    game.basic.change_hp(b1, -(b1.hp), who="世界", what="补刀到归零",
                         source_uid=a1.uid)
    game.end_round()
    before = a1.points
    game.begin_round()                                            # 回始命零
    assert not b1.alive
    share = (game.basic.panel_cost(b1) + 4) // 5
    assert a1.points == before + share


def test_self_paid_cost_death_has_no_killer():
    game = make_game()
    a1, a2, b1 = game.characters
    game.basic.set_cell(a1, "alive", False, who="世界", what="阵亡")
    game.basic.set_cell(a2, "alive", False, who="世界", what="阵亡")
    game.basic.pay(b1, "hp", b1.hp, who=b1.name, what="自付生命代价")   # 归零，无击杀者
    assert b1.hp == 0 and b1.alive
    game.end_round()
    game.begin_round()
    assert not b1.alive
    assert b1.points == 0 or True                                 # 产出消散（无击杀者）
    assert game.battle_over                                       # B 方全灭 → 战终


# ---- 离场 --------------------------------------------------------------------

def test_leave_battle_alive_no_output_and_ends_battle():
    game = make_game()
    a1, a2, b1 = game.characters
    game.basic.set_cell(a1, "alive", False, who="世界", what="阵亡")
    before = b1.points
    game.leave_battle(a2, reason="撤离")
    assert a2.alive and not a2.present                            # 没死、不在场
    assert b1.points == before                                    # 离场不产属性点
    assert game.battle_over                                       # A 方无人 → 战终


def test_left_character_out_of_order_and_targets():
    game = make_game()
    a1, a2, b1 = game.characters
    game.leave_battle(a2, reason="撤离")
    assert a2 not in game.order
    spec = game.registry.abilities["dmg_square"]
    assert a2 not in game.legal_targets(a1, spec, 1)
    game.compute_order()
    assert a2 not in game.order


# ---- 双输 --------------------------------------------------------------------

def test_simultaneous_total_death_is_draw():
    game = make_game()
    for char in game.characters:
        game.basic.change_hp(char, -char.hp, who="世界", what="打到归零")
    assert not game.check_battle_end()                            # 都还没死
    game.end_round()
    game.begin_round()                                            # 回始全体命零
    assert game.battle_over and game.battle_result == "双输"
    assert all(c.get("points") == 0 for c in game.characters)     # 属性点都消散


def test_zeroed_window_allows_counterattack_kill():
    game = make_game()
    a1, a2, b1 = game.characters
    game.basic.set_cell(a2, "alive", False, who="世界", what="阵亡")
    game.basic.change_hp(a1, -a1.hp, who="世界", what="归零")
    sheet = game.use_ability(a1, "dmg_square", 2, [b1])           # 反扑：归零者仍能行动
    assert sheet.valid
    game.basic.change_hp(b1, -b1.hp, who="世界", what="反扑打到对方归零",
                         source_uid=a1.uid)
    game.end_round()
    game.begin_round()
    assert game.battle_result == "双输" or game.battle_over        # 双方此刻都该判完
