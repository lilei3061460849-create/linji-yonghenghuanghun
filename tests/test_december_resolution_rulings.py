# 层级：规则层
"""Regression probes for the seven confirmed settlement rulings."""
import pytest

from engine.ai_preview import ActionPreview
from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.events import EVENT_CONSUMABLES, TWISTED_TOOL_LIBRARY
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity, Relic, Spell, StatusEffect
from tests.attack_support import deal_damage

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def duel(tmp_path):
    engine = GameEngine(autosave=False, rng_seed=2, db_path=str(tmp_path / "rulings.db"),
                        save_dir=str(tmp_path / "saves"), death_book_path=str(tmp_path / "death.md"),
                        sealed_candidate_path=str(tmp_path / "archive.json"))
    player = Entity("测试玩家", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=30, current_mana=30)
    npc = Entity("测试对手", "怪物", blood_limit=100, current_hp=100,
                 mana_limit=30, current_mana=30, attribute_points=45)
    engine.state.player = player
    engine.state.enemies = [npc]
    # 单测直接搭已开战的现场，不依赖开局投点和发牌。
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.current_round = 2
    engine.state.turn_side = "player_side"
    engine.combat.reset_monster_activation()
    return engine, player, npc


def give_daowen(actor, name, x=1):
    actor.dao_wen[name] = DaoWenInstance(DaoWen(name, "", "", "", ""), x_value=x)


def give_item(engine, holder, name):
    durability, effect = (TWISTED_TOOL_LIBRARY | EVENT_CONSUMABLES)[name]
    item = Consumable(name, effect, current_uses=durability, max_uses=durability)
    (engine.state.consumables if holder is engine.state.player else holder.consumables).append(item)
    return item


def use_daowen(engine, name, *, npc=False, x=1, **kw):
    return engine.execute_action("use_daowen", {"daowen_name": name, "x": x,
                                                 "actor_ref": "enemy:0" if npc else "player:0", **kw})


def test_jammer_rejects_direct_submission_in_addition_to_hiding_candidates(tmp_path):
    engine, player, npc = duel(tmp_path)
    give_daowen(npc, "杀伐")
    prepared = engine.combat.prepare_monster_phase()
    assert prepared["actors"] and prepared["actors"][0]["daowen_options"]
    give_item(engine, player, "干扰仪")
    assert engine.execute_action("use_relic", {"name": "干扰仪"})["success"]
    engine.state.turn_side = "opponent_side"
    assert not engine.combat.prepare_monster_phase()["actors"]
    before = (npc.current_mana, npc.actions_used_this_round, player.current_hp)
    direct = use_daowen(engine, "杀伐", npc=True, target_ref="player:0")
    assert not direct["success"] and "干扰" in direct["error"]
    assert (npc.current_mana, npc.actions_used_this_round, player.current_hp) == before
    choice = {"actor_ref": "enemy:0", "daowen": {"name": "杀伐", "target_ref": "player:0", "x": 1}}
    with pytest.raises(ValueError, match="干扰"):
        engine.combat.resolve_monster_phase([choice], prepared)
    print(f"干扰仪：候选有→无；直提拒绝：{direct['error']}；法力/已用出手/目标生命 {before} 不变")


def test_fake_note_credits_the_user_not_the_player_pool(tmp_path):
    engine, _, npc = duel(tmp_path)
    item = give_item(engine, npc, "假钞贴")
    engine.state.fake_attribute_points = 7
    npc.fake_attribute_points = 3
    engine.state.turn_side = "opponent_side"
    used = engine.execute_action("use_relic", {"name": "假钞贴", "actor_ref": "enemy:0"})
    assert used["success"], used
    assert (engine.state.fake_attribute_points, npc.fake_attribute_points, item.current_uses) == (7, 23, 1)
    assert used["result"]["fake_attribute_points"] == 23
    print(f"假钞贴：对手假点 3→{npc.fake_attribute_points}，玩家 {engine.state.fake_attribute_points} 不变，耐久→{item.current_uses}")


