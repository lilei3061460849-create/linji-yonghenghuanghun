"""Run the shipped v1 public action and v2 JSON action against identical fixtures."""
from dataclasses import dataclass

import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Relic
from engine_v2.game import Game
from engine_v2.model import Character
from tests.setup_support import grant_extra_actions

SOURCE = {"who": "迁移对照", "what": "设置对照面板"}


@dataclass
class Pair:
    old: GameEngine
    new: Game
    legacy: list[Entity]
    modern: list[Character]

    def give(self, name):
        self.legacy[0].dao_wen[name] = DaoWenInstance(DaoWen(name, "", "", "", ""))
        spec = self.new.registry.spec_for_name(name)
        if spec.settlement_category is not None:
            assert spec.settlement_category == DaoWenEngine.contract_for(name).category
        self.new.basic.grant_ability(self.modern[0], spec.key, self.new.ability_origin(spec), **SOURCE)
        return spec

    def cast(self, name, x, target=None, *, params=None, legacy_params=None, valid=True):
        self.old.state.turn_side = "player_side"
        self.legacy[0].actions_used_this_round = 0
        self.new.basic.set_cell(self.modern[0], "actions", self.legacy[0].action_count, **SOURCE)
        old_args = {"daowen_name": name, "x": x, "trigger_spell_choices": {}}
        if target is not None:
            old_args["target_ref"] = "player:0" if target == 0 else f"enemy:{target - 1}"
        old = self.old.execute_action("use_daowen", {**old_args, **(legacy_params or {})})
        sheet = self.new.use_ability(self.modern[0], name, x, [] if target is None else [self.modern[target]],
                                     params=params)
        assert old["success"] == sheet.valid == valid, (old.get("error"), sheet.forbid_reason)
        self.assert_panels()
        return sheet

    def panels(self):
        return [(c.hp, c.mana, c.points, c.fake_points) for c in self.modern]

    def assert_panels(self):
        old_panels = [(entity.current_hp, entity.current_mana,
                       self.old.state.attribute_points if i == 0 else entity.attribute_points,
                       self.old.state.fake_attribute_points if i == 0 else entity.fake_attribute_points)
                      for i, entity in enumerate(self.legacy)]
        assert old_panels == self.panels()

    def set_value(self, i, field, value):
        legacy_field = {"hp": "current_hp", "mana": "current_mana",
                        "points": "attribute_points", "fake_points": "fake_attribute_points"}[field]
        dest = self.old.state if i == 0 and field in {"points", "fake_points"} else self.legacy[i]
        setattr(dest, legacy_field, value)
        self.new.basic.set_cell(self.modern[i], field, value, **SOURCE)


@pytest.fixture
def pair(tmp_path):
    legacy = [Entity(name, "轮回者" if i == 0 else "怪物", current_hp=151, blood_limit=151,
                     mana_limit=30, current_mana=30, attribute_points=25)
              for i, name in enumerate(("甲", "乙", "丙"))]
    modern = [Character(str(i), e.name, race_key="race_npc", faction_key="ally" if i == 0 else "enemy",
                        blood_limit=151, hp=151, mana_limit=30, mana=30, points=25)
              for i, e in enumerate(legacy)]
    old = GameEngine(db_path=str(tmp_path / "rulings.db"), save_dir=str(tmp_path / "saves"), autosave=False)
    old.state.player, old.state.enemies = legacy[0], legacy[1:]
    old.state.phase, old.state.combat_subphase = "in_combat", "player_actions"
    old.state.attribute_points = 25
    old.combat._bind_existing_hp_hooks()
    new = Game(modern, seed=17)
    new.begin_round()
    return Pair(old, new, legacy, modern)


