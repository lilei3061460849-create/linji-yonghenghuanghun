# 层级：实现层
"""任务清单 B 批5：代价与跨战（冷却/枯竭/失忆/抵扣/同担倍付/面板代价）。

正文口径：
- 冷却X：发动后再打完 X 场才能再用；X 不超过法限由数据自管。
- 枯竭X：登记待扣额度（支付时不改当前法力/法限）；进入下一场战斗的战始、
  法力按法限补满后 -X（最低 0），随后清除登记，同一笔只结算一次。
- 失忆X：本次轮回永久失去自身拥有的 X 种道纹，无法再次获得（跨战场仍有效）。
- 抵扣（分摊类先结算抵扣，再平分剩余实际支付）：消耗抵扣类遗物 Y 点耐久，
  抵消 Y 点同类型代价；未被抵消的剩余代价照常支付。
- 同担倍付X：目标额外支付 X 倍相同资源，按支付者的名义支付量计算，不是代付；
  目标资源不足扣至 0，生命不足正常命零；只同担资源类代价，不分摊出手。
- 法力X：一场一池，战始给满，回合间不回填，战终复原。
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

TRIAL_HEART = {"key": "trial_heart", "name": "试验·心核", "durability": 10,
               "offset_type": "mana", "text": "消耗Y点耐久，抵消Y点同类型代价。"}


def make_char(uid, name, faction, *, mana=12, blood=30, hp=30) -> Character:
    return Character(
        uid, name, race_key="race_microlight", faction_key=faction,
        mana_limit=mana, blood_limit=blood, hp=hp, mana=mana,
    )


def make_game(*, seed=9, begin=True, side="B") -> Game:
    chars = [make_char("a1", "阿甲", "A"), make_char("b1", "伯一", side)]
    game = Game(chars, Registry(), seed=seed)
    for entry in ABILITIES:
        game.registry.install_ability(entry)
    for char in chars:
        game.basic.grant_ability(char, "dmg_square", "acquired",
                                 who="世界", what="持有伤害类道纹")
    if begin:
        game.begin_round()
    return game


def act(game: Game, char: Character, key: str, x: int, targets,
        *, params: dict | None = None) -> Any:
    """每张结算单补 1 次出手（一次轮到可连用攒下的出手，这里各测各的）。"""
    game.basic.gain_action(char, 1, what="测试补出手")
    return game.use_ability(char, key, x, targets, params=params)


def next_battle(game: Game, *, seed=10, side_size=2) -> Game:
    """角色复用开新一场：活着的原角色＋新怪（轮回内状态延续）。"""
    fresh = [make_char(f"n{i}", f"新怪{i}", "B") for i in range(1, side_size + 1)]
    game2 = Game([c for c in game.characters if c.alive] + fresh,
                 game.registry, seed=seed)
    game2.begin_round()
    return game2


def finish_battle(game: Game, killer: Character) -> None:
    """把对面全收掉 → 战终（顺带跑战终清理）。"""
    for char in [c for c in game.characters if c.alive and c.faction_key != "A"]:
        game.die(char, killer_uid=killer.uid, reason="直接死亡（收尾）")


# ---- 冷却X -------------------------------------------------------------------

def test_cooldown_registers_blocks_and_clears_after_battle():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_fatigue", "acquired",
                             who="世界", what="试验能力")
    sheet = act(game, a1, "trial_fatigue", 1, [b1])
    assert sheet.valid and a1.cooldowns.get("trial_fatigue") == 1
    sheet = act(game, a1, "trial_fatigue", 1, [b1])
    assert not sheet.valid and "冷却" in sheet.forbid_reason
    finish_battle(game, a1)                                   # 再打完 1 场
    assert a1.cooldowns.get("trial_fatigue") == 0
    game2 = next_battle(game)
    target = [c for c in game2.characters if c.faction_key == "B"][0]
    sheet = act(game2, a1, "trial_fatigue", 1, [target])
    assert sheet.valid and a1.cooldowns.get("trial_fatigue") == 1


def test_cooled_ability_never_counts_as_valid_action():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_fatigue", "acquired",
                             who="世界", what="试验能力")
    act(game, a1, "trial_fatigue", 1, [b1])
    game.basic.remove_ability(a1, "dmg_square", who="世界", what="只留冷却中的能力")
    assert not game.has_valid_action(a1)                      # 冷却中的不算可发动


# ---- 枯竭X -------------------------------------------------------------------

def test_depletion_registers_now_settles_once_next_battle():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_fatigue", "acquired",
                             who="世界", what="试验能力")
    act(game, a1, "trial_fatigue", 1, [b1])
    assert a1.depletion == 2 and a1.mana == 10                # 登记不改当前法力
    finish_battle(game, a1)
    assert a1.depletion == 2                                  # 战终不清登记
    game2 = next_battle(game)
    assert a1.mana == 10 and a1.depletion == 0                # 给满12→扣2→10，登记清零


def test_mana_pool_not_refilled_between_rounds():
    game = make_game()
    a1, _ = game.characters
    game.basic.set_cell(a1, "mana", 1, who="世界", what="耗到只剩1")
    game.end_round()
    game.begin_round()
    assert a1.mana == 1                                       # 回合间不回填（战始才给满）


# ---- 失忆X -------------------------------------------------------------------

def test_forget_removes_and_blocks_regrant_across_battles():
    game = make_game()
    a1 = game.characters[0]
    game.basic.grant_ability(a1, "trial_forget", "acquired",
                             who="世界", what="试验能力")
    sheet = act(game, a1, "trial_forget", 1, [a1],
                params={"forget": ["dmg_square"]})
    assert sheet.valid
    assert a1.ability("dmg_square") is None and a1.forgotten == ["dmg_square"]
    assert game.basic.grant_ability(a1, "dmg_square", "acquired",
                                    who="世界", what="再获得") is None
    game2 = next_battle(game)
    assert game2.basic.grant_ability(a1, "dmg_square", "acquired",
                                     who="世界", what="下一场再获得") is None
    assert a1.forgotten == ["dmg_square"]                     # 本轮回内跨战场仍有效


def test_forget_with_invalid_selection_settles_nothing():
    game = make_game()
    a1 = game.characters[0]
    game.basic.grant_ability(a1, "trial_forget", "acquired",
                             who="世界", what="试验能力")
    sheet = act(game, a1, "trial_forget", 1, [a1],
                params={"forget": ["nope"]})                  # 不是自己拥有的道纹
    assert not sheet.valid
    assert a1.ability("dmg_square") is not None and a1.forgotten == []


# ---- 抵扣 --------------------------------------------------------------------

def test_offset_consumes_durability_before_resource():
    game = make_game()
    a1, b1 = game.characters
    game.registry.install_relic(TRIAL_HEART)
    game.basic.grant_ability(a1, "trial_pay_hit", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_relic(a1, "trial_heart", 10, who="世界", what="试验遗物")
    sheet = act(game, a1, "trial_pay_hit", 1, [b1],
                params={"offsets": [{"key": "trial_heart", "amount": 2}]})
    assert sheet.valid
    assert a1.mana == 11 and a1.relics[-1].durability == 8    # 应付3抵2实付1
    assert b1.hp == 29


def test_offset_only_matches_same_type():
    game = make_game()
    a1, b1 = game.characters
    game.registry.install_relic({**TRIAL_HEART, "offset_type": "hp"})
    game.basic.grant_ability(a1, "trial_pay_hit", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_relic(a1, "trial_heart", 10, who="世界", what="试验遗物")
    sheet = act(game, a1, "trial_pay_hit", 1, [b1],
                params={"offsets": [{"key": "trial_heart", "amount": 2}]})
    assert sheet.valid
    assert a1.mana == 9 and a1.relics[-1].durability == 10    # 类型不符：全额付法力


# ---- 同担倍付 ----------------------------------------------------------------

def test_blood_pact_charges_nominal_multiple():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_pay_hit", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_pact", "acquired",
                             who="世界", what="试验能力")
    sheet = act(game, a1, "trial_pay_hit", 1, [b1])
    assert sheet.valid
    assert a1.mana == 9 and b1.mana == 6                      # 名义3×2＝6，不是代付


def test_blood_pact_excludes_actions_and_owner_payments():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_pay_hit", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_pact", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_pay_hit", "acquired",
                             who="世界", what="试验能力")
    b1_actions = b1.actions
    sheet = act(game, a1, "trial_pay_hit", 1, [b1])
    assert sheet.valid and b1.actions == b1_actions           # 出手不同担
    own = act(game, b1, "trial_pay_hit", 1, [a1])
    assert own.valid and b1.mana == 3                         # 6-3：自己付资源不再触发自己


def test_blood_pact_clamps_mana_at_zero():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_pay_hit", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_pact", "acquired",
                             who="世界", what="试验能力")
    game.basic.set_cell(b1, "mana", 2, who="世界", what="法力只剩2")
    sheet = act(game, a1, "trial_pay_hit", 1, [b1])
    assert sheet.valid
    assert b1.mana == 0 and b1.alive                          # 欠6只有2 → 扣至0


def test_blood_pact_hp_shortfall_zeroes_then_dies_at_round_start():
    game = make_game()
    a1, b1 = game.characters
    game.basic.grant_ability(a1, "trial_pay_hp", "acquired",
                             who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_pact", "acquired",
                             who="世界", what="试验能力")
    game.basic.change_hp(b1, -(b1.hp - 4), who="世界", what="生命只剩4")
    sheet = act(game, a1, "trial_pay_hp", 1, [b1])
    assert sheet.valid
    assert b1.hp == 0 and b1.alive                            # 强加代价照付（归零）
    game.end_round()
    game.begin_round()                                        # 回始：判命零
    assert not b1.alive


# ---- 面板代价 ----------------------------------------------------------------

def test_panel_costs_cut_limits_with_sync():
    game = make_game()
    a1 = game.characters[0]
    game.registry.install_ability({
        "key": "trial_slim", "name": "试验·削面板",
        "text": "失去2点法限。",
        "timing": "active", "cost": [{"resource": "action", "expr": "1"},
                                     {"resource": "mana_limit", "expr": "2"}],
        "target": {"mode": "explicit", "count": "1"}, "ops": [],
    })
    game.basic.grant_ability(a1, "trial_slim", "acquired",
                             who="世界", what="试验能力")
    sheet = act(game, a1, "trial_slim", 1, [a1])
    assert sheet.valid
    assert a1.mana_limit == 10 and a1.mana == 10              # 法限 12→10，当前值同步


def test_payment_echo_uses_nominal_even_if_the_original_was_fully_offset():
    game = make_game()
    owner, target = game.characters
    for name in ("血契", "慈悲"):
        game.basic.grant_ability(owner, game.registry.spec_for_name(name).key, "acquired",
                                 who="世界", what="正式道纹")
    game.registry.install_relic(TRIAL_HEART)
    heart = game.basic.grant_relic(owner, "trial_heart", 10, who="世界", what="试验遗物")
    assert act(game, owner, "血契", 2, [target]).valid
    sheet = act(game, owner, "慈悲", 3, [owner], params={"offsets": [{"key": "trial_heart", "amount": 3}]})
    assert sheet.valid and (owner.mana, target.mana, heart.durability) == (10, 6, 7)
    assert [(item.nominal, item.amount, item.echoed) for item in sheet.costs if item.resource == "mana"] == [
        (3, 0, False), (6, 6, True),
    ]