@pytest.mark.parametrize("npc_uses", [False, True], ids=["player", "npc"])
def test_small_forge_sets_current_and_max_to_x(tmp_path, npc_uses):
    engine, player, npc = duel(tmp_path)
    caster = npc if npc_uses else player
    known = TWISTED_TOOL_LIBRARY | EVENT_CONSUMABLES
    give_daowen(caster, "锻造")
    if npc_uses:
        engine.state.turn_side = "opponent_side"
    forged = use_daowen(engine, "锻造", npc=npc_uses)
    assert forged["success"], forged
    if npc_uses:
        item, = npc.consumables
        assert not engine.state.pending_item_choices and not engine.state.consumables
    else:
        candidate = next(name for name in engine.state.pending_item_choices if known[name][0] > 1)
        claim = engine.execute_action("choose_discovered_item", {"item_name": candidate})
        assert claim["success"], claim
        item, = engine.state.consumables
    assert known[item.name][0] > 1
    assert (item.current_uses, item.max_uses, caster.current_mana) == (1, 1, 25)
    print(f"锻造：{caster.name} X=1 得到{item.name}（基准{known[item.name][0]}），实际 {item.current_uses}/{item.max_uses}，法力30→{caster.current_mana}")


def test_nonplayer_trade_uses_the_finite_stock_and_gives_the_actual_caster(tmp_path):
    engine, _, npc = duel(tmp_path)
    state = engine.state
    state.relic_pool_initialized = True
    state.relics_pool = [Relic("叠鳞甲", ""), Relic("守夜灯", "")]
    state.relics = [Relic("玩家原有遗物", "")]
    give_daowen(npc, "交易", 2)
    original = list(npc.relics)
    state.turn_side = "opponent_side"
    result = use_daowen(engine, "交易", npc=True, x=2)
    assert result["success"], result
    acquired = sorted(r.name for r in npc.relics if "本场" in r.tags)
    assert acquired == sorted(["叠鳞甲", "守夜灯"])
    assert [r.name for r in state.relics] == ["玩家原有遗物"]
    assert not state.relics_pool and not state.pending_relic_choices and npc.attribute_points == 15
    print(f"交易：{npc.name}真属性点45→{npc.attribute_points}，领取本场遗物 {acquired}；玩家库存不变，玩家待选=[]")
    npc.is_alive = False
    finished = engine.execute_action("battle_end", {})
    assert finished["success"], finished
    assert npc.relics == original and not state.relics_pool


def test_aid_accepts_a_beneficial_sustained_status_chosen_by_the_actual_user(tmp_path):
    engine, player, npc = duel(tmp_path)
    item = give_item(engine, npc, "急救箱")
    player.add_status(StatusEffect("强化", 2, value=4))
    npc.add_status(StatusEffect("强化", -1, value=4))
    npc.add_status(StatusEffect("坏死", 2, value=1))
    npc.status_effects.append(StatusEffect("过期状态", 0))
    engine.state.turn_side = "opponent_side"
    request = {"name": "急救箱", "actor_ref": "enemy:0"}
    invalid = engine.execute_action("use_relic", {**request, "remove_status": "过期状态"})
    assert not invalid["success"] and "强化" in invalid["error"] and "坏死" in invalid["error"]
    assert item.current_uses == 2
    used = engine.execute_action("use_relic", {**request, "remove_status": "强化"})
    assert used["success"], used
    assert used["result"]["removed_status"] == "强化"
    assert not npc.has_status("强化") and npc.has_status("坏死") and player.has_status("强化")
    print(f"急救箱：{npc.name}主动选清持续∞【强化】，自己的【坏死】及玩家的【强化】保留，耐久2→{used['result']['uses_remaining']}")


@pytest.mark.parametrize("block", ["格挡", "庇护"])
def test_grenade_decrements_actions_even_when_all_four_hits_are_blocked(tmp_path, block):
    engine, player, npc = duel(tmp_path)
    item = give_item(engine, player, "高爆手雷")
    if block == "格挡":
        npc.gain_shield(100)
    else:
        npc.add_status(StatusEffect("庇护", -1, value=4))
    before = engine.combat.single_round_action_count(npc)
    used = engine.execute_action("use_relic", {"name": "高爆手雷", "target_ref": "enemy:0"})
    assert used["success"], used
    result = used["result"]
    assert result["yinyang"]["actual_damage"] == 0 and result["nade_minus"] == 1
    assert npc.current_hp == 100 and item.current_uses == 1
    left = engine.combat.single_round_action_count(npc)
    assert left == before - 1
    print(f"高爆手雷：四段由{block}全挡，实伤0，目标生命100不变，出手预算{before}→{left}")


