"""Run the shipped v1 public action and v2 JSON action against identical fixtures."""
from dataclasses import dataclass

import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Relic, StatusEffect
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
        activated = old["success"] and not old.get("skipped", False)
        assert activated == sheet.valid == valid, (old.get("error"), sheet.forbid_reason)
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
    new = Game(modern, seed=17, book_owner=modern[0])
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


@pytest.mark.parametrize(("name", "pool", "overflow", "limit"), [
    ("增殖", "hp", 158, 151), ("涌潮", "mana", 37, 30),
])
def test_allow_overflow_without_changing_base_panel(pair, name, pool, overflow, limit):
    pair.give(name)
    pair.cast(name, 1, 1)
    target = pair.modern[1]
    assert (target.blood_limit, target.mana_limit) == (151, 30)
    if pool == "hp":
        pair.give("慈悲")
        pair.cast("慈悲", 7, 1)
    else:
        pair.legacy[1].current_mana += 7
        pair.new.basic.change_pool(target, "mana", 7, **SOURCE)
        pair.assert_panels()
    assert target.get(pool) == overflow
    pair.new.close_turn(pair.modern[0])
    assert target.get(pool) == overflow
    pair.new.close_turn(target)
    assert target.get(pool) == limit
    print(f"{name}1：旧／新均允许超限 {overflow}；新引擎在持有人行动完毕才压回 {limit}")


def test_heal_block_does_not_block_panel_sync(pair):
    pair.give("坏死")
    pair.give("慈悲")
    pair.set_value(1, "hp", 140)
    pair.cast("坏死", 1, 1)
    pair.cast("慈悲", 3, 1)
    target = pair.modern[1]
    assert target.hp == 140 and not any(s.event == "heal" for s in pair.new.sheets)
    pair.new.basic.set_panel(target, "blood_limit", 155, **SOURCE)
    assert target.hp == 144
    pair.new.close_turn(target)
    assert pair.new.use_ability(pair.modern[0], "慈悲", 1, [target]).valid is False  # 此回合已花出手。
    pair.new.basic.gain_action(pair.modern[0], 1)
    assert pair.new.use_ability(pair.modern[0], "慈悲", 1, [target]).valid and target.hp == 145
    print("坏死1：旧／新回复同被拦，140 不变；新引擎的血限同步 140→144 不算回复，到期后可治疗")


def test_life_floor_applies_to_damage_and_direct_loss_but_not_immediate_death(pair):
    pair.give("不死")
    pair.give("买命")
    pair.give("连击")
    pair.legacy[1].entity_type = "轮回者"  # 排除低血怪物的救赎分支。
    pair.set_value(1, "hp", 3)
    pair.cast("不死", 1, 1)
    pair.cast("连击", 1, 1)
    pair.cast("买命", 4, 1)
    target = pair.modern[1]
    assert target.hp == 1 and not target.is_zeroed
    assert pair.old.combat._raw_hp_loss(pair.legacy[1], 100)["lost"] == 0
    pair.new.basic.change_hp(target, -100, **SOURCE)
    pair.assert_panels()
    assert pair.new.die(target) and not target.alive
    print("不死1：生命 3→2（伤害）→1（直接失血），地板不豁免独立的直接死亡")


def test_cooldown_ceiling_rejects_before_payment_and_shackle_blocks_only_innate(pair):
    spec = pair.give("束缚")
    pair.give("杀伐")
    pair.give("召唤")
    pair.cast("束缚", 16, 0, valid=False)
    actor = pair.modern[0]
    assert actor.actions == 1 and not actor.cooldowns and not actor.statuses
    pair.new.begin_round()
    pair.cast("束缚", 1, 0)
    assert pair.legacy[0].dao_wen["束缚"].cooldown_remaining == actor.cooldowns[spec.key] == 2
    pair.cast("召唤", 1, valid=False, legacy_params={"creation_mana_limit": 0})
    pair.cast("杀伐", 2, 1)
    pair.new.rewind_to_round_start()
    assert spec.key in actor.cooldowns and actor.cooldowns[spec.key] == 2
    print("束缚：冷却32超法限30，两代均拒；冷却2记账，禁先天不禁杀伐，已支付冷却不倒回")


def test_flight_target_checks_and_expires(pair):
    pair.give("飞行")
    striker = pair.give("慈悲")
    pair.cast("飞行", 1)
    a, b, _ = pair.modern
    assert not pair.old.combat.is_targetable(pair.legacy[1], pair.legacy[0])
    assert a not in pair.new.legal_targets(b, striker, 1)
    assert b in pair.new.legal_targets(a, striker, 1)
    pair.new.basic.grant_ability(b, striker.key, "acquired", **SOURCE)
    actions_mana = b.actions, b.mana
    assert not pair.new.use_ability(b, striker.key, 1, [a]).valid
    assert (b.actions, b.mana) == actions_mana
    pair.new.close_turn(a)
    assert pair.new.use_ability(b, striker.key, 1, [a]).valid
    print("飞行1：只拦非飞行者显选，不扣被拒者法力或出手；到期恢复可选")


def test_only_pressure_status_holders_can_select_others(pair):
    pair.give("压迫")
    striker = pair.give("慈悲")
    pair.cast("压迫", 1, 1)
    a, b, c = pair.modern
    for i, actor in enumerate(pair.modern):
        assert [t for t in pair.modern if t in pair.new.legal_targets(actor, striker, 1)] == [
            t for j, t in enumerate(pair.modern) if pair.old.combat.is_targetable(pair.legacy[i], pair.legacy[j])]
    pair.new.basic.add_status(c, kind="第二名豁免对象", source_key=None, remains=1,
                              payload={"others_select_self": True}, **SOURCE)
    assert pair.new.legal_targets(a, striker, 1) == [a]
    assert pair.new.legal_targets(b, striker, 1) == pair.modern
    assert pair.new.legal_targets(c, striker, 1) == pair.modern
    print("压迫1：三名角色的显选矩阵与旧版一致；多个持有者互不封锁")


def test_off_turn_block_distinguishes_manual_spell_and_automatic_cast(pair):
    pair.give("必中")
    spec = pair.give("慈悲")
    pair.cast("必中", 1, 0)
    a, b, c = pair.modern
    assert a.mutation == pair.legacy[0].mutation_count == 1
    pair.new.basic.gain_action(a, 2)
    steps = [{"ability": spec.key, "x": "1", "target": "caster"}]
    assert pair.new.define_spell(a, "试反应", steps)
    assert pair.new.define_spell(a, "试感应", steps, trigger={"event": "turn.begin"})
    pair.new.open_turn(b)
    pair.new.basic.gain_action(a, 1)
    snapshot = (a.actions, a.mana)
    assert not pair.new.use_ability(a, spec.key, 1, [a]).valid
    pair.new.cast_spell(a, "试反应")
    assert (a.actions, a.mana) == snapshot
    pair.new.open_turn(c)  # 回合开始触发：持有者仍然不是行动者。
    assert pair.new.sheets[-1].valid and pair.new.sheets[-1].automatic
    assert (a.actions, a.mana) == (snapshot[0], snapshot[1] - 1)
    pair.new.open_turn(a)
    assert pair.new.use_ability(a, spec.key, 1, [a]).valid
    print("必中1：只拦手动回合外发动及其法术步骤，自动触发和自身回合照常")


def test_outgoing_damage_modifiers_fold_in_application_order(pair):
    for name in ("强化", "全力", "弱化", "连击", "买命"):
        pair.give(name)
    pair.cast("强化", 1, 0)
    pair.cast("全力", 1, 0)
    pair.cast("弱化", 2, 0)
    attack = pair.cast("连击", 1, 1)
    assert attack.effects[0].amount == 28 and pair.modern[1].hp == 123
    pair.cast("买命", 2, 1)
    assert pair.modern[1].hp == 121
    print("强化→全力→弱化：连击一段 1→3→30→28，直接失血仍只扣2")


def test_damage_conversion_precedes_shields_and_keeps_direct_loss(pair):
    for name in ("铸盾", "永生", "连击", "买命"):
        pair.give(name)
    pair.set_value(1, "hp", 100)
    pair.cast("铸盾", 2, 1)
    pair.cast("永生", 1, 1)
    hits = pair.cast("连击", 3, 1)
    assert [e.kind for e in hits.effects] == ["heal"] * 3
    assert pair.modern[1].hp == 103 and pair.legacy[1].shield == pair.modern[1].statuses[0].values["block"] == 4
    pair.cast("买命", 3, 1)
    assert pair.modern[1].hp == 100
    print("永生：三段伤害先转回复，生命 100→103、格挡仍4；买命直接失血 103→100")


def test_multiply_only_next_actual_loss_and_not_a_blocked_hit(pair):
    for name in ("铸盾", "脆弱", "连击", "买命"):
        pair.give(name)
    pair.cast("铸盾", 1, 1)
    pair.cast("铸盾", 1, 1)
    pair.cast("脆弱", 2, 1)
    pair.cast("连击", 3, 1)
    t = pair.modern[1]
    assert t.hp == 148 and not any(s.values.get("loss_repeat_once") for s in t.statuses)
    pair.cast("买命", 1, 1)
    assert t.hp == 147
    print("脆弱2：格挡吃掉前两段，不耗标记；第三段1实扣3，下一次仍只扣1")


def test_legal_fixed_segment_count_is_not_a_recursion_overflow(pair):
    for i in (0, 1):
        pair.legacy[i].blood_limit = pair.legacy[i].current_hp = 1000
        pair.new.basic.set_panel(pair.modern[i], "blood_limit", 1000, **SOURCE)
    pair.give("连击")
    hits = pair.cast("连击", 257, 1)
    assert (pair.modern[0].hp, pair.modern[1].hp, len(hits.effects)) == (486, 743, 257)