@pytest.mark.parametrize(("name", "x", "target", "caster_after", "target_after"), [
    ("假钞", 3, None, (151, 27, 25, 6), (151, 30, 25, 0)),
    ("烁金", 2, 1, (151, 28, 25, 0), (151, 30, 9, 0)),
    ("燃命", 2, None, (143, 9, 25, 0), (151, 30, 25, 0)),
    ("折年", 2, None, (151, 19, 23, 0), (151, 30, 25, 0)),
    ("聚能", 1, None, (151, 25, 25, 0), (151, 30, 25, 0)),
    ("自愈", 1, None, (136, 30, 24, 0), (151, 30, 25, 0)),
    ("连击", 3, 1, (145, 30, 25, 0), (148, 30, 25, 0)),
    ("断脉", 2, 1, (151, 30, 23, 0), (139, 30, 25, 0)),
    ("买命", 3, 1, (151, 30, 22, 0), (148, 30, 25, 0)),
    ("冲击", 2, 1, (141, 28, 25, 0), (151, 30, 25, 0)),
])
def test_migrated_casts_match_old_game(pair, name, x, target, caster_after, target_after):
    pair.give(name)
    if name in {"聚能", "折年", "燃命"}:
        pair.set_value(0, "mana", 7)
    if name == "聚能":
        grant_extra_actions(pair.legacy[0], 1)
    if name == "自愈":
        pair.set_value(0, "hp", 100)
    if name == "烁金":
        pair.set_value(1, "fake_points", 4)
    sheet = pair.cast(name, x, target)
    assert pair.panels()[:2] == [caster_after, target_after]
    if name == "冲击":
        assert pair.modern[2].hp == 141 and all(effect.kind == "loss" for effect in sheet.effects)
    if name == "聚能":
        assert pair.legacy[0].actions_used_this_round == 2 and pair.modern[0].actions == 0
    if name == "连击":
        assert [(effect.kind, effect.amount) for effect in sheet.effects] == [("damage", 1)] * 3
    print(f"{name}{x}：旧／新同值 {pair.panels()}")


def test_forgetting_as_cost_refuses_bad_input_then_removes_card_in_both_engines(pair):
    pair.give("点金")
    removed = pair.give("杀伐")
    pair.cast("点金", 1, valid=False)
    assert pair.modern[0].actions == 1 and pair.modern[0].has_ability(removed.key)
    pair.cast("点金", 1, params={"forget": [removed.key]}, legacy_params={"forget_daowen": ["杀伐"]})
    assert pair.panels()[0] == (151, 30, 105, 0) and "杀伐" not in pair.legacy[0].dao_wen
    assert not pair.modern[0].has_ability(removed.key) and removed.key in pair.modern[0].forgotten
    print("点金1：未提交拒绝；提交后旧／新真点 25→105、均永久移除杀伐")


def test_shields_pierce_direct_loss_and_single_hit_layers_match_old_game(pair):
    for name in ("铸盾", "化力", "连击", "买命", "断脉", "杀伐"):
        pair.give(name)
    target = pair.modern[1]
    pair.cast("铸盾", 2, 1)
    assert pair.legacy[1].shield == target.statuses[0].values["block"] == 4
    pair.cast("断脉", 2, 1)
    assert target.hp == 139 and pair.legacy[1].shield == target.statuses[0].values["block"] == 4
    pair.cast("化力", 1, 2)
    pair.cast("化力", 1, 2)
    third = pair.modern[2]
    assert pair.legacy[2].get_status_value("化力") == third.statuses[0].values["layers"] == 2
    pair.cast("买命", 3, 2)
    assert third.hp == 148 and third.statuses[0].values["layers"] == 2
    pair.cast("连击", 3, 2)
    assert not pair.legacy[2].has_status("化力") and not third.statuses and third.hp == 147
    print("铸盾/化力：穿透打 12 不耗 4 格挡；直接失血 3 不耗 2 化力；三段连击只漏最后 1 段")


def issue_items(pair):
    _, holder, _ = pair.modern
    old_holder = pair.legacy[1]
    old_holder.relics = []
    for key, label, current, cap, locked in (
        ("trial_ordinary", "工作件", 1, 4, False), ("trial_empty", "空壳", 0, 4, False),
        ("trial_bound", "绑定件", 1, 4, True), ("trial_endless", "无上限", None, None, False),
    ):
        raw = {"key": key, "name": label, "durability": cap}
        if locked:
            raw["fixed_personality"] = "paranoid"
        pair.new.registry.install_relic(raw)
        pair.new.basic.grant_relic(holder, key, current, **SOURCE)
        old_holder.relics.append(Relic(label, current_uses=current, max_uses=cap,
                                      personality="偏执" if locked else "猜疑",
                                      paranoia_owner_id=old_holder.runtime_id if locked else None))