@pytest.mark.parametrize("npc_holds", [False, True], ids=["player", "npc"])
def test_redirect_asks_a_fresh_question_to_the_holder_and_only_acceptance_wears_item(tmp_path, npc_holds):
    engine, player, npc = duel(tmp_path)
    holder, source = (npc, player) if npc_holds else (player, npc)
    item = give_item(engine, holder, "万钧印")
    give_item(engine, source, "万钧印")
    asks = []
    answers = iter(("decline", "use", "decline"))

    def choose(request):
        assert request.holder_id == holder.runtime_id and request.options == ("use", "decline")
        assert request.context["source_id"] == source.runtime_id and request.context["amount"] == 8
        answer = next(answers)
        asks.append((request.holder_name, request.context["remaining_uses"], answer))
        return answer

    engine.set_settlement_chooser(choose)
    rejected = deal_damage(engine.combat, source, holder, 8)
    assert "wanjunyin" not in rejected and (holder.current_hp, source.current_hp, item.current_uses) == (92, 100, 3)
    accepted = deal_damage(engine.combat, source, holder, 8)
    assert accepted["wanjunyin"]["converted_to"] == source.name
    assert (holder.current_hp, source.current_hp, item.current_uses) == (92, 92, 2)
    deal_damage(engine.combat, source, holder, 8)
    assert (holder.current_hp, source.current_hp, item.current_uses) == (84, 92, 2)
    assert asks == [(holder.name, 3, "decline"), (holder.name, 3, "use"), (holder.name, 2, "decline")]
    print(f"万钧印：询问{holder.name}三次（拒绝/同意/拒绝），耐久3→3→2→2，持有者生命100→84，来源生命100→92")


def test_settlement_chooser_is_generic_and_preview_never_calls_it(tmp_path):
    engine, player, npc = duel(tmp_path)
    give_item(engine, npc, "万钧印")
    give_daowen(player, "阴阳")
    asked = []

    def chooser(request):
        asked.append((request.key, request.holder_id))
        return request.options[0]

    engine.set_settlement_chooser(chooser)
    assert engine.combat.ask_settlement_choice(npc, key="independent_choice", question="选择一项",
                                                options=("left", "right"), default="right") == "left"
    assert asked == [("independent_choice", npc.runtime_id)]
    asked.clear()
    params = {"daowen_name": "阴阳", "x": 1, "target_ref": "enemy:0", "hit_damages": [1]}
    preview = ActionPreview(engine).preview("use_daowen", params)
    assert preview["result"]["success"] and not asked
    assert player.current_hp == npc.current_hp == 100
    result = engine.execute_action("use_daowen", params)
    assert result["success"] and asked == [("damage_redirect", npc.runtime_id)]
    assert player.current_hp == 99 and npc.current_hp == 100


def test_no_choice_provider_never_spends_durability_implicitly(tmp_path):
    engine, player, npc = duel(tmp_path)
    item = give_item(engine, player, "万钧印")
    assert "wanjunyin" not in deal_damage(engine.combat, npc, player, 8)
    assert player.current_hp == 92 and item.current_uses == 3


def test_interference_blocks_reaction_step_without_spending_mana(tmp_path):
    engine, player, npc = duel(tmp_path)
    give_daowen(npc, "杀伐")
    npc.add_status(StatusEffect("干扰", 1, value=1))
    early, logs = engine.combat._daowen_step_preflight(
        daowen="杀伐", x=1, calc=DaoWenEngine.resolve("杀伐", 1, target=player), caster=npc, target=player,
        refs=engine.combat._combat_entity_refs(), entry_extra={}, policy=engine.combat.EVENT_STEP_POLICY)
    assert early is not None and "干扰" in early.detail and not logs
    assert npc.current_mana == 30 and player.current_hp == 100


def test_jammer_rejects_direct_truth_but_allows_manual_zero_to_decline(tmp_path):
    engine, player, npc = duel(tmp_path)
    give_daowen(player, "真理")
    give_daowen(player, "杀伐")
    player.add_status(StatusEffect("干扰", 1, value=1))
    direct = engine.execute_action("use_truth_eye", {"target_ref": "enemy:0", "statement": "陈述"})
    assert not direct["success"] and "干扰" in direct["error"]
    assert not engine._pending_interrupts
    skipped = use_daowen(engine, "杀伐", x=0, target_ref="enemy:0")
    assert skipped["success"] and skipped["skipped"] and (player.current_mana, player.actions_used_this_round, npc.current_hp) == (30, 0, 100)