def test_action_surcharge_is_paid_once_and_checked_before_resource_costs(pair):
    pair.give("迟滞")
    pair.give("慈悲")
    pair.cast("迟滞", 1, 0)
    pair.cast("慈悲", 2, 0, valid=False)
    actor = pair.modern[0]
    assert (actor.actions, actor.mana) == (1, 30)
    grant_extra_actions(pair.legacy[0], 1)
    pair.cast("慈悲", 2, 0)
    assert actor.actions == 0 and pair.legacy[0].actions_used_this_round == 2
    print("迟滞1：只有一次出手时零扣费拒绝；有两次时恰付两次，不多扣")


def test_previously_used_lock_does_not_block_new_ability_and_expires(pair):
    healing = pair.give("慈悲")
    pair.give("唯一")
    pair.give("假钞")
    pair.cast("慈悲", 1, 0)
    pair.cast("唯一", 1, 0)
    pair.cast("慈悲", 1, 0, valid=False)
    pair.cast("假钞", 1)
    assert pair.modern[0].get("used_abilities")[healing.key] == 1
    pair.new.close_turn(pair.modern[0])
    pair.legacy[0].tick_status_effects()
    pair.cast("慈悲", 1, 0)
    print("唯一1：已成功发动过的不能重用，新道纹可发动；到期正常恢复")


def test_numbers_revealed_only_to_the_buffed_viewer(pair):
    spec = pair.give("看破")
    assert spec.tags == ("innate",)
    pair.cast("看破", 1, 1)
    a, b, c = pair.modern
    old = pair.old.combat.visible_values_for(pair.legacy[1])
    new = pair.new.visible_values_for(b)
    for i, actor in enumerate(pair.modern):
        assert old[pair.legacy[i].runtime_id]["current_hp"] == new[actor.uid]["hp"]
        assert old[pair.legacy[i].runtime_id]["current_mana"] == new[actor.uid]["mana"]
    assert pair.new.visible_values_for(a) == pair.new.visible_values_for(c) == {}
    pair.new.close_turn(b)
    assert pair.new.visible_values_for(b) == {}
    print("看破1：只有获状态者可见三人面板，实值与旧引擎相同；到期清权限")


def test_extend_only_the_selected_finite_status(pair):
    for name in ("回响", "坏死", "不死", "弱化"):
        pair.give(name)
    pair.cast("坏死", 1, 1)
    pair.cast("不死", 1, 1)
    pair.cast("弱化", 1, 1)
    target = pair.modern[1]
    pair.cast("回响", 2, 1, valid=False)
    pair.cast("回响", 2, 1, valid=False, params={"choices": {"statuses": {target.uid: [target.statuses[-1].sid]}}},
              legacy_params={"status_index": 2})
    pair.cast("回响", 2, 1, params={"choices": {"statuses": {target.uid: [target.statuses[1].sid]}}},
              legacy_params={"status_index": 1})
    assert [s.remains for s in target.statuses] == [1, 3, None]
    assert [s.remaining_rounds for s in pair.legacy[1].status_effects] == [1, 3, -1]
    print("回响2：多候选不明选或选∞都拒；显选后仅所选实例 1→3")


def test_cleanse_lowers_coefficient_before_cost_and_revokes_cap_exemption(pair):
    for name in ("遗忘", "增殖", "慈悲"):
        pair.give(name)
    pair.cast("遗忘", 1, 1, valid=False)
    pair.cast("增殖", 1, 1)
    pair.cast("慈悲", 2, 1)
    assert pair.modern[1].hp == 153
    sheet = pair.cast("遗忘", 2, 1)
    assert sheet.x == 1 and pair.modern[0].mana == 8 and pair.modern[1].hp == 151
    print("遗忘2：目标只有一种持续状态，X降1付20；无限血限撤去，生命由153压回151")


def test_the_official_square_loss_bypasses_block_and_damage_conversion(pair):
    for name in ("杀伐", "铸盾", "化力", "永生"):
        pair.give(name)
    pair.cast("铸盾", 3, 1)
    pair.cast("化力", 1, 1)
    pair.cast("永生", 1, 1)
    sheet = pair.cast("杀伐", 3, 1)
    target = pair.modern[1]
    assert [(e.kind, e.amount) for e in sheet.effects] == [("loss", 9)]
    assert target.hp == 142 and target.statuses[0].values["block"] == 9 and target.statuses[1].values["layers"] == 1
    print("正式杀伐3：9点直接失血，151→142；9格挡、1化力不变，不转为回复")


def test_payment_echo_is_on_the_payer_and_insufficient_resource_goes_to_zero(pair):
    pair.give("血契")
    pair.give("慈悲")
    pair.set_value(1, "mana", 4)
    pair.cast("血契", 2, 1)
    actor, linked, _ = pair.modern
    assert actor.statuses[0].payload["linked_payer"] == linked.uid and not linked.statuses
    pair.cast("慈悲", 3, 0)
    assert (actor.mana, linked.mana, linked.actions) == (25, 0, 1)
    print("血契2：本人实付3法，目标另付名义6法，实有4只扣4；不摊出手")


def test_payment_echo_does_not_echo_its_own_forced_payment(pair):
    pair.give("血契")
    pair.give("慈悲")
    pair.cast("血契", 2, 0)
    sheet = pair.cast("慈悲", 3, 0)
    assert pair.modern[0].mana == 19 and len([it for it in sheet.costs if it.resource == "mana"]) == 2
    print("自向血契不递归：28→25→19，只有一次额外支付")


def test_selected_payment_restriction_blocks_only_its_resource(pair):
    for name in ("怜悯", "束缚", "慈悲"):
        pair.give(name)
    pair.cast("怜悯", 1, 0, params={"choices": {"payment": {"resource": "cooldown"}}},
              legacy_params={"lianmin_cost": "冷却"})
    pair.cast("束缚", 1, 0, valid=False)
    assert not pair.modern[0].cooldowns and pair.modern[0].actions == 1
    pair.cast("慈悲", 1, 0)
    assert pair.modern[0].mana == 24
    print("怜悯1：只封冷却，束缚零扣费拒绝，法力支付的慈悲仍执行")


def test_official_volley_validates_all_parts_before_payment_and_defaults_to_x_each(pair):
    pair.give("阴阳")
    for invalid in ([True, 1], [4], [1, 4], [1.5, 2], [-1, 4]):
        pair.cast("阴阳", 2, 1, valid=False, params={"hit_damages": invalid}, legacy_params={"hit_damages": invalid})
    assert pair.modern[0].actions == 1 and pair.modern[0].mana == 30
    sheet = pair.cast("阴阳", 2, 1)
    assert [e.amount for e in sheet.effects] == [2, 2] and pair.modern[1].hp == 147
    print("阴阳：坏类型、坏段数、超总额均不扣费；省略分配时 X2 为 [2,2]")


def test_shelter_blocks_effect_at_selection_and_consumes_even_zero_hits(pair):
    for name in ("庇护", "阴阳", "慈悲", "冲击"):
        pair.give(name)
    owner, target, third = pair.modern
    pair.cast("庇护", 2, 1)
    pair.set_value(1, "hp", 141)
    area = pair.cast("冲击", 1, 2)
    assert all(e.target is not third for e in area.effects)
    assert target.hp == 136 and target.statuses[0].values["selected_effect_charges"] == 2
    pair.cast("慈悲", 2, 1)
    assert target.hp == 136 and target.statuses[0].values["selected_effect_charges"] == 1
    parts = [0, 4]
    hits = pair.cast("阴阳", 2, 1, params={"hit_damages": parts}, legacy_params={"hit_damages": parts})
    assert hits.effects[0].payload["selection_blocked"] and not target.statuses
    assert target.hp == 132 and owner.mana == 23
    print("庇护2：群效失血不扣次；敌方显选回复、0伤击各用1次，之后4伤实扣")


def test_damage_copies_use_pre_shield_amount_and_write_individual_losses(pair):
    for name in ("阴阳", "铸盾", "破碎"):
        pair.give(name)
    target = pair.modern[1]
    pair.cast("铸盾", 1, 1)
    pair.cast("破碎", 2, 1)
    changes_before = len(pair.new.ledger.changes)
    parts = [5, 1, 0]
    pair.cast("阴阳", 3, 1, params={"hit_damages": parts}, legacy_params={"hit_damages": parts})
    loss = [int(ch.before) - int(ch.after) for ch in pair.new.ledger.changes[changes_before:]
            if ch.target == target.name and ch.field_name == "hp"]
    assert loss == [4, 5, 5, 1] and target.hp == 136
    assert not any(s.kind == "破碎" for s in target.statuses) and not pair.legacy[1].has_status("破碎")
    print("破碎2：5点原伤挡1，实扣4，逐笔复制5、5；下一段只扣1，沿用旧实现单次窗口")


def test_threshold_mark_multiplies_count_only_and_the_monster_leaves_without_kill_output(pair):
    for name in ("扭曲", "慈悲"):
        pair.give(name)
    owner, monster, _ = pair.modern
    pair.new.basic.set_cell(monster, "race_key", pair.new.special.monster_race, **SOURCE)
    pair.set_value(1, "hp", 70)
    pair.cast("扭曲", 4, 1)
    pair.cast("慈悲", 8, 1)
    assert monster.hp == 78 and monster.alive and not monster.present and owner.points == 25
    assert not pair.new.corpses.records and not pair.new.special.pending_redemption
    raw = [item for item in pair.old.state.consumables if item.kind == "infinite_meat"]
    product, = pair.new.special.heal_products
    relic = product["relic"]
    assert len(raw) == 1 and (raw[0].current_uses, raw[0].max_uses) == (1, 1)
    assert relic in owner.relics and (relic.durability, relic.max_durability) == (1, 1)
    print("扭曲4＋慈悲8：实际生命70→78，计128≥121；怪物照旧离场、无击杀产点，入库1/1肉块")