def item_panels(pair, *, equal=True):
    current = [(item.durability, item.max_durability) for item in pair.modern[1].relics]
    legacy = [(item.current_uses, item.max_uses) for item in pair.legacy[1].relics]
    if equal:
        assert current == legacy
    return legacy, current


def test_bulk_durability_uses_finite_instances_and_owner_protections(pair):
    for name in ("炽热", "淬火", "熔化"):
        pair.give(name)
    issue_items(pair)
    _, target, _ = pair.modern
    original = list(target.relics)
    pair.cast("炽热", 1, 1)
    assert item_panels(pair)[1] == [(0, 4), (0, 4), (1, 4), (None, None)]
    assert target.relics == original  # 磨损到零不销毁。
    pair.cast("淬火", 3, 1)
    assert item_panels(pair)[1] == [(3, 4), (3, 4), (1, 4), (None, None)]
    pair.cast("炽热", 2, 1)
    assert item_panels(pair)[1] == [(1, 4), (1, 4), (1, 4), (None, None)]
    pair.cast("熔化", 1, 1)
    assert item_panels(pair)[1] == [(1, 4), (None, None)] and target.relics == original[2:]
    print("炽热/淬火/熔化：新旧工作件 1→0→3→1→销毁，外人不改绑定件 1/4，无上限件不受影响")


def test_recast_explicit_item_and_non_refundable_payment_on_rewind(pair):
    pair.give("重铸")
    issue_items(pair)
    _, target, _ = pair.modern
    relic = target.relics[0]
    pair.new.begin_round()
    pair.cast("重铸", 1, 1, valid=False, params={"choices": {"relics": {target.uid: [target.relics[2].pickup_seq]}}},
              legacy_params={"item_name": "绑定件"})
    assert item_panels(pair)[1][0] == (1, 4) and pair.modern[0].mana == 30
    pair.cast("重铸", 1, 1, params={"choices": {"relics": {target.uid: [relic.pickup_seq]}}},
              legacy_params={"item_name": "工作件"})
    before, after = item_panels(pair, equal=False)
    assert all(items[0][0] == items[0][1] and 1 <= items[0][0] <= 2 for items in (before, after))
    assert before[1:] == after[1:] == [(0, 4), (1, 4), (None, None)]
    assert pair.new.ledger.draws[-1].value == after[0][0]
    pair.new.rewind_to_round_start()
    assert (relic.durability, relic.max_durability, pair.modern[0].mana) == (1, 4, 27)
    print(f"重铸1：旧掷 {before[0]}，新掷 {after[0]}（都在 [1,2]）；倒回恢复新件 (1,4)，法力代价 3 不退")


def test_status_can_block_manual_relic_without_mutating_equipped_item(pair):
    pair.give("锈蚀")
    caster = pair.modern[0]
    legacy = Relic("储能电池", current_uses=2, max_uses=2)
    pair.old.state.relics = [legacy]
    item = pair.new.basic.grant_relic(caster, "free_crystal", 2, **SOURCE)
    pair.cast("锈蚀", 1, 0)
    pair.old.state.turn_side = "player_side"
    pair.legacy[0].actions_used_this_round = 0
    pair.new.basic.gain_action(caster, 1, what="测试准备使用")
    assert not pair.old.execute_action("use_relic", {"name": legacy.name})["success"]
    assert not pair.new.use_relic(caster, item, target=pair.modern[1]).valid
    assert legacy.current_uses == item.durability == 2 and pair.new.relic_passive(caster, item)
    pair.new.close_turn(caster)
    assert pair.new.relic_active(caster, item)
    print("锈蚀1：旧／新主动遗物均被拒，耐久 2 不扣；新引擎到期恢复可用")