def test_jammer_interrupts_a_real_spell_between_steps_without_charging_that_step(tmp_path):
    engine, player, npc = duel(tmp_path)
    give_daowen(player, "杀伐")
    tool = give_item(engine, npc, "干扰仪")
    params = {"flow": "发动杀伐X于目标→发动杀伐X于目标", "target_ref": "enemy:0",
              "steps": [{"x": 1, "target_ref": "enemy:0"}] * 2}
    cast = engine.execute_action("cast", params)
    assert cast["success"] and cast["result"]["execution_status"] == "awaiting_window", cast
    assert (player.actions_used_this_round, player.current_mana, npc.current_hp) == (1, 29, 99)
    jammed = engine.execute_action("use_relic", {"name": "干扰仪", "actor_ref": "enemy:0"})
    assert jammed["success"] and tool.current_uses == 1, jammed
    progress = jammed["spell_progress"][-1]
    assert progress["execution_status"] == "interrupted" and "干扰" in progress["interrupt_detail"]
    assert (player.actions_used_this_round, player.current_mana, npc.current_hp) == (1, 29, 99)


def test_player_fake_note_still_credits_the_player_pool(tmp_path):
    engine, player, npc = duel(tmp_path)
    item = give_item(engine, player, "假钞贴")
    npc.fake_attribute_points = 3
    engine.state.fake_attribute_points = 7
    used = engine.execute_action("use_relic", {"name": "假钞贴"})
    assert used["success"] and used["result"]["fake_attribute_points"] == 27
    assert (engine.state.fake_attribute_points, npc.fake_attribute_points, item.current_uses) == (27, 3, 1)


def test_forge_does_not_change_the_durability_of_ordinary_discoveries(tmp_path):
    engine, _, _ = duel(tmp_path)
    assert engine._offer_item_discovery(["备用血泵"], "扭曲都市探索")["success"]
    result = engine.execute_action("choose_discovered_item", {"item_name": "备用血泵"})
    assert result["success"], result
    item, = engine.state.consumables
    assert (item.current_uses, item.max_uses) == (3, 3)


def test_trade_checks_the_opposing_reincarnators_actual_inventory_before_drawing(tmp_path):
    engine, _, _ = duel(tmp_path)
    state = engine.state
    opponent = Entity("对垒者", "轮回者", blood_limit=100, current_hp=100, attribute_points=45)
    state.enemies = [opponent]
    state.turn_side = "opponent_side"
    give_daowen(opponent, "交易")
    state.opponent_relics = [Relic(f"对垒原件{i}", "") for i in range(9)]  # 道纹1页+遗物9页。
    state.relic_pool_initialized = True
    trade_item = Relic("叠鳞甲", "")
    state.relics_pool = [trade_item]
    before_draws = len(engine.dice.get_history())
    full = use_daowen(engine, "交易", npc=True)
    assert full["success"] and (opponent.attribute_points, len(state.opponent_relics)) == (30, 9), full
    assert state.relics_pool == [trade_item] and len(engine.dice.get_history()) == before_draws
    state.opponent_relics.pop()
    state.turn_side = "opponent_side"
    opponent.actions_used_this_round = 0
    opened = use_daowen(engine, "交易", npc=True)
    assert opened["success"] and opponent.attribute_points == 15
    assert state.opponent_relics[-1] is trade_item and "本场" in trade_item.tags
    assert not state.relics_pool and not state.relics and not opponent.relics
    assert not state.pending_relic_choices
    opponent.is_alive = False
    assert engine.execute_action("battle_end", {})["success"]
    assert len(state.opponent_relics) == 8 and not state.relics_pool
    print("交易：对垒轮回者满10页不掷骰、不领取；空1页后领入对手仓，战终只删除本场件")


def test_trade_player_claim_preserves_d15_and_stops_when_finite_stock_runs_out(tmp_path):
    engine, player, npc = duel(tmp_path)
    state = engine.state
    give_daowen(player, "交易", 3)
    state.attribute_points = 45
    state.relics = [Relic(f"玩家原件{i}", "") for i in range(9)]
    state.relic_pool_initialized = True
    trade_item = Relic("叠鳞甲", "")
    state.relics_pool = [trade_item]
    invoked = use_daowen(engine, "交易", x=3)
    assert invoked["success"] and state.attribute_points == 0 and state.pending_relic_discovery_rounds == 2
    assert player.pages_used == 10 and state.relics_pool == [trade_item]
    result = engine.execute_action("choose_discovered_relic", {"relic_name": trade_item.name})
    assert result["success"] and player.pages_used == 11
    assert not state.relics_pool and not state.pending_relic_choices and state.pending_relic_discovery_rounds == 0
    npc.is_alive = False
    assert engine.execute_action("battle_end", {})["success"]
    assert player.pages_used == 10 and len(state.relics) == 9 and not state.relics_pool
    print("交易：玩家满页按 D15 正常领取，页数10→11；库存耗尽不再待选，战终回到10页、不返池")