def test_heal_multiplier_uses_capped_single_increase_and_executes_non_monster(pair):
    pair.give("疯长")
    pair.legacy[1].entity_type = "轮回者"
    pair.set_value(0, "points", 100)
    owner, target, _ = pair.modern
    pair.set_value(1, "hp", 87)
    pair.cast("疯长", 15, 1)
    assert target.hp == 147 and target.alive                  # 60 × 2 = 120 < 121
    pair.cast("疯长", 16, 1)
    assert target.hp == 151 and target.alive                  # 名义64，实际4，单笔8 < 121
    pair.set_value(1, "hp", 87)
    pair.cast("疯长", 16, 1)
    assert target.hp == 0 and not target.alive               # 64 × 2 = 128 ≥ 121
    assert owner.points == 53 and not pair.new.special.heal_products
    print("疯长：60实增计120不死；过疗只计8；64实增计128，非怪物命零、不产肉块")


def test_low_hp_execution_bypasses_floor_exempts_selected_and_is_not_a_listener(pair):
    for name in ("不死", "凋零"):
        pair.give(name)
    pair.legacy[1].entity_type = "轮回者"
    pair.legacy[2].mutation_count = 200
    pair.new.basic.set_cell(pair.modern[2], "race_key", pair.new.special.monster_race, **SOURCE)
    pair.new.basic.change_mutation(pair.modern[2], 200, **SOURCE)
    pair.cast("不死", 1, 2)
    pair.set_value(1, "hp", 2)
    pair.set_value(2, "hp", 2)
    owner, protected, doomed = pair.modern
    pair.old.state.turn_side = "player_side"
    pair.legacy[0].actions_used_this_round = 0
    pair.new.basic.gain_action(owner, 1, what="继续对照")
    old = pair.old.execute_action("use_daowen", {"daowen_name": "凋零", "x": 2, "target_ref": "enemy:0",
                                                "trigger_spell_choices": {}})
    new = pair.new.use_ability(owner, "凋零", 2, [protected])
    assert old["success"] and new.valid, (old.get("error"), new.forbid_reason)
    # 旧版在脱战/战终入账，新版在命零入账；两者都按同一折算量给18。
    assert (pair.old.state.attribute_points, owner.points) == (25, 43)
    assert pair.old.combat.disengage_kill_rewards()[0] == 18
    pair.assert_panels()
    assert protected.alive and protected.hp == 2 and not doomed.alive and doomed.hp == 0
    assert not any(sheet.event == "hp.loss" and sheet.subject is doomed for sheet in pair.new.sheets)
    pair.new.basic.change_hp(owner, -149, **SOURCE)
    assert owner.alive and owner.hp == 2 and not owner.statuses
    print("凋零2：被选中者2命获豁免；另一人绕过血量地板直接判死，无失血事件；后续降至2不追杀")


def test_low_hp_execution_exempts_the_sources_entire_spread_set(pair):
    pair.legacy[1].entity_type = pair.legacy[2].entity_type = "轮回者"
    pair.give("凋零")
    pair.give("波及")
    pair.cast("波及", 1, 2, legacy_params={"targets": [{"target_ref": "enemy:1"}]})
    pair.set_value(1, "hp", 2)
    pair.set_value(2, "hp", 1)
    pair.cast("凋零", 2, 1)
    assert all(char.alive for char in pair.modern)
    print("凋零2：显选2命、同源波及1命，二者同集合豁免，没有互相判死")


def test_limit_snapshot_does_not_apply_the_cap_delta_to_hp(pair):
    pair.legacy[1].entity_type = "轮回者"
    pair.give("饥饿")
    pair.set_value(1, "hp", 100)
    pair.cast("饥饿", 1, 1)
    target = pair.modern[1]
    assert (pair.legacy[1].blood_limit, target.blood_limit) == (100, 100)
    assert pair.legacy[1].hp_lost_this_round == 0 and target.hp == 100
    pair.set_value(1, "hp", 90)
    pair.old.combat.advance_target_rounds(pair.legacy[1], 1)
    pair.new.close_turn(target)
    pair.assert_panels()
    assert (pair.legacy[1].blood_limit, target.blood_limit, target.hp) == (151, 151, 90)
    print("饥饿1：100命/151血限→100/100，不失血；改到90后到期回151血限、不补生命")


def test_later_cap_rule_wins_in_both_orders(pair):
    for name in ("增殖", "饥饿", "慈悲"):
        pair.give(name)
    pair.legacy[1].entity_type = "轮回者"
    target = pair.modern[1]
    pair.set_value(1, "hp", 100)
    pair.cast("增殖", 3, 1)
    assert pair.new.basic.hp_cap_exempt(target) and pair.old.state.hp_overflow_exempt(pair.legacy[1])
    pair.cast("饥饿", 2, 1)
    assert not pair.new.basic.hp_cap_exempt(target) and not pair.old.state.hp_overflow_exempt(pair.legacy[1])
    pair.cast("慈悲", 10, 1)
    assert target.hp == 100
    # Different caster or refreshed cooldown; now the latest cap rule permits another heal to overshoot.
    pair.legacy[0].dao_wen["增殖"].cooldown_remaining = 0
    pair.new.basic.set_cell(pair.modern[0], "cooldowns", {}, **SOURCE)
    pair.cast("增殖", 1, 1)
    pair.cast("慈悲", 10, 1)
    assert target.hp == 110
    print("覆盖：先增殖后饥饿，100生命封顶；再施增殖，回复可超至110")


def test_swap_hp_uses_the_first_snapshot_and_direct_loss_then_heal(pair):
    pair.legacy[1].entity_type = "轮回者"
    pair.give("逆血")
    pair.give("铸盾")
    pair.set_value(1, "hp", 101)
    pair.cast("铸盾", 4, 1)
    cast = pair.cast("逆血", 1, 1)
    assert [(effect.kind, effect.amount) for effect in cast.effects] == [("loss", 51)]
    cast = pair.cast("逆血", 1, 1)
    assert [(effect.kind, effect.amount) for effect in cast.effects] == [("heal", 51)]
    owner, target, _ = pair.modern
    assert (owner.points, target.hp, sum(status.values.get("block", 0) for status in target.statuses)) == (23, 101, 16)
    assert target.active_statuses("逆血")[0].remains == 2
    pair.set_value(1, "hp", 110)
    pair.old.combat.advance_target_rounds(pair.legacy[1], 2)
    pair.new.close_turn(target)
    pair.new.begin_round()
    pair.new.close_turn(target)
    pair.assert_panels()
    assert not target.active_statuses("逆血") and target.hp == 101
    print("逆血1两次：101→50直接失血→101回复；持续合计2，到期110→首次快照101，格挡不变")


def test_vital_mirror_ignores_heal_block_then_uses_source_at_target_turn_end(pair):
    pair.legacy[1].entity_type = "轮回者"
    pair.give("坏死")
    pair.give("初拥")
    pair.set_value(1, "hp", 20)
    pair.cast("坏死", 2, 1)
    pair.cast("初拥", 1, 1)
    caster, target, _ = pair.modern
    assert (caster.hp, target.hp, target.blood_limit) == (146, 146, 151)
    assert pair.legacy[1].healed_this_battle == 0
    pair.set_value(0, "hp", 69)
    pair.old.combat.advance_target_rounds(pair.legacy[1], 1)
    pair.new.close_turn(target)
    pair.assert_panels()
    assert target.hp == 69 and not target.active_statuses("初拥")
    assert pair.legacy[1].hp_lost_this_round == 0
    pair.set_value(0, "hp", 100)
    pair.new.begin_round()
    pair.new.close_turn(target)
    assert target.hp == 69
    print("初拥1：付5后穿过禁疗同步20→146；目标行动完毕前取来源69、不记失血，到期保留69")


def test_cost_reduction_only_reverses_paid_layers_and_still_charges_full_x(pair):
    pair.give("净化")
    owner, target, _ = pair.modern
    pair.legacy[0].mana_limit = 90
    pair.new.basic.set_panel(owner, "mana_limit", 90, **SOURCE)
    pair.set_value(0, "mana", 90)
    pair.new.begin_round()
    for field, label, amount in (("blood_limit", "血限", 4), ("depletion", "枯竭", 2)):
        pair.old.combat.pay_numeric_cost(pair.legacy[1], label, amount)
        pair.new.basic.adjust_cost_layers(target, field, amount, restorable=False, **SOURCE)
    pairs = {"血限": "blood_limit", "枯竭": "depletion"}
    for labels, valid in (({"法限": 1}, False), ({"血限": 5}, False), ({"血限": 2, "枯竭": 1}, True)):
        reduced = {pairs.get(label, "mana_limit"): n for label, n in labels.items()}
        pair.cast("净化", 4, 1, valid=valid,
                  legacy_params={"cost_choices": [{"type": label, "layers": n} for label, n in labels.items()]},
                  params={"choices": {"cost_layers": {"reduce": reduced}}})
    assert (owner.mana, target.blood_limit, target.hp, target.depletion) == (10, 149, 149, 1)
    assert target.get("panel_cost_layers") == {"blood_limit": 2}
    assert pair.legacy[1].reversible_cost_layers == {"血限": 2, "枯竭": 1}
    pair.new.rewind_to_round_start()
    assert (target.blood_limit, target.hp, target.depletion) == (147, 147, 2)
    assert owner.mana == 10 and target.get("panel_cost_layers") == {"blood_limit": 4}
    print("净化4：仅撤已付的2血限、1待枯竭，照付80法；倒回还原代价底账、不退自身付费")


def test_cost_conversion_uses_available_layers_and_books_only_its_destination(pair):
    pair.give("病变")
    target = pair.modern[1]
    pair.old.combat.pay_resource(pair.legacy[1], "法限", 2)
    pair.new.basic.adjust_cost_layers(target, "mana_limit", 2, restorable=False, **SOURCE)
    args = {"choices": {"cost_layers": {"convert": {"from": "mana_limit", "to": "depletion"}}}}
    sheet = pair.cast("病变", 4, 1, params=args, legacy_params={"from_kind": "法限", "to_kind": "枯竭"})
    assert sheet.x == 2 and pair.modern[0].mana == 20
    assert (target.mana_limit, target.mana, target.depletion) == (30, 30, 2)
    assert target.get("panel_cost_layers") == {"mana_limit": 0}
    pair.new.start_battle()
    assert (target.mana_limit, target.mana, target.depletion) == (30, 28, 0)
    pair.new.start_battle()
    assert target.mana == 30
    print("病变申报4降至2：支付10法，法限/法力28→30，待枯竭2；只在下一战始扣一次")


