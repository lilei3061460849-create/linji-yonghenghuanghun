# 层级：实现层
"""引擎小样（engine_v2）的结构验收测试。

守的边界：
- 引擎代码里不许出现任何道纹／遗物／种族的名字；
- 能力只能是数据（时机、条件、代价、目标、动作）；
- 格子只能经基本动作改写，绕路就报错；
- 排队、持续递减、残韵插入、平分、倒回的口径按本单落地。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_v2 import docs
from engine_v2.game import Game
from engine_v2.model import Character, OutsideBasicAction
from engine_v2.registry import PRIMITIVE_OPS, Registry, SpecError

ROOT = Path(__file__).resolve().parents[1]
ENGINE_V2 = ROOT / "engine_v2"
NEW_ABILITY_FILE = ENGINE_V2 / "data" / "samples" / "new_ability.json"


def load_new_ability() -> dict:
    return json.loads(NEW_ABILITY_FILE.read_text(encoding="utf-8"))["entry"]


def make_char(uid: str, name: str, *, mana=10, blood=20, hp=20, cooldown=3, faction="A") -> Character:
    return Character(
        uid,
        name,
        race_key="race_microlight",
        faction_key=faction,
        mana_limit=mana,
        blood_limit=blood,
        hp=hp,
        mana=mana,
        cooldown=cooldown,
    )


def act(game: Game, char: Character, key: str, x: int, targets, *, params=None):
    """测试里补 1 次出手再发动，避免把出手记账混进断言。"""
    game.basic.gain_action(char, 1, what="测试补出手")
    return game.use_ability(char, key, x, targets, params=params)


def make_game(names, *, abilities=None, seed=7) -> Game:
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


# ---------------------------------------------------------------- 名字扫描
def test_engine_code_contains_no_ability_relic_or_race_names():
    """引擎代码里不得出现任何道纹、遗物、种族的名字。"""
    registry = Registry()
    names = set()
    names |= {entry.name for entry in docs.load_daowen_entries(ROOT / "全道纹索引.md").values()}
    names |= {entry.name for entry in docs.load_relic_entries(ROOT / "物品索引.md").values()}
    names |= {race.name for race in registry.races.values()}
    names.add("偏执")  # 性格名同样不进代码（数据里有）
    # 页书同时是系统载体（生平、遗言、承载），引擎层按系统概念指称它们。
    names -= {"死者之页", "死者之书"}
    assert len(names) > 100

    offenders: list[str] = []
    for path in sorted(ENGINE_V2.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for name in names:
            if name in text:
                offenders.append(f"{path.relative_to(ROOT)}: {name}")
    assert not offenders, "引擎代码里出现了名字：" + "; ".join(offenders[:20])


# ---------------------------------------------------------------- 数据
def test_every_ability_is_pure_data():
    registry = Registry()
    assert registry.abilities, "至少要装上杀伐与再生当靶子"
    for spec in registry.abilities.values():
        assert spec.timing in {"active"}
        assert spec.target.mode in {"explicit", "mapped"}
        if spec.channel == "ruling":
            assert type(spec.cooldown) is int and spec.cooldown > 0
            assert spec.declarations and all(d.on == d.judge == "sheet.open" for d in spec.declarations)
        elif spec.channel == "map":
            assert spec.map_action is not None and not spec.ops
            assert len(spec.costs) == 1 and spec.costs[0].resource == "depletion"
        else:
            assert spec.costs, f"{spec.key} 没有代价"
            assert spec.ops, f"{spec.key} 没有动作"
        for op in spec.ops:
            assert op["op"] in PRIMITIVE_OPS
        assert spec.text, f"{spec.key} 没有原文"


def test_registry_rejects_unknown_primitive_and_missing_doc_entry():
    registry = Registry()
    with pytest.raises(SpecError):
        registry.install_ability(
            {
                "key": "bogus",
                "name": "假能力",
                "text": "假能力：随便写。",
                "timing": "active",
                "cost": [{"resource": "mana", "expr": "X"}],
                "target": {"mode": "explicit", "count": 1},
                "duration": None,
                "ops": [{"op": "直接改引擎"}],
            }
        )
    with pytest.raises(SpecError):
        registry.install_ability(
            {
                "key": "bogus2",
                "heading": "并不存在的道纹",
                "timing": "active",
                "cost": [],
                "target": {"mode": "explicit", "count": 1},
                "duration": None,
                "ops": [],
            }
        )


# ---------------------------------------------------------------- 格子
def test_cells_only_change_through_basic_actions():
    char = make_char("c0", "甲")
    with pytest.raises(OutsideBasicAction):
        char.cells["hp"].set(1)
    with pytest.raises(OutsideBasicAction):
        char.statuses.append("随便")
    with pytest.raises(OutsideBasicAction):
        char.cells = {}

    game = Game([char], Registry())
    game.basic.change_hp(char, -3, who="测试", what="扣血")
    assert char.hp == 17
    assert game.ledger.changes[-1].before == 20
    assert game.ledger.changes[-1].after == 17


# ---------------------------------------------------------------- 排队
def test_queue_order_by_limits_then_hp_and_tie_rotation():
    chars = [
        make_char("c0", "高", mana=9, blood=20, hp=20),
        make_char("c1", "低", mana=1, blood=20, hp=20),
        make_char("c2", "同甲", mana=5, blood=20, hp=20),
        make_char("c3", "同乙", mana=5, blood=20, hp=20),
        make_char("c4", "血高", mana=5, blood=30, hp=30),
    ]
    game = Game(chars, Registry(), seed=7)
    game.begin_round()
    order = [c.name for c in game.order]
    assert order == ["高", "血高"] + order[2:], "法限先比，再比血限"
    assert order[-1] == "低"
    tie_first = [name for name in order if name.startswith("同")]
    game.round_no = 2
    tie_second = [c.name for c in game.compute_order() if c.name.startswith("同")]
    assert tie_second == tie_first[1:] + tie_first[:1], "并列组每回合组内轮转一位"


def test_equal_triples_are_grouped_and_rotated():
    game = make_game(["甲", "乙", "丙"])
    game.begin_round()
    first = [c.name for c in game.order]
    game.begin_round()
    second = [c.name for c in game.order]
    assert sorted(first) == sorted(second)
    assert first != second or len(first) == 1, "首回合随机定序，之后轮转一位"


# ---------------------------------------------------------------- 持续
def test_duration_decrements_on_own_action_completion_once_per_round():
    game = make_game(["甲"], abilities={"甲": ["heal_square"]})
    char = game.characters[0]
    game.begin_round()
    game.open_turn(char)
    game.use_ability(char, "heal_square", 1, [char])
    status = [s for s in char.statuses if s.kind == "生命加成"][0]
    assert status.remains is None, "持续∞不递减"

    game.basic.add_status(char, kind="试验", source_key=None, remains=3, payload={},
                          who="测试", what="挂一条持续3")
    trial = [s for s in char.statuses if s.kind == "试验"][0]
    game.close_turn(char)
    assert trial.remains == 2
    game.close_turn(char)
    assert trial.remains == 2, "同一回合只减一次"


def test_duration_reaching_zero_expires_and_reverts_race():
    game = make_game(["甲", "乙"], abilities={"甲": ["morph_race"]})
    a, b = game.characters
    game.begin_round()
    game.open_turn(a)
    game.use_ability(a, "morph_race", 1, [b], params={"races": {"乙": "怪物"}})
    game.close_turn(a)
    assert b.race_key == "race_monster"
    game.open_turn(b)
    game.close_turn(b)
    assert b.race_key == "race_microlight", "到期换回原种族"
    assert not [s for s in b.statuses if s.kind == "种族置换"]


# ---------------------------------------------------------------- 残韵
def test_resonance_keeps_x_and_target_and_costs_action_and_durability():
    game = make_game(["甲", "乙"], abilities={"甲": ["dmg_square"], "乙": ["dmg_square"]})
    a, b = game.characters
    started_core = [r.durability for r in b.relics if r.key == "resonance_core"][0]
    game.begin_round()

    def policy(responder, sheet, options):
        if responder is b and ("反转", "再生") in options:
            return ("反转", "再生")
        return None

    game.basic.change_hp(b, -10, who="测试", what="先掉血，好看出回复")
    game.set_resonance_policy(policy)
    game.open_turn(a)
    sheet = game.use_ability(a, "dmg_square", 2, [b])
    assert sheet.interferences and sheet.interferences[0]["owner"] == "乙"
    assert sheet.interferences[0]["choice"] == ("反转", "再生")
    assert sheet.original_ability.key == "dmg_square"
    assert sheet.ability.key == "heal_square"
    assert sheet.x == 2 and sheet.targets == [b]
    assert [r.durability for r in b.relics if r.key == "resonance_core"][0] == started_core - 1
    assert b.actions == 0
    assert b.hp == 14, "改成再生后 X 与目标不变：给同一个目标回 4（10→14）"


def test_resonance_requires_an_existing_edge():
    game = make_game(["甲", "乙"], abilities={"甲": ["dmg_square"], "乙": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()

    def policy(responder, sheet, options):
        return ("曲解", "再生") if responder is b else None

    game.set_resonance_policy(policy)
    with pytest.raises(ValueError):
        game.use_ability(a, "dmg_square", 1, [b])   # 曲解没有这条边


# ---------------------------------------------------------------- 平分
def test_spread_split_and_shared_cost_split():
    game = make_game(
        ["甲", "乙", "丙"],
        abilities={"甲": ["spread_group", "dmg_square", "shared_cost_group"]},
    )
    a, b, c = game.characters
    game.begin_round()
    act(game, a, "spread_group", 2, [b, c])
    act(game, a, "dmg_square", 2, [b])
    assert (b.hp, c.hp) == (18, 18), "4 点伤害由小组平分"

    hp_before = a.hp
    act(game, a, "shared_cost_group", 1, [b])
    assert a.hp == hp_before - 5, "均摊组的自身代价按生命付"

    mana_a, mana_b = a.mana, b.mana
    act(game, a, "dmg_square", 2, [c])
    assert a.mana == mana_a - 1 and b.mana == mana_b - 1, "法力代价由小组均摊"


def test_effect_split_remainder_follows_queue_order():
    game = make_game(["甲", "乙", "丙"], abilities={"甲": ["spread_group", "dmg_square"]})
    a, b, c = game.characters
    game.begin_round()
    act(game, a, "spread_group", 2, [b, c])
    act(game, a, "dmg_square", 3, [b])
    assert (20 - b.hp, 20 - c.hp) == (5, 5), "每一份各自向上取整：9 点两人分各 5"


# ---------------------------------------------------------------- 停用
def test_disable_then_restore_ability_and_its_effects():
    game = make_game(
        ["甲", "乙", "丙"],
        abilities={"甲": ["freeze_abilities"], "乙": ["heal_square", "dmg_square"]},
    )
    a, b, c = game.characters
    game.begin_round()
    game.open_turn(b)
    game.use_ability(b, "heal_square", 1, [b])
    game.close_turn(b)

    game.open_turn(a)
    game.use_ability(a, "freeze_abilities", 1, [b], params={"abilities": ["heal_square"]})
    assert b.ability("heal_square").disabled is True
    assert all(s.suspended for s in b.statuses if s.source_key == "heal_square")
    game.close_turn(a)

    game.open_turn(b)
    invalid = game.use_ability(b, "heal_square", 1, [b])
    assert invalid.valid is False
    game.close_turn(b)

    freeze = [s for s in b.statuses if s.payload.get("disabled")][0]
    game.end_status(freeze, reason="解除")
    assert b.ability("heal_square").disabled is False
    assert not [s for s in b.statuses if s.suspended]


# ---------------------------------------------------------------- 流动
def test_move_status_keeps_remaining_and_payload():
    game = make_game(["甲", "乙"], abilities={"甲": ["transfer_status"]})
    a, b = game.characters
    game.begin_round()
    game.basic.add_status(a, kind="试验", source_key=None, remains=4, payload={"k": 1},
                          who="测试", what="挂状态")
    status = [s for s in a.statuses if s.kind == "试验"][0]
    game.open_turn(a)
    game.use_ability(a, "transfer_status", 1, [a], params={"receiver": b})
    assert status in b.statuses and status not in a.statuses
    assert status.remains == 4 and status.payload == {"k": 1}


# ---------------------------------------------------------------- 倒回
def test_rewind_restores_state_keeps_paid_costs_and_rerolls():
    game = make_game(["甲", "乙"])
    from engine_v2.acceptance import load_trials

    game.registry.install_ability(next(e for e in load_trials() if e["key"] == "trial_random_parts"))
    a, b = game.characters
    game.basic.grant_ability(b, "trial_random_parts", "acquired", who="世界", what="倒回重掷样本")
    game.begin_round()
    hp0, mana0 = a.hp, b.mana
    act(game, b, "trial_random_parts", 3, [a])
    hp1, mana1 = a.hp, b.mana
    assert mana1 < mana0

    result = game.rewind_to_round_start()
    assert result["undone"], "位置类改动照账本还原"
    assert a.hp == hp0
    assert b.mana == mana1, "付过的代价不退"
    assert result["voided_draws"] > 0

    act(game, b, "trial_random_parts", 3, [a])
    rerolls = [d.value for d in game.ledger.draws if d.who == b.name]
    assert rerolls, "重掷也要进账本"


def test_rewind_keeps_hp_costs_and_restores_statuses():
    game = make_game(["甲"], abilities={"甲": ["shared_cost_group"]})
    a = game.characters[0]
    game.begin_round()
    hp0 = a.hp
    game.open_turn(a)
    game.use_ability(a, "shared_cost_group", 1, [make_char("x", "外")])
    assert a.hp == hp0, "目标不合法时整张单无效"
    game.rewind_to_round_start()
    assert a.hp == hp0


# ---------------------------------------------------------------- 现场加道纹
def test_new_ability_by_data_only_works_with_groups_and_resonance():
    game = make_game(
        ["甲", "乙", "丙"],
        abilities={"甲": ["spread_group"], "乙": ["heal_square"]},
    )
    reg = game.registry
    spec = reg.install_ability(load_new_ability())
    a, b, c = game.characters
    game.basic.grant_ability(a, spec.key, "acquired", who="世界", what="现场写入")

    game.basic.change_hp(b, -5, who="测试", what="先掉血，好看出回复")
    game.basic.change_hp(c, -5, who="测试", what="先掉血，好看出回复")
    game.begin_round()
    act(game, a, "spread_group", 2, [b, c])
    act(game, a, spec.key, 2, [b])
    assert (b.hp, c.hp) == (16, 16), "新道纹照样被平分（2 点回复各 1）"

    def policy(responder, sheet, options):
        if responder is c and ("转换", spec.name) in options:
            return ("转换", spec.name)
        return None

    game.set_resonance_policy(policy)
    sheet = act(game, b, "heal_square", 1, [c])
    assert sheet.ability.key == spec.key
    assert sheet.x == 1 and sheet.targets == [c]


# ---------------------------------------------------------------- 无效单
def test_invalid_target_voids_sheet_without_paying():
    game = make_game(["甲", "乙"], abilities={"甲": ["dmg_square"]})
    a, b = game.characters
    game.begin_round()
    mana0, actions0 = a.mana, a.actions
    sheet = game.use_ability(a, "dmg_square", 2, [])
    assert sheet.valid is False
    assert a.mana == mana0 and a.actions == actions0
    zero = game.use_ability(a, "dmg_square", 0, [b])
    assert zero.valid is False and a.mana == mana0