def test_aid_only_lists_live_statuses_and_uses_the_normal_removal_settlement(tmp_path):
    engine, player, _ = duel(tmp_path)
    item = give_item(engine, player, "急救箱")
    player.current_hp = 70
    player.add_status(StatusEffect("变形", 2, effect_data={"identity": "怪物"}))
    player.status_effects.append(StatusEffect("旧状态", 0))
    assert player.race == "怪物"
    action = next(action for action in engine.get_available_actions()["actions"]
                  if action["action_type"] == "use_relic" and action["params_schema"]["name"] == item.name)
    assert action["params_schema"]["remove_status"] == ["变形"]
    used = engine.execute_action("use_relic", {"name": item.name, "remove_status": "变形"})
    assert used["success"] and used["result"]["removed_status"] == "变形", used
    assert player.race == "微光者" and player.current_hp == 95 and item.current_uses == 1


def test_wanjunyin_after_gaizao_spends_the_shared_pool_only_on_agreement(tmp_path):
    engine, player, npc = duel(tmp_path)
    engine.state.phase = "pre_battle"
    engine.state.current_region = "扭曲都市"
    engine.state.energy = 3
    give_item(engine, player, "万钧印")
    give_item(engine, player, "储能电池")
    merged = engine.execute_action("pre_battle_action", {
        "sub_action": "改造", "tier": 2, "names": ["万钧印", "储能电池"], "target": "储能电池"})
    assert merged["success"], merged
    host, = engine.state.consumables
    engine.state.phase = "in_combat"
    asks = []

    def chooser(request):
        assert request.holder_id == player.runtime_id and request.context["relic"] == "储能电池"
        asks.append(request.context["remaining_uses"])
        return "decline" if len(asks) == 1 else "use"

    engine.set_settlement_chooser(chooser)
    deal_damage(engine.combat, npc, player, 8)
    assert host.current_uses == 6 and (player.current_hp, npc.current_hp) == (92, 100)
    deal_damage(engine.combat, npc, player, 8)
    assert host.current_uses == 5 and (player.current_hp, npc.current_hp) == (92, 92) and asks == [6, 6]


def test_wanjunyin_in_the_opponents_relic_pool_is_asked_of_that_holder(tmp_path):
    engine, player, _ = duel(tmp_path)
    opponent = Entity("对垒者", "轮回者", blood_limit=100, current_hp=100)
    engine.state.enemies = [opponent]
    item = Relic("万钧印", "", current_uses=3, max_uses=3)
    engine.state.opponent_relics.append(item)
    asked = []

    def chooser(request):
        asked.append(request.holder_id)
        return "use"

    engine.set_settlement_chooser(chooser)
    result = deal_damage(engine.combat, player, opponent, 8)
    assert "wanjunyin" in result and asked == [opponent.runtime_id]
    assert (player.current_hp, opponent.current_hp, item.current_uses) == (92, 100, 2)


def test_trade_from_a_battle_end_spell_cannot_keep_a_temporary_relic(tmp_path):
    engine, _, npc = duel(tmp_path)
    state = engine.state
    friend = Entity("同伴", "朋友", blood_limit=60, current_hp=60, attribute_points=15)
    state.friends = [friend]
    give_daowen(friend, "交易")
    state.relics_pool = [Relic("叠鳞甲", "")]
    state.relic_pool_initialized = True
    spell = Spell("战末交易", ["交易"], "战终", "发动交易X于自身")
    engine.combat.complete_spell(friend, spell)
    npc.is_alive = False
    completed = engine.execute_action("battle_end", {"spell_choices": {
        "friend:0": {spell.name: {"use": True, "steps": [{"x": 1, "target_ref": "friend:0"}]}},
    }})
    assert completed["success"], completed
    assert "叠鳞甲" in completed["result"]["battle_only_relics_cleared"]
    assert friend.attribute_points == 0 and not friend.relics and not state.relics_pool