def test_conversion_stops_after_sources_change_triggers_redemption(pair):
    pair.give("病变")
    target = pair.modern[1]
    pair.new.basic.set_cell(target, "race_key", pair.new.special.monster_race, **SOURCE)
    threshold = pair.new.special.mutation_threshold(target)
    pair.legacy[1].mutation_count = threshold
    pair.new.basic.change_mutation(target, threshold, **SOURCE)
    pair.set_value(1, "hp", 20)
    args = {"choices": {"cost_layers": {"convert": {"from": "mutation", "to": "blood_limit"}}}}
    pair.cast("病变", 1, 1, params=args, legacy_params={"from_kind": "异变", "to_kind": "血限"})
    assert pair.old.state.pending_redemption and pair.new.special.pending_redemption["uid"] == target.uid
    assert (target.mutation, target.blood_limit) == (threshold - 1, 151)
    assert not target.get("panel_cost_layers")
    print("病变：源异变一降即救赎；没有继续扣血限，也不登记不存在的血限代价")


def test_transfer_collects_actual_forced_payment_not_the_nominal_amount(pair):
    pair.give("索取")
    pair.set_value(1, "mana", 2)
    owner, target, _ = pair.modern
    sheet = pair.cast("索取", 3, 1, legacy_params={"resource_type": "法力"})
    assert (owner.mana, target.mana) == (17, 0)
    assert [(item.nominal, item.actual, item.echoed) for item in sheet.costs if item.clamp] == [(3, 2, True)]
    pair.set_value(1, "fake_points", 2)
    pair.set_value(0, "mana", 30)
    pair.cast("索取", 3, 1, legacy_params={"resource_type": "属性点"},
              params={"choices": {"payment": {"resource": "points"}}})
    assert (owner.points, target.fake_points, target.points) == (28, 0, 24)
    pair.new.rewind_to_round_start()
    assert owner.points == 25 and target.mana == 28 and target.points == 24
    print("索取3：目标2法实际付2，施法者30−15+2；索取真点路由先扣2假1真，获得3真点")


def test_transfer_uses_all_rounded_payment_receipts_without_a_nested_pact(pair):
    pair.give("索取")
    actor, payer, partner = pair.modern
    for name in ("共罪", "血契"):
        spec = pair.new.registry.spec_for_name(name)
        pair.new.basic.grant_ability(payer, spec.key, pair.new.ability_origin(spec), **SOURCE)
    pair.new.basic.gain_action(payer, 1, what="付费组合夹具")
    assert pair.new.use_ability(payer, "血契", 1, [actor]).valid
    assert pair.new.use_ability(payer, "共罪", 1, [partner]).valid
    pair.new.basic.set_cell(actor, "mana", 30, **SOURCE)
    sheet = pair.new.use_ability(actor, "索取", 3, [payer])
    parts = [item for item in sheet.costs if item.clamp]
    assert sheet.valid and {(item.payer, item.actual, item.echoed) for item in parts} == {
        (payer, 2, True), (partner, 2, True),
    }
    assert actor.mana == 19  # 总应付3 → 分摊各2，到账为实际合计4；血契不续付。


def test_temporary_absence_returns_same_character_at_right_boundary(pair):
    pair.give("穿梭")
    caster, target, other = pair.modern
    pair.old.state.current_round = pair.new.round_no
    target_old = pair.legacy[1]
    target_old.relics.clear()
    pair.legacy[2].relics.clear()
    pair.new.basic.set_cell(target, "race_key", pair.new.special.monster_race, **SOURCE)
    yin_yang = pair.new.registry.spec_for_name("阴阳")
    pair.new.basic.grant_ability(target, yin_yang.key, pair.new.ability_origin(yin_yang), **SOURCE)
    pair.new.basic.add_status(target, kind="暂停递减", source_key=None, remains=2, **SOURCE)
    pair.cast("穿梭", 2, 1)
    assert pair.legacy[0].mutation_count == caster.mutation == 2
    assert target.alive and not target.present and target.get("return_round") == 3
    assert target_old not in pair.old.state.enemies
    assert not any(sheet.event == "leave" and sheet.subject is target for sheet in pair.new.sheets)
    pair.new.close_turn(target)
    assert target.statuses[0].remains == 2
    pair.new.leave_battle(other)
    pair.legacy[2].depart_battle("夹具")
    assert not pair.old.state.battle_won() and not pair.new.check_battle_end()
    pair.old.combat.round_start()
    pair.new.begin_round()
    assert not target.present and pair.old.state.delayed_monster_reentries
    pair.old.combat.round_start()
    pair.new.begin_round()
    assert target.present and pair.old.state.enemies[0] is target_old and target in pair.new.order
    assert not pair.new.use_ability(target, yin_yang.key, 1, [caster]).valid
    pair.new.rewind_to_round_start()
    assert target.present and target in pair.new.order
    pair.new.begin_round()
    assert pair.new.use_ability(target, yin_yang.key, 1, [caster]).valid
    print("穿梭2：异变付2，目标暂离不判战终，第3回始原位回场；回场怪当轮拒道纹，次轮可用")


def test_temporary_absence_rewind_restores_presence_but_keeps_payment(pair):
    pair.give("穿梭")
    caster, target, _ = pair.modern
    pair.cast("穿梭", 1, 0)
    assert not caster.present and caster.get("return_round") == pair.new.round_no + 1
    pair.new.rewind_to_round_start()
    assert caster.present and caster in pair.new.order and caster.get("return_round") == 0
    assert caster.mutation == 1 and target in pair.new.order


def test_withdrawal_uses_max_hostile_limit_and_skips_completed_battle_cleanup(pair):
    pair.give("传送")
    caster, _, fast = pair.modern
    pair.legacy[2].mana_limit = 35
    pair.new.basic.set_panel(fast, "mana_limit", 35, **SOURCE)
    pair.cast("传送", 2, 0)
    assert caster.get("withdrawal_layers") == pair.legacy[0].escape_layers == 2
    assert not pair.new.battle_over
    pair.new.basic.set_cell(caster, "cooldowns", {"unrelated": 3}, **SOURCE)
    pair.cast("传送", 3, 0)
    assert pair.old.state.phase == "pre_battle" and pair.new.battle_result == "脱战"
    assert pair.new.battle_over and not pair.new.order and caster.get("withdrawal_layers") == 0
    assert caster.mana == 25 and caster.cooldowns == {"unrelated": 3}
    print("传送：取对侧最高35减自身30，2不足，接3达5结束本场；不补已付5法、不减冷却")


def test_withdrawal_on_enemy_is_not_a_kill_and_only_moves_that_enemy(pair):
    pair.give("传送")
    owner, target, other = pair.modern
    pair.cast("传送", 1, 1)
    assert pair.legacy[1].is_departed and target.alive and not target.present and other.present
    assert not pair.new.battle_over and not pair.new.corpses.records and owner.points == 25


def test_blocked_withdrawal_rejects_before_either_cost(pair):
    pair.give("传送")
    caster = pair.modern[0]
    pair.old.state.relics.append(Relic("不离", ""))
    pair.new.basic.grant_relic(caster, "anchor_field", **SOURCE)
    pair.cast("传送", 1, 0, valid=False)
    assert (caster.mana, caster.actions, caster.get("withdrawal_layers")) == (30, 1, 0)


def grant_target_card(pair, index, name):
    spec = pair.new.registry.spec_for_name(name)
    pair.legacy[index].dao_wen[name] = DaoWenInstance(DaoWen(name, "", "", "", ""))
    return pair.new.basic.grant_ability(pair.modern[index], spec.key, pair.new.ability_origin(spec), **SOURCE)


def test_replacement_lowers_cost_archives_original_instances_and_rewinds(pair):
    infection = pair.give("感染")
    target = pair.modern[1]
    target_old = pair.legacy[1]
    target_old.dao_wen.clear()
    originals = {name: grant_target_card(pair, 1, name) for name in ("杀伐", "不死")}
    pair.new.begin_round()
    pair.cast("感染", 1, 1, valid=False)  # 2选1须明确提交，失败不先扣。
    assert pair.modern[0].mutation == 0 and pair.modern[0].actions == 1
    sheet = pair.cast("感染", 5, 1)
    assert sheet.x == 2 and pair.modern[0].mutation == pair.legacy[0].mutation_count == 4
    assert target.ability_keys() == [infection.key] and list(target_old.dao_wen) == ["感染"]
    assert set(target_old.infected_daowen_originals) == set(originals)
    assert all(target.get("ability_archive")[card.key] is card for card in originals.values())
    restored = originals["杀伐"]
    assert pair.new.transfers.restore_archived(target, restored.key, **SOURCE)
    assert target.ability(restored.key) is restored
    pair.new.rewind_to_round_start()
    assert pair.modern[0].mutation == 4 and not target.get("ability_archive")
    assert all(target.ability(card.key) is card for card in originals.values())


