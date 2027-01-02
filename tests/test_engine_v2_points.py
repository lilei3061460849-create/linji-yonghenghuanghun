# 层级：实现层
"""任务清单 B 批2：属性点（池与计价 / 逐点透支 / 假属性点）。

正文口径：
- 开局 25 点；计价 1 属性点＝6 血限、2 属性点＝1 法限；兑换仅限战前（引擎提供动词）。
- 属性点类代价可透支：先花空闲池（先假后真），不足部分逐点选扣面板（扣血限/扣法限）
  或记负债；未提交逐点选择（或选择不合法）时拒绝发动、零扣费。
- 假属性点：加面板不占出手、只同步上限与当前值（法力不补满）；移除时当前值同步扣减；
  不计入面板折算与产出。
- 面板折算值＝⌈血限÷6⌉＋法限×2（不计假点增量）；负债上限按生效血限/法限。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
TRIGGERS = json.loads(
    (ROOT / "engine_v2" / "data" / "samples" / "trial_triggers.json")
    .read_text(encoding="utf-8"))


def make_char(uid, name, *, faction="A", mana=10, blood=30, hp=30) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana,
    )


def make_game(*, seed=5) -> Game:
    chars = [make_char("a1", "阿甲"), make_char("b1", "伯一", faction="B", mana=12)]
    game = Game(chars, Registry(), seed=seed)
    game.begin_round()
    return game


def install(game: Game, key: str) -> None:
    entry = next(e for e in TRIGGERS["entries"] if e["key"] == key)
    game.registry.install_ability(entry)


# ---- 池与计价 ---------------------------------------------------------------

def test_default_points_25_and_fake_zero():
    char = make_char("x", "新")
    assert char.points == 25            # 正文「属性」：开局 25 点
    assert char.fake_points == 0


def test_exchange_blood_and_mana_rates_and_sync():
    game = make_game()
    a1 = game.characters[0]
    game.basic.exchange_points(a1, "blood", 2, who="世界")
    assert (a1.points, a1.blood_limit, a1.hp) == (23, 42, 42)   # 1点=6血限，当前同步
    game.basic.set_cell(a1, "mana", 3, who="世界", what="空扣法力")  # 验证“只同步、不补满”
    game.basic.exchange_points(a1, "mana", 2, who="世界")
    assert (a1.points, a1.mana_limit, a1.mana) == (19, 12, 5)   # 2点=1法限，当前+1不补满


def test_exchange_insufficient_raises():
    game = make_game()
    a1 = game.characters[0]
    with pytest.raises(ValueError):
        game.basic.exchange_points(a1, "mana", 13, who="世界")   # 要 26 点，池 25


def test_exchange_odd_mana_units_forbidden_for_fake_only():
    game = make_game()
    a1 = game.characters[0]
    game.basic.gain_fake_points(a1, 3, who="世界")
    with pytest.raises(ValueError):
        game.basic.apply_fake_to_panel(a1, "mana", 3, who="世界")  # 法限档须偶数点


# ---- 透支 -------------------------------------------------------------------

def _give_point_cost(game: Game, char: Character) -> None:
    install(game, "trial_point_cost")
    game.basic.grant_ability(char, "trial_point_cost", "acquired",
                             who="世界", what="试验能力")


def test_overdraft_blood_and_debt():
    game = make_game()
    a1, b1 = game.characters
    _give_point_cost(game, a1)
    sheet = game.use_ability(a1, "trial_point_cost", 30, [b1], params={
        "point_overdraft": ["blood", "blood", "debt", "debt", "debt"]})
    assert sheet.valid
    assert (a1.points, a1.blood_limit, a1.hp) == (-3, 18, 18)   # 池扣光→扣血限2点→负债3
    assert b1.hp == 0                                            # 30 点伤害照常结算


def test_overdraft_mana_units():
    game = make_game()
    a1, b1 = game.characters
    _give_point_cost(game, a1)
    sheet = game.use_ability(a1, "trial_point_cost", 27, [b1],
                             params={"point_overdraft": ["mana"]})
    assert sheet.valid
    assert (a1.points, a1.mana_limit, a1.mana) == (0, 9, 9)     # 缺口2点=1法限


def test_overdraft_without_choices_refuses_and_costs_nothing():
    game = make_game()
    a1, b1 = game.characters
    _give_point_cost(game, a1)
    held = (a1.points, a1.blood_limit, a1.hp, a1.actions)
    sheet = game.use_ability(a1, "trial_point_cost", 30, [b1])
    assert not sheet.valid
    assert (a1.points, a1.blood_limit, a1.hp, a1.actions) == held  # 零扣费


def test_overdraft_illegal_choices_refuse():
    game = make_game()
    a1, b1 = game.characters
    _give_point_cost(game, a1)
    held = (a1.points, a1.blood_limit, a1.actions)
    sheet = game.use_ability(a1, "trial_point_cost", 30, [b1],
                             params={"point_overdraft": ["mana"]})   # 覆盖2≠缺口30
    assert not sheet.valid
    assert (a1.points, a1.blood_limit, a1.actions) == held
    sheet = game.use_ability(a1, "trial_point_cost", 30, [b1],
                             params={"point_overdraft": ["blood"] * 31})
    assert not sheet.valid                                              # 覆盖31≠30


def test_fake_pool_spent_first():
    game = make_game()
    a1, b1 = game.characters
    _give_point_cost(game, a1)
    game.basic.gain_fake_points(a1, 6, who="世界")
    sheet = game.use_ability(a1, "trial_point_cost", 10, [b1])
    assert sheet.valid
    assert (a1.fake_points, a1.points) == (0, 21)   # 先花假点6，再花真点4


# ---- 假属性点 ---------------------------------------------------------------

def test_fake_apply_to_panel_no_action_cost_and_revoke():
    game = make_game()
    a1 = game.characters[0]
    game.basic.gain_fake_points(a1, 4, who="世界")
    actions = a1.actions
    game.basic.apply_fake_to_panel(a1, "blood", 4, who="世界")
    assert (a1.fake_points, a1.blood_limit, a1.hp, a1.actions) == (0, 54, 54, actions)
    boost = next(s for s in a1.statuses if s.kind == "假点加成")
    game.basic.remove_status(a1, boost, who="世界", what="撤销")
    assert (a1.blood_limit, a1.hp) == (30, 30)      # 上限同步、当前值全额扣回


def test_fake_revoke_zeroing_hp_leds_to_death_at_round_start():
    game = make_game()
    a1 = game.characters[0]
    game.basic.gain_fake_points(a1, 4, who="世界")
    game.basic.set_panel(a1, "blood_limit", 0, who="世界", what="血限归零")
    assert a1.hp == 0 and a1.alive
    game.basic.apply_fake_to_panel(a1, "blood", 4, who="世界")   # 假点续命
    assert (a1.blood_limit, a1.hp, a1.alive) == (24, 24, True)
    boost = next(s for s in a1.statuses if s.kind == "假点加成")
    game.basic.remove_status(a1, boost, who="世界", what="撤销")  # 撤销＝血限归零、当前扣回0
    assert (a1.blood_limit, a1.hp, a1.alive) == (0, 0, True)      # 归零（命零候选）
    game.end_round()
    game.begin_round()                              # 回始判命零
    assert not a1.alive


def test_fake_only_cost_pool_and_insufficient():
    game = make_game()
    a1, b1 = game.characters
    install(game, "trial_fake_cost")
    game.basic.grant_ability(a1, "trial_fake_cost", "acquired", who="世界", what="试验能力")
    game.basic.gain_fake_points(a1, 2, who="世界")
    sheet = game.use_ability(a1, "trial_fake_cost", 2, [b1])
    assert sheet.valid and (a1.fake_points, b1.hp) == (0, 28)
    sheet = game.use_ability(a1, "trial_fake_cost", 1, [b1])
    assert not sheet.valid and b1.hp == 28          # 假池不够，付不起


def test_fake_points_not_counted_in_panel_cost():
    game = make_game()
    a1 = game.characters[0]
    game.basic.gain_fake_points(a1, 4, who="世界")
    game.basic.apply_fake_to_panel(a1, "blood", 4, who="世界")
    # ⌈30/6⌉ + 2×10 = 25（不计假点增量）；生效面板 ⌈54/6⌉ + 2×10 = 29
    assert game.basic.panel_cost(a1) == 25
    assert game.basic.panel_cost(a1, include_fake=True) == 29
    assert game.basic.debt_limit(a1) == 29


def test_clear_fake_points_revokes_and_zeroes_pool():
    game = make_game()
    a1 = game.characters[0]
    game.basic.gain_fake_points(a1, 6, who="世界")
    game.basic.apply_fake_to_panel(a1, "mana", 4, who="世界")
    game.basic.apply_fake_to_panel(a1, "blood", 2, who="世界")
    assert a1.fake_points == 0 and a1.mana_limit == 12 and a1.blood_limit == 42
    game.basic.clear_fake_points(a1, who="世界")
    assert (a1.fake_points, a1.mana_limit, a1.mana) == (0, 10, 10)
    assert (a1.blood_limit, a1.hp) == (30, 30)
    assert not [s for s in a1.statuses if s.kind == "假点加成"]


def test_add_resource_op_grants_fake_points():
    game = make_game()
    a1 = game.characters[0]
    install(game, "trial_fake_gain")
    game.basic.grant_ability(a1, "trial_fake_gain", "acquired", who="世界", what="试验能力")
    sheet = game.use_ability(a1, "trial_fake_gain", 5, [a1])
    assert sheet.valid and a1.fake_points == 5