def test_retention_counts_real_replacements_and_keeps_old_ability(pair):
    retain = pair.give("出土")
    victim, attacker, _ = pair.modern
    main_old = pair.legacy[0]
    grant_target_card(pair, 0, "杀伐")
    grant_target_card(pair, 0, "全力")
    infect = grant_target_card(pair, 1, "感染")
    pair.cast("出土", 1)
    assert victim.hp == 141 and victim.statuses[0].values["layers"] == 1
    assert main_old.get_status_value("出土") == 1
    for name, kept in (("杀伐", True), ("全力", False)):
        pair.old.state.turn_side = "opponent_side"
        pair.legacy[1].actions_used_this_round = 0
        pair.new.basic.set_cell(attacker, "actions", 1, **SOURCE)
        key = pair.new.registry.spec_for_name(name).key
        old = pair.old.execute_action("use_daowen", {"daowen_name": "感染", "x": 1, "actor_ref": "enemy:0",
            "target_ref": "player:0", "daowen_names": [name], "trigger_spell_choices": {}})
        result = pair.new.use_ability(attacker, infect.key, 1, [victim],
                                      params={"choices": {"abilities": {victim.uid: [key]}}})
        assert old["success"] and result.valid, (old.get("error"), result.forbid_reason)
        assert (name in main_old.dao_wen) == victim.has_ability(key) == kept
        assert victim.has_ability(retain.key) and victim.has_ability(infect.key)
    pair.assert_panels()
    assert main_old.get_status_value("出土") == 0 and pair.new.transfers.retention(victim) is None
    print("出土1：实付10命换1次；首次感染保留杀伐，次次替掉全力，新道纹只追加一个实例")


def test_borrow_lowers_to_unowned_count_and_does_not_take_source_or_page(pair):
    pair.give("原初")
    caster, target, _ = pair.modern
    pair.legacy[1].dao_wen.clear()
    copies = [grant_target_card(pair, 1, name) for name in ("迟滞", "不死")]
    before = pair.new.acquired_count(caster)
    sheet = pair.cast("原初", 5, 1)
    assert sheet.x == 2 and caster.mutation == pair.legacy[0].mutation_count == 10
    assert {draw.value for draw in pair.new.ledger.draws if draw.what == "原初"} == {card.key for card in copies}
    assert all(caster.ability(card.key) is not card and target.ability(card.key) is card for card in copies)
    assert pair.new.acquired_count(caster) == before
    pair.cast("原初", 2, 1, valid=False)
    assert caster.mutation == 10
    pair.new.cleanup_battle_end()
    assert all(caster.has_ability(card.key) for card in copies)


def test_purification_clamps_to_all_live_layers_not_the_chosen_total(pair):
    pair.give("净化")
    caster, target, _ = pair.modern
    pair.legacy[0].mana_limit = 80
    pair.new.basic.set_panel(caster, "mana_limit", 80, **SOURCE)
    pair.set_value(0, "mana", 80)
    args = {"choices": {"cost_layers": {"reduce": {"mana_limit": None}}}}
    pair.cast("净化", 3, 1, valid=False, params=args, legacy_params={"cost_choices": [{"type": "法限"}]})
    assert caster.mana == 80 and caster.actions == 1
    pair.old.combat.pay_numeric_cost(pair.legacy[1], "法限", 2)
    pair.new.basic.adjust_cost_layers(target, "mana_limit", 2, restorable=False, **SOURCE)
    sheet = pair.cast("净化", 3, 1, params=args, legacy_params={"cost_choices": [{"type": "法限"}]})
    assert sheet.x == 2 and (caster.mana, target.mana_limit) == (40, 30)


def test_extra_cycles_consume_blocks_before_listeners_and_only_tick_target(pair):
    pair.give("大梦")
    pair.give("沉溺")
    caster, target, other = pair.modern
    pair.old.state.current_round = pair.new.round_no
    pair.old.state.opponent_relics[:] = [Relic("守夜灯", "")]
    for i, char in ((1, target), (2, other)):
        pair.legacy[i].entity_type = "轮回者"
        pair.new.basic.set_cell(char, "reincarnator", True, **SOURCE)
        pair.new.basic.grant_relic(char, "world_round_lamp", **SOURCE)
        pair.set_value(i, "mana", 0)
        pair.legacy[i].add_status(StatusEffect(name="受测状态", value=1, remaining_rounds=3))
        pair.new.basic.add_status(char, kind="受测状态", source_key=None, remains=3, **SOURCE)
    pair.cast("沉溺", 2, 1)
    pair.set_value(0, "mana", 30)
    pair.cast("大梦", 3, 1)
    assert pair.old.state.current_round == pair.new.round_no == 1
    assert (target.mana, other.mana, target.actions, other.actions) == (1, 0, 1, 1)
    assert [s.remains for s in target.statuses] == [2] and other.statuses[0].remains == 3
    assert target.get("no_net_change_rounds") == pair.legacy[1].no_net_change_rounds == 1
    assert pair.legacy[1].get_status_effects("受测状态")[0].remaining_rounds == 2
    pair.new.close_turn(target)
    assert target.statuses[0].remains == 1  # 额外回合未用掉普通行动完毕的那一次。
    assert caster.mana == 15


def test_blocked_world_cycle_does_not_block_independent_extra_cycle(pair):
    pair.give("沉溺")
    pair.give("大梦")
    caster, target, other = pair.modern
    pair.old.state.current_round = 1
    for char in pair.legacy[1:]:
        char.relics.clear()
    pair.legacy[1].entity_type = "轮回者"
    pair.old.state.opponent_relics[:] = [Relic("守夜灯", "")]
    pair.new.basic.set_cell(target, "reincarnator", True, **SOURCE)
    pair.new.basic.grant_relic(target, "world_round_lamp", **SOURCE)
    pair.set_value(1, "mana", 0)
    pair.cast("沉溺", 1, 1)
    pair.old.combat.round_start()
    pair.new.begin_round()
    assert target not in pair.new.order and other in pair.new.order
    assert pair.old.combat.chenni_round_blocked(pair.legacy[1]) and pair.new.cycles.blocked(target)
    assert target.mana == 0 and not pair.new.has_valid_action(target)
    pair.cast("大梦", 1, 1)
    assert caster.mana == 15 and target.mana == pair.new.round_no == 2
    assert target.actions == 1 and pair.new.cycles.blocked(target)
    pair.old.combat.round_end()
    pair.new.end_round()
    assert target.get("no_net_change_rounds") == pair.legacy[1].no_net_change_rounds == 1
    pair.new.rewind_to_round_start()
    assert pair.new.cycles.blocked(target) and target not in pair.new.order
    print("沉溺：普通回合跳过后，大梦仍可让目标经历独立回合，此时只该目标获得守夜灯2法")


def test_extra_cycles_can_trigger_real_mediocrity_without_hp_loss(pair):
    pair.give("大梦")
    target = pair.modern[1]
    pair.new.basic.set_cell(target, "race_key", pair.new.special.monster_race, **SOURCE)
    pair.new.basic.set_cell(target, "no_net_change_rounds", 3, **SOURCE)
    pair.legacy[1].no_net_change_rounds = 3
    pair.cast("大梦", 3, 1)
    assert target.is_dead and pair.new.round_no == 1 and not pair.new.battle_over
    assert not any(s.event == "hp.loss" and s.subject is target for s in pair.new.sheets)
    assert any(relic.key == "free_crystal" and relic.durability == 1 for relic in pair.modern[0].relics)
    assert any(item.name == "自由结晶" for item in pair.old.state.consumables)
    assert target.get("no_net_change_rounds") == 0


def test_standalone_ruling_validates_sentence_count_and_commits_only_cooldown(pair):
    from engine_v2.declarations import DeclarationPending

    truth = pair.give("真理")
    actor, target, _ = pair.modern
    pair.legacy[0].mana_limit = 1
    pair.new.basic.set_panel(actor, "mana_limit", 1, **SOURCE)
    pair.set_value(0, "mana", 0)
    pair.new.basic.set_cell(actor, "actions", 0, **SOURCE)
    args = {"daowen_name": "真理", "x": 2, "target_ref": "enemy:0"}

    def modern(texts):
        return pair.new.use_ability(actor, truth.key, 2, [target],
                                    params={"choices": {"declarations": {"statement": texts}}})

    assert not pair.old.execute_action("use_daowen", {**args, "statement": "只有一句"})["success"]
    assert not modern(["只有一句"]).valid and not actor.cooldowns
    assert pair.old.execute_action("use_daowen", {**args, "statement": "甲句。乙句！"})["success"]
    assert modern(["甲句", "乙句"]).valid
    assert pair.legacy[0].dao_wen["真理"].cooldown_remaining == actor.cooldowns[truth.key] == 2
    assert actor.actions == 0 and pair.legacy[0].actions_used_this_round == 0 and actor.mana == 0
    with pytest.raises(DeclarationPending):
        pair.new.begin_round()
    dids = [d.did for d in pair.new.declarations.pending]
    assert len(dids) == 2 and all(d.target_uids == (target.uid,) for d in pair.new.declarations.pending)
    pair.new.submit_declaration_rulings({dids[0]: True})
    assert target.alive and len(pair.new.declarations.pending) == 1
    pair.new.submit_declaration_rulings({dids[1]: False})
    ruled = pair.old.submit_ruling("自定义", "乙句由裁定者确认为说谎", {"verdict": "lie"})
    assert ruled["truth_verdict"]["died"] and target.is_dead and pair.legacy[1].current_hp == target.hp == 0
    assert not any(s.subject is target and s.event == "hp.loss" for s in pair.new.sheets)
    with pytest.raises(ValueError, match="不能编入法术"):
        pair.new.define_spell(actor, "不合法法术", [{"ability": truth.key}])
    pair.new.rewind_to_round_start()
    assert actor.cooldowns[truth.key] == 2 and target.alive
    pair.new.cleanup_battle_end()
    assert actor.cooldowns[truth.key] == 1
    pair.new.cleanup_battle_end()
    assert actor.cooldowns[truth.key] == 0
    print("真理：恰2句，无出手，无普通反应链，即时登记2场冷却；只在判为说谎后直接命零")


def test_standalone_ruling_accepts_unbound_scene_target_without_killing(pair):
    truth = pair.give("真理")
    actor, target, _ = pair.modern
    pair.old.state.phase = "pre_battle"
    new = Game(pair.modern, pair.new.registry, book_owner=actor)
    before = target.hp
    old = pair.old.execute_action("use_daowen", {"daowen_name": "真理", "x": 1,
        "target_name": "过路商人", "statement": "此前见过我"})
    sheet = new.use_ability(actor, truth.key, 1,
        params={"choices": {"declarations": {"statement": ["此前见过我"]}, "scene": {"target": "过路商人"}}})
    assert old["success"] and sheet.valid and sheet.scene_target == "过路商人"
    d, = new.declarations.pending
    assert d.scene_target == "过路商人" and not d.target_uids
    new.submit_declaration_rulings({d.did: False})
    assert target.hp == before and target.alive


def use_secondary(pair, name, x, *, index=1, target=0, old_extra=None, params=None):
    pair.old.state.turn_side = "opponent_side"
    pair.legacy[index].actions_used_this_round = 0
    actor = pair.modern[index]
    pair.new.basic.set_cell(actor, "actions", pair.legacy[index].action_count, **SOURCE)
    old_args = {"actor_ref": f"enemy:{index - 1}", "daowen_name": name, "x": x, "trigger_spell_choices": {}}
    if target is not None:
        old_args["target_ref"] = "player:0" if target == 0 else f"enemy:{target - 1}"
    old = pair.old.execute_action("use_daowen", {**old_args, **(old_extra or {})})
    new = pair.new.use_ability(actor, name, x, [] if target is None else [pair.modern[target]], params=params)
    assert (old["success"] and not old.get("skipped")) == new.valid, (old.get("error"), new.forbid_reason)
    pair.assert_panels()
    return new


def test_delegated_selections_follow_order_and_consume_zero_sheltered_hits(pair):
    actor, attacker, second = pair.modern
    pair.give("操纵")
    pair.give("庇护")
    pair.cast("庇护", 1, 0)
    pair.cast("操纵", 1, 1)
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 2, "操纵")
    assert use_secondary(pair, "操纵", 2, index=2, target=1).valid
    def counts():
        return [s.values["uses"] for s in attacker.statuses if s.payload.get("decision_scope") == "selection"]
    assert counts() == [1, 2]
    assert not use_secondary(pair, "阴阳", 2, old_extra={"hit_damages": [0, 0], "controller_ref": "player:0"},
        params={"hit_damages": [0, 0], "choices": {"target_control": {"selectors": [actor.uid]}}}).valid
    assert counts() == [1, 2] and (attacker.mana, attacker.actions) == (30, 1)
    sheet = use_secondary(pair, "阴阳", 2, old_extra={"hit_damages": [0, 0], "controller_refs": ["player:0", "enemy:1"]},
        params={"hit_damages": [0, 0], "choices": {"target_control": {"selectors": [actor.uid, second.uid]}}})
    assert sheet.valid and counts() == [1] and sheet.selection_cursor == 2
    assert sheet.effects[0].payload["selection_blocked"] and actor.hp == 151
    assert pair.old.combat.caozuo_controller_of(pair.legacy[1]) is pair.legacy[2]
    assert pair.legacy[1].get_status_value("操纵") == 1
    print("操纵：阴阳2两次选中即便均为0伤，庇护挡第一段也消耗；两控制者按1→2的顺序提交")


def test_delegated_activation_keeps_own_cost_and_only_changes_targets(pair):
    pair.give("篡改")
    actor, attacker, actual = pair.modern
    grant_target_card(pair, 1, "杀伐")
    pair.cast("篡改", 1, 1)
    assert actor.hp == 148
    wrong = {"choices": {"target_control": {"activation": {"controller": actual.uid, "targets": [actual.uid]}}}}
    assert not use_secondary(pair, "杀伐", 2, params=wrong).valid
    assert (attacker.mana, attacker.actions, actual.hp) == (30, 1, 151)
    params = {"choices": {"target_control": {"activation": {"controller": actor.uid, "targets": [actual.uid]}}}}
    result = use_secondary(pair, "杀伐", 2, params=params,
                           old_extra={"tamper": {"controller_id": pair.legacy[0].runtime_id, "target_ref": "enemy:1"}})
    assert result.valid and result.targets == [actual]
    assert (actor.hp, attacker.mana, actual.hp) == (148, 28, 147)
    assert not attacker.statuses and pair.legacy[1].get_status_value("篡改") == 0


def test_spell_selection_preflight_does_not_spend_hand_and_targetless_cast_ignores_per_hit_control(pair):
    pair.give("操纵")
    controller, caster, _ = pair.modern
    attack = grant_target_card(pair, 1, "杀伐")
    self_gain = grant_target_card(pair, 1, "假钞")
    pair.new.basic.gain_action(caster, 3, what="补法术步骤")
    assert pair.new.define_spell(caster, "受控施法", [{"ability": attack.key, "x": 1, "target": "caster_enemy"}])
    pair.cast("操纵", 1, 1)
    assert pair.new.use_ability(caster, self_gain.key, 1, []).valid
    before = (caster.actions, caster.mana, controller.hp)
    pair.new.cast_spell(caster, "受控施法")
    assert (caster.actions, caster.mana, controller.hp) == before
    pair.new.cast_spell(caster, "受控施法", step_choices=[
        {"choices": {"target_control": {"selectors": [controller.uid]}}}])
    assert (caster.actions, caster.mana, controller.hp) == tuple(n - 1 for n in before)
    assert not caster.statuses


def test_selection_control_checks_relic_before_hand_or_durability(pair):
    pair.give("操纵")
    controller, actor, _ = pair.modern
    pair.cast("操纵", 1, 1)
    crystal = pair.new.basic.grant_relic(actor, "free_crystal", **SOURCE)
    sheet = pair.new.use_relic(actor, crystal, target=controller)
    assert not sheet.valid and (actor.actions, crystal.durability) == (1, 1)
    assert pair.new.use_relic(actor, crystal, target=controller,
        params={"choices": {"target_control": {"selectors": [controller.uid]}}}).valid
    assert (actor.actions, crystal.durability) == (0, 0) and not actor.statuses


def test_standalone_declaration_can_use_delegated_target_once(pair):
    truth = pair.give("真理")
    caster, chooser, selected = pair.modern
    grant_target_card(pair, 1, "篡改")
    assert use_secondary(pair, "篡改", 1).valid
    args = {"daowen_name": "真理", "x": 1, "target_ref": "enemy:0", "statement": "一句陈述。"}
    params = {"choices": {"declarations": {"statement": ["一句陈述"]}}}
    assert not pair.old.execute_action("use_daowen", args)["success"]
    assert not pair.new.use_ability(caster, truth.key, 1, [chooser], params=params).valid
    assert not caster.cooldowns
    old = pair.old.execute_action("use_daowen", {**args, "tamper": {
        "controller_id": pair.legacy[1].runtime_id, "target_ref": "enemy:1"}})
    params["choices"]["target_control"] = {"activation": {"controller": chooser.uid, "targets": [selected.uid]}}
    assert old["success"] and pair.new.use_ability(caster, truth.key, 1, [chooser], params=params).valid
    assert pair.new.declarations.pending[0].target_uids == (selected.uid,)
    assert not caster.statuses and pair.legacy[0].get_status_value("篡改") == 0


def set_cooling(pair, index, card, turns):
    name = pair.new.registry.abilities[card.key].name
    pair.legacy[index].dao_wen[name].cooldown_remaining = turns
    holder = pair.modern[index]
    pair.new.basic.set_cell(holder, "cooldowns", {**holder.cooldowns, card.key: turns}, **SOURCE)


def call_params(holder, *entries):
    return {"choices": {"invocations": {"cooling": {holder.uid: list(entries)}}}}


def test_invoking_cooling_instances_checks_all_choices_and_preserves_old_cooldown(pair):
    catalyst, immortal, slow, cost = (pair.give(n) for n in ("催化", "不死", "迟滞", "燃命"))
    actor, target, _ = pair.modern
    for card, cooldown in ((immortal, 5), (slow, 7), (cost, 3)):
        set_cooling(pair, 0, card, cooldown)
    old_choices = [{"name": "不死", "x": 2, "target_ref": "player:0"},
                   {"name": "迟滞", "x": 1, "target_ref": "enemy:0"},
                   {"name": "燃命", "x": 1, "target_ref": "player:0"}]
    steps = [{"ability": immortal.key, "x": 2, "targets": [actor.uid]},
             {"ability": slow.key, "x": 1, "targets": [target.uid]},
             {"ability": cost.key, "x": 1, "targets": []}]
    pair.cast("催化", 3, 0, legacy_params={"catalysis_steps": [old_choices[0]] * 3},
              params=call_params(actor, *([steps[0]] * 3)), valid=False)
    assert not actor.statuses and catalyst.key not in actor.cooldowns and actor.actions == 1
    pair.set_value(0, "mana", 16)
    pair.cast("催化", 3, 0, legacy_params={"catalysis_steps": old_choices}, params=call_params(actor, *steps))
    assert actor.cooldowns == {immortal.key: 5, slow.key: 7, cost.key: 3, catalyst.key: 6}
    assert actor.hp == 147 and actor.mana == 17 and actor.actions == 0
    assert actor.statuses[0].remains == pair.legacy[0].get_status_effects("不死")[0].remaining_rounds == 2
    assert target.statuses[0].kind == "迟滞" and pair.legacy[1].has_status("迟滞")
    assert set(actor.get("used_abilities")) == {catalyst.key, immortal.key, slow.key, cost.key}
    pair.cast("不死", 2, 0, valid=False)


def test_cooling_instances_protected_by_identity_and_called_on_holder(pair):
    catalyst = pair.give("催化")
    actor, holder, _ = pair.modern
    card = grant_target_card(pair, 1, "不死")
    set_cooling(pair, 1, card, 4)
    params = call_params(holder, {"ability": card.key, "x": 1, "targets": [holder.uid]})
    # Replacing with an equal-looking card after preflight must not inherit the permission.
    spec = pair.new.registry.abilities[catalyst.key]
    from engine_v2.sheet import Sheet
    parent = Sheet(pair.new.next_sheet_id(), actor, spec, 1, [holder], params=params)
    assert pair.new._preflight_ability(parent)
    pair.new.basic.remove_ability(holder, card.key, **SOURCE)
    fresh = pair.new.basic.grant_ability(holder, card.key, card.origin, **SOURCE)
    pair.new.calls.execute(parent, spec.ops[0], [holder])
    assert fresh is not card and not holder.statuses and holder.cooldowns[card.key] == 4
    pair.cast("催化", 1, 1, legacy_params={"catalysis_steps": [{"name": "不死", "x": 1, "target_ref": "enemy:0"}]},
              params=params)
    assert holder.statuses[0].remains == 1 and holder.cooldowns[card.key] == 4
    assert not actor.statuses and holder.actions == 1


def test_catalysis_shares_total_calls_without_duplicating_quota(pair):
    pair.give("催化")
    pair.give("波及")
    actor, first, second = pair.modern
    cards = [grant_target_card(pair, i, "不死") for i in (1, 2)]
    for i, card in enumerate(cards, 1):
        set_cooling(pair, i, card, 3)
    pair.cast("波及", 1, 2, legacy_params={"targets": [{"target_ref": "enemy:1"}]})
    raw = {char.uid: [{"ability": card.key, "x": 1, "targets": [char.uid]}]
           for char, card in zip((first, second), cards)}
    pair.cast("催化", 1, 1, params={"choices": {"invocations": {"cooling": raw}}}, legacy_params={
        "catalysis_steps": {f"enemy:{i}": [{"name": "不死", "x": 1, "target_ref": f"enemy:{i}"}] for i in range(2)}})
    assert sum(any(s.values.get("hp_floor") for s in c.statuses) for c in (first, second)) == 1
    assert sum(c.has_status("不死") for c in pair.legacy[1:]) == 1


def test_calling_standalone_declarations_preserves_cooldown_and_has_no_ordinary_chain(pair):
    pair.give("催化")
    called = pair.give("真理")
    actor, target, _ = pair.modern
    set_cooling(pair, 0, called, 6)
    steps = [{"name": "真理", "x": 2, "target_ref": "enemy:0", "statement": "甲句。"}]
    choices = {"declarations": {"statement": ["甲句"]}}
    entry = {"ability": called.key, "x": 2, "targets": [target.uid], "params": {"choices": choices}}
    pair.cast("催化", 1, 0, legacy_params={"catalysis_steps": steps}, params=call_params(actor, entry), valid=False)
    assert actor.cooldowns == {called.key: 6} and not pair.new.declarations.records
    steps[0]["statement"] = "甲句。乙句。"
    choices["declarations"]["statement"].append("乙句")
    pair.cast("催化", 1, 0, legacy_params={"catalysis_steps": steps}, params=call_params(actor, entry))
    assert actor.cooldowns[called.key] == pair.legacy[0].dao_wen["真理"].cooldown_remaining == 6
    assert all(d.target_uids == (target.uid,) for d in pair.new.declarations.pending)
    assert [d.text for d in pair.new.declarations.pending] == pair.old._pending_interrupts[0].context["sentences"]
    assert not pair.new.sheets[-1].costs


def test_replaying_history_has_one_cost_and_keeps_effect_category(pair):
    pair.give("重演")
    actor, target, _ = pair.modern
    source_card = grant_target_card(pair, 1, "杀伐")
    params = {"choices": {"invocations": {"history": source_card.key}}}
    old_choices = {"replay_daowen": "杀伐"}
    pair.cast("重演", 2, 1, params=params, legacy_params=old_choices, valid=False)
    assert actor.mana == 30 and actor.actions == 1
    assert use_secondary(pair, "杀伐", 1).valid
    assert not actor.has_ability(source_card.key)
    pair.cast("重演", 2, 1, params=params, legacy_params=old_choices)
    child = pair.new.sheets[-1]
    assert child.kind == "replay" and child.ability.key == source_card.key and not child.costs
    assert actor.get("used_abilities")[source_card.key] == 2
    assert (actor.hp, actor.mana, target.hp) == (150, 10, 147)
    assert [(e.kind, e.source_uid, e.amount) for e in child.effects] == [("loss", actor.uid, 4)]


def test_freeze_lowers_x_before_charging_cooldown_and_holds_original_instance(pair):
    freeze = pair.give("冰冻")
    actor, target, _ = pair.modern
    pair.legacy[1].dao_wen.clear()
    flight = grant_target_card(pair, 1, "飞行")
    pair.legacy[0].mana_limit = 1
    pair.new.basic.set_panel(actor, "mana_limit", 1, **SOURCE)
    pair.set_value(0, "mana", 1)
    pair.cast("冰冻", 1, 1, valid=False)
    assert not actor.cooldowns and not flight.disabled and actor.actions == 1
    sheet = pair.cast("冰冻", 3, 1, legacy_params={"freeze_daowen": ["飞行"]},
                      params={"choices": {"abilities": {target.uid: [flight.key]}}})
    assert sheet.x == 1 and flight.disabled and pair.legacy[1].dao_wen["飞行"].ice_frozen
    assert pair.legacy[0].dao_wen["冰冻"].cooldown_remaining == actor.cooldowns[freeze.key] == 1
    pair.new.rewind_to_round_start()
    assert not flight.disabled and actor.cooldowns[freeze.key] == 1


def test_discovery_after_amnesia_pins_candidates_checks_pages_and_rewinds(pair):
    pair.give("典当")
    pawned = ("杀伐", "迟滞", "操纵", "假钞")
    cards = [pair.give(name) for name in pawned]
    actor = pair.modern[0]
    pair.new.begin_round()
    invalid = {"forget": [cards[0].key] * len(cards)}
    pair.cast("典当", 2, params=invalid, legacy_params={"forget_daowen": [pawned[0]] * len(pawned)}, valid=False)
    assert not actor.forgotten and not pair.new.discoveries.pending(actor)
    pair.new.rng.seed(17)
    pair.old.dice._rng.seed(17)
    pair.cast("典当", 2, params={"forget": [spec.key for spec in cards]}, legacy_params={"forget_daowen": list(pawned)})
    assert set(actor.forgotten) == {spec.key for spec in cards}
    assert pair.legacy[0].forgotten_daowen_names() == set(pawned)
    first, second = pair.new.discoveries.pending(actor)
    old_queue = pair.old.state.pending_diandang_discoveries
    registry = pair.new.registry
    assert [[registry.abilities[key].name for key in offer.options] for offer in (first, second)] == old_queue
    assert all(len(set(options)) == 3 and not set(options).intersection(pawned) for options in old_queue)
    with pytest.raises(ValueError, match="揭示顺序"):
        pair.new.claim_discovery(actor, second.key, second.options[0])
    pair.new.page_limit = pair.legacy[0].death_page_count = 1
    chosen = first.options[0]
    request = {"daowen_name": registry.abilities[chosen].name}
    assert not pair.old.execute_action("choose_diandang_daowen", request)["success"]
    with pytest.raises(ValueError, match="死者之页不足"):
        pair.new.claim_discovery(actor, first.key, chosen)
    assert pair.new.discoveries.pending(actor) == (first, second)
    pair.new.page_limit = pair.legacy[0].death_page_count = 2
    assert pair.old.execute_action("choose_diandang_daowen", request)["success"]
    assert pair.new.claim_discovery(actor, first.key, chosen) == chosen
    assert actor.has_ability(chosen) and pair.new.discoveries.pending(actor) == (second,)
    pair.new.rewind_to_round_start()
    assert not actor.has_ability(chosen) and not pair.new.discoveries.pending(actor)
    assert all(not actor.has_ability(spec.key) for spec in cards)
    assert set(actor.forgotten) == {spec.key for spec in cards}


def test_ability_discovery_rechecks_region_and_only_discards_stale_groups(pair):
    from engine.gamedata import learnable_daowen_pool

    pair.give("典当")
    first, second = pair.give("假钞"), pair.give("点金")
    actor = pair.modern[0]
    pair.new.region = pair.old.state.current_region = "罪孽都市"
    old_legal = set(learnable_daowen_pool(owned=set(pair.legacy[0].dao_wen), region=pair.new.region,
                                        known=DaoWenEngine.list_all()))
    actual = {pair.new.registry.abilities[key].name for key in pair.new.discoveries.candidates(actor)}
    assert actual == old_legal & pair.new.registry.abilities_by_name.keys()
    pair.cast("典当", 1, params={"forget": [first.key, second.key]}, legacy_params={"forget_daowen": ["假钞", "点金"]})
    offer, = pair.new.discoveries.pending(actor)
    with pytest.raises(ValueError, match="合法候选"):
        pair.new.claim_discovery(actor, offer.key, first.key)
    for key in offer.options:
        pair.new.basic.grant_ability(actor, key, "acquired", **SOURCE)
    assert pair.new.claim_discovery(actor, offer.key, "") is None and not pair.new.discoveries.pending(actor)


def test_active_relic_amplification_doubles_heal_and_damage_without_extra_segments_or_wear(pair):
    from engine.models import Consumable

    pair.give("百炼")
    pair.give("慈悲")
    actor, target, _ = pair.modern
    legacy_meat = Consumable("无限肉块", "", 2, 2, kind="infinite_meat")
    legacy_stone = Consumable("测试雕塑", "", 1, 1, kind="sculpture")
    pair.old.state.consumables[:] = [legacy_meat, legacy_stone]
    meat = pair.new.basic.grant_relic(actor, "reusable_heal_reward", 2, **SOURCE)
    stone = pair.new.basic.grant_relic(actor, "formed_sculpture", 1, label=legacy_stone.name, **SOURCE)
    pair.set_value(0, "hp", 95)
    pair.cast("百炼", 1, 0)

    def use(old_item, item, *, legacy=None, **kwargs):
        pair.old.state.turn_side = "player_side"
        pair.legacy[0].actions_used_this_round = 0
        pair.new.basic.set_cell(actor, "actions", 1, **SOURCE)
        old = pair.old.execute_action("use_relic", {"name": old_item.name, **(legacy or {})})
        new = pair.new.use_relic(actor, item, **kwargs)
        assert old["success"] and new.valid, (old.get("error"), new.forbid_reason)
        assert old_item.current_uses == item.durability
        pair.assert_panels()
        return new

    use(legacy_meat, meat)
    assert (actor.hp, meat.durability) == (115, 1)
    hits = [1, 2, 3, 4]
    shot = use(legacy_stone, stone, mode="damage", target=target, hit_damages=hits,
               legacy={"mode": "damage", "target_ref": "enemy:0", "hit_damages": hits})
    assert [effect.amount for effect in shot.effects] == [2, 4, 6, 8]
    assert (stone.durability, target.hp, shot.selection_cursor) == (0, 131, 1)
    pair.cast("慈悲", 1, 0)
    assert actor.hp == 116
    pair.legacy[0].tick_status_effects()
    pair.new.close_turn(actor)
    use(legacy_meat, meat)
    assert actor.hp == 126 and meat.durability == 0


def test_round_lamp_pays_each_actual_cycle_even_at_mana_cap(pair):
    pair.give("大梦")
    actor = pair.modern[0]
    legacy_lamp = Relic("守夜灯", "")
    pair.old.state.relics[:] = [legacy_lamp]
    lamp = pair.new.basic.grant_relic(actor, "world_round_lamp", **SOURCE)
    assert legacy_lamp.current_uses == lamp.durability == 3
    pair.old.state.current_round = pair.new.round_no
    # Even while mana is capped the lamp spends one tick. Set no low panel to avoid a side event.
    pair.old.combat.advance_target_rounds(pair.legacy[0], 1)
    pair.new.cycles.advance(actor, 1)
    assert legacy_lamp.current_uses == lamp.durability == 2
    pair.set_value(0, "mana", 0)
    pair.old.combat.advance_target_rounds(pair.legacy[0], 3)
    pair.new.cycles.advance(actor, 3)
    pair.assert_panels()
    assert legacy_lamp.current_uses == lamp.durability == 0 and actor.mana == 2
    assert lamp in actor.relics


def test_discovery_claim_survives_battle_reconstruction_and_rewinds_only_claim(pair):
    pair.give("典当")
    lost = [pair.give(name) for name in ("杀伐", "迟滞")]
    owner, other, _ = pair.modern
    pair.old.dice._rng.seed(41)
    pair.new.rng.seed(41)
    pair.cast("典当", 1, params={"forget": [spec.key for spec in lost]},
              legacy_params={"forget_daowen": [spec.name for spec in lost]})
    pair.new.cleanup_battle_end()
    pair.old.state.phase = "pre_battle"
    offer, = pair.new.discoveries.pending(owner)
    following = Game([owner, other], pair.new.registry, seed=21, book_owner=owner)
    following.begin_round()
    assert following.discoveries.pending(owner) == (offer,)
    with pytest.raises(ValueError, match="原接收者"):
        following.claim_discovery(other, offer.key, offer.options[0])
    pick = offer.options[0]
    response = pair.old.execute_action("choose_diandang_daowen", {"daowen_name": following.registry.abilities[pick].name})
    assert response["success"], response
    assert following.claim_discovery(owner, offer.key, pick) == pick
    following.rewind_to_round_start()
    assert not owner.has_ability(pick) and following.discoveries.pending(owner) == (offer,)
    assert all(spec.key in owner.forgotten for spec in lost)


def test_non_player_discovery_immediately_grants_the_same_draw_without_a_queue(pair):
    holder = pair.modern[1]
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 1, "典当")
    lost = [grant_target_card(pair, 1, name) for name in ("杀伐", "迟滞")]
    pair.old.dice._rng.seed(52)
    pair.new.rng.seed(52)
    use_secondary(pair, "典当", 1, target=None, params={"forget": [inst.key for inst in lost]},
                  old_extra={"forget_daowen": ["杀伐", "迟滞"]})
    actual = {pair.new.registry.abilities[k].name for k in holder.ability_keys()}
    assert actual == set(pair.legacy[1].dao_wen) and len(actual - {"典当", "阴阳"}) == 1
    assert not pair.new.discoveries.pending(holder) and not pair.old.state.pending_diandang_discoveries


def test_discovery_pool_taxonomy_keeps_unopened_regions_out(pair):
    from engine.gamedata import REGION_EXCLUSIVE_DAOWEN, learnable_daowen_pool

    owner = pair.modern[0]
    registry = pair.new.registry
    for region in ("", "永夜庭", *REGION_EXCLUSIVE_DAOWEN):
        pair.new.region = region
        owned = set()
        if region in REGION_EXCLUSIVE_DAOWEN:
            name = sorted(REGION_EXCLUSIVE_DAOWEN[region] & registry.abilities_by_name.keys())[0]
            pair.give(name)
            owned.add(name)
        allowed = set(learnable_daowen_pool(owned=owned, region=region, known=DaoWenEngine.list_all()))
        candidates = {registry.abilities[k].name for k in pair.new.discoveries.candidates(owner)}
        assert candidates == allowed & registry.abilities_by_name.keys()
        for name in owned:
            pair.new.basic.remove_ability(owner, registry.spec_for_name(name).key, **SOURCE)


def use_held_pair(pair, old_item, item, *, old_extra=None, valid=True, **kwargs):
    owner = pair.modern[0]
    pair.old.state.turn_side = "player_side"
    pair.legacy[0].actions_used_this_round = 0
    pair.new.basic.set_cell(owner, "actions", 1, **SOURCE)
    old = pair.old.execute_action("use_relic", {"name": old_item.name, **(old_extra or {})})
    new = pair.new.use_relic(owner, item, **kwargs)
    assert old["success"] == new.valid == valid, (old.get("error"), new.forbid_reason)
    assert old_item.current_uses == item.durability
    pair.assert_panels()
    return new


def test_piercing_crystal_bypasses_shield_but_not_reduction_and_armor_wears_on_commit(pair):
    from engine.models import Consumable

    for name in ("铸盾", "连击", "阴阳", "杀伐"):
        pair.give(name)
    owner, target, _ = pair.modern
    old_armor = Relic("叠鳞甲", "")
    pair.legacy[1].relics[:] = [old_armor]
    armor = pair.new.basic.grant_relic(target, "incoming_damage_armor", **SOURCE)
    old_crystal = Consumable("破障晶", "", 2, 2)
    pair.old.state.consumables[:] = [old_crystal]
    crystal = pair.new.basic.grant_relic(owner, "shield_pierce_crystal", **SOURCE)
    pair.cast("铸盾", 2, 1)
    shield = target.statuses[0]
    pair.cast("连击", 1, 1)  # 完全抵消，未触发减伤或耐久
    assert target.hp == 151 and shield.values["block"] == pair.legacy[1].shield == 3
    assert armor.durability == old_armor.current_uses == 5
    use_held_pair(pair, old_crystal, crystal, old_extra={"target_ref": "enemy:0"}, target=target, valid=False)
    assert crystal.durability == 2 and owner.actions == 1
    for _ in range(2):
        use_held_pair(pair, old_crystal, crystal)
    assert len(owner.active_statuses("贯穿")) == 1 and owner.active_statuses("贯穿")[0].remains == 1
    hits = {"hit_damages": [3, 1]}
    pair.cast("阴阳", 2, 1, params=hits, legacy_params=hits)
    assert target.hp == 149 and shield.values["block"] == pair.legacy[1].shield == 3
    assert armor.durability == old_armor.current_uses == 3  # 3→2, 1→0；真实减伤各扣一次
    pair.cast("杀伐", 2, 1)
    assert target.hp == 145 and armor.durability == old_armor.current_uses == 3  # 直接失血不走减伤
    pair.legacy[0].tick_status_effects()
    pair.new.close_turn(owner)
    pair.cast("连击", 1, 1)
    assert target.hp == 145 and shield.values["block"] == pair.legacy[1].shield == 2
    assert crystal.durability == 0 and crystal in owner.relics


def test_life_loss_cap_is_after_multipliers_and_does_not_mask_limit_sync(pair):
    from engine.models import Consumable

    owner, target, _ = pair.modern
    old_pill = Consumable("定命丸", "", 2, 2)
    pair.old.state.consumables[:] = [old_pill]
    pill = pair.new.basic.grant_relic(owner, "life_loss_cap_pill", **SOURCE)
    use_held_pair(pair, old_pill, pill, old_extra={"target_ref": "enemy:0"}, target=target, valid=False)
    use_held_pair(pair, old_pill, pill)
    use_held_pair(pair, old_pill, pill)
    assert len(owner.active_statuses("固执")) == 1 and pill.durability == 0
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 1, "杀伐")
    hits = {"hit_damages": [3, 1]}
    use_secondary(pair, "阴阳", 2, old_extra=hits, params=hits)
    assert owner.hp == 149  # 每段减至最多 1，非全单只扣 1
    pair.give("燃命")
    paid = pair.cast("燃命", 3)
    assert [item.actual for item in paid.costs if item.resource == "hp"] == [1]
    assert owner.hp == 148
    pair.old.state.relics[:] = [Relic("第一杯", "")]
    pair.new.basic.add_status(owner, kind="一次失血倍率", source_key=None, remains=1,
                             values={"loss_repeat_once": 1}, **SOURCE)
    use_secondary(pair, "杀伐", 3)
    assert owner.hp == 147 and not owner.active_statuses("一次失血倍率")
    pair.old.combat._apply_blood_limit_change(pair.legacy[0], -6, "试验同步", "down")
    pair.new.basic.set_panel(owner, "blood_limit", 145, **SOURCE)
    pair.assert_panels()
    assert owner.hp == 141  # 同步降面板不是可封顶的明确数值失血
    pair.old.state.relics.clear()
    pair.legacy[0].tick_status_effects()
    pair.new.close_turn(owner)
    use_secondary(pair, "杀伐", 3)
    assert owner.hp == 132 and pill in owner.relics
