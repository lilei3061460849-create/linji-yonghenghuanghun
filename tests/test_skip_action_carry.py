"""Issue #162：跳过保留并跨回合累积未消耗的出手的真实引擎回归。"""
from __future__ import annotations

import math
import re
from pathlib import Path

from engine.api import GameEngine
from engine.models import Entity
from tests.attack_support import resolve_yinyang
from tests.setup_support import begin_round, finish_initial_daowen


def _new_engine(tmp_path) -> GameEngine:
    """走完整开局与战始，再替换成一只高血量、无随机遗物的受控靶怪。"""
    engine = GameEngine(
        db_path=str(tmp_path / "issue162.db"), rng_seed=1, autosave=False,
    )
    engine.execute_action("setup_attributes", {
        "blood_points": 11,  "mana_points": 6,
    })
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})
    engine.execute_action("choose_discovered_relic", {
        "relic_name": setup["result"]["relic_choices"][0],
    })
    engine.state.energy = 0
    assert engine.execute_action("battle_start", {"relic_choices": {}}).get("success")
    monster = Entity(
        name="靶怪", entity_type="怪物", blood_limit=10 ** 7, current_hp=10 ** 7,
        mana_limit=100, current_mana=100,  
    )
    engine.state.enemies.clear()
    engine.state.enemies.append(monster)
    # 2026-12-24 J2：法限100的偏爱回始授予会使其当场崩溃；须在 begin_round 前剥离。
    monster.relics = [r for r in monster.relics if r.name != "痛苦的偏爱"]
    assert begin_round(engine).get("success")

    # 隔离随机遗物和状态，只让“基础预算＋跳过结转”参与断言。
    engine.state.relics.clear()
    for entity in (engine.state.player, monster):
        entity.relics.clear()
        entity.status_effects.clear()
        entity.actions_carried_this_round = 0
        entity.actions_carried_next_round = 0
    player = engine.state.player
    player.current_hp = player.blood_limit = 200
    player.mana_limit = 100
    player.current_mana = 20
    player.earned_attribute_points = 100
    monster.current_hp = monster.blood_limit = 10 ** 7
    return engine


def _skip_current(engine: GameEngine, monster: Entity) -> None:
    side = engine.state.turn_side
    if side == "player_side":
        actor_ref = "player:0"
    else:
        actor_ref = next(
            ref for ref, entity in engine.combat._combat_entity_refs().items()
            if entity is monster
        )
    result = engine.execute_action("skip", {"actor_ref": actor_ref})
    assert result.get("success"), result


def _finish_round(engine: GameEngine, monster: Entity) -> None:
    """由两个阵营分别跳过，再走真实回终与回始。"""
    for _ in range(4):
        if engine.state.combat_subphase == "await_round_end":
            break
        _skip_current(engine, monster)
    assert engine.state.combat_subphase == "await_round_end"
    result = engine.execute_action("round_end", {})
    assert result.get("success"), result
    result = engine.execute_action("round_start", {})
    assert result.get("success"), result


def _player_turn(engine: GameEngine, monster: Entity) -> None:
    if engine.state.turn_side != "player_side":
        _skip_current(engine, monster)
    assert engine.state.turn_side == "player_side"


def test_consecutive_skips_accumulate_without_spending_actions(tmp_path):
    engine = _new_engine(tmp_path)
    player = engine.state.player
    monster = engine.state.enemies[0]

    for expected_budget in (2, 3, 4):
        _finish_round(engine, monster)
        assert player.actions_used_this_round == 0
        assert player.actions_carried_next_round == 0
        assert engine.combat.single_round_action_count(player) == expected_budget
        assert player.action_count == expected_budget


def test_spent_actions_are_not_carried_again(tmp_path):
    engine = _new_engine(tmp_path)
    player = engine.state.player
    monster = engine.state.enemies[0]

    # 第一次跳过后，下一回合有 2 手；只真实消耗 1 手再跳过。
    _finish_round(engine, monster)
    assert engine.combat.single_round_action_count(player) == 2
    _player_turn(engine, monster)
    player.current_mana = 20
    result = resolve_yinyang(engine, player.name, [], arm=False)
    assert result.get("success"), result
    assert player.actions_used_this_round == 1

    _finish_round(engine, monster)
    # 若把已消耗的 1 手再次结转，会错误得到 3 手；正确只保留剩余 1 手。
    assert engine.combat.single_round_action_count(player) == 2
    assert player.actions_carried_this_round == 1
    assert player.actions_used_this_round == 0


def test_accumulated_actions_pay_juneng_and_available_x_uses_same_budget(tmp_path):
    engine = _new_engine(tmp_path)
    player = engine.state.player
    monster = engine.state.enemies[0]
    engine._grant_named_daowen(player, "聚能")  # 聚能非出生自带（2026-12-21），夹具注入
    player.current_mana = 10

    # 连续跳过三回合后，基础 1 手逐回合累积，第 4 回合有效预算为 4。
    for _ in range(3):
        _finish_round(engine, monster)
    assert engine.combat.single_round_action_count(player) == 4
    _player_turn(engine, monster)
    player.current_mana = 0

    available = engine.get_available_actions()
    juneng = next(
        action for action in available["actions"]
        if action.get("action_type") == "use_daowen"
        and action.get("params_schema", {}).get("daowen_name") == "聚能"
    )
    assert juneng["params_schema"]["x"]["maximum"] == 2

    # 【聚能 X=2】真实支付 4 次出手，而不是只读到基础 1 手。
    result = engine.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "聚能", "x": 2,
        "target_ref": "player:0",  "trigger_spell_choices": {},
    })
    assert result.get("success"), result
    assert result["calculation"]["action_cost"] == 4
    assert player.actions_used_this_round == 4
    expected_gain = min(math.ceil(player.attribute_points_total * 2 * 20 / 100), player.mana_limit)
    assert expected_gain > 40  # 面板折算（血限200/法限100 → 234 点）区别于旧开局记账 100
    assert player.current_mana == expected_gain


def test_carry_uses_common_budget_for_all_combatant_types(tmp_path):
    engine = _new_engine(tmp_path)
    player = engine.state.player
    monster = engine.state.enemies[0]
    friend = Entity("朋友", "朋友", blood_limit=50, current_hp=50)
    employee = Entity("员工", "员工", blood_limit=50, current_hp=50, is_deployed=True)
    creation = Entity("造物", "造物", blood_limit=50, current_hp=50)
    engine.state.friends = [friend]
    engine.state.employees = [employee]
    engine.state.temp_friends = [creation]

    # 玩家侧跳过保存所有己方实体；敌方跳过保存怪物，不按身份特例。
    _finish_round(engine, monster)
    for entity in (player, friend, employee, creation, monster):
        assert entity.actions_carried_this_round == 1
        assert engine.combat.single_round_action_count(entity) == 2


def test_monster_phase_reads_the_same_carried_budget(tmp_path):
    engine = _new_engine(tmp_path)
    monster = engine.state.enemies[0]
    _finish_round(engine, monster)
    assert engine.combat.single_round_action_count(monster) == 2
    if engine.state.turn_side != "opponent_side":
        _skip_current(engine, engine.state.player)

    result = engine.execute_action("prepare_monster_phase", {})
    assert result.get("success"), result
    assert "enemy:0" in {
        actor["actor_ref"] for actor in result["result"]["actors"]
    }
    assert engine.combat.validate_action_budget(
        monster, 2, action_type="use_daowen",
    ) is None


def test_battle_boundaries_clear_carry(tmp_path):
    engine = _new_engine(tmp_path)
    player = engine.state.player
    player.actions_carried_this_round = 3
    player.actions_carried_next_round = 4
    injected = Entity(
        "新怪", "怪物", blood_limit=100, current_hp=100,
        mana_limit=10, current_mana=10,
    )
    injected.actions_carried_this_round = 5
    injected.actions_carried_next_round = 6
    engine.state.phase = "pre_battle"
    engine.state.combat_subphase = ""

    result = engine.execute_action("battle_start", {"inject_enemies": [injected]})
    assert result.get("success"), result
    assert player.actions_carried_this_round == player.actions_carried_next_round == 0
    assert injected.actions_carried_this_round == injected.actions_carried_next_round == 0

    # 战终同样不把旧场结转留给后续战斗。
    player.actions_carried_this_round = 2
    player.actions_carried_next_round = 3
    engine.state.enemies.clear()
    engine.state.monster_reinforcements = []
    engine.state.delayed_monster_reentries = []
    retired = Entity("旧尸", "怪物", blood_limit=10, current_hp=0, is_alive=False)
    retired.actions_carried_this_round = 2
    reserve = Entity("地图怪", "怪物", blood_limit=10, current_hp=10)
    reserve.actions_carried_next_round = 3
    engine.state.dead_monsters = [retired]
    engine.state.world_enemy_reserve = [reserve]
    engine.state.combat_subphase = "await_round_end"
    result = engine.execute_action("battle_end", {})
    assert result.get("success"), result
    assert player.actions_carried_this_round == player.actions_carried_next_round == 0
    assert retired.actions_carried_this_round == retired.actions_carried_next_round == 0
    assert reserve.actions_carried_this_round == reserve.actions_carried_next_round == 0


def test_auto_skip_also_carries_unspent_actions(tmp_path):
    engine = _new_engine(tmp_path)
    player = engine.state.player
    monster = engine.state.enemies[0]
    _finish_round(engine, monster)
    assert engine.combat.single_round_action_count(monster) == 2

    # 怪物仍有预算，但没有可提交行动时走自动跳过，而不是丢掉余手。
    # 第 2 回合回始可能已有增援怪进场，把所有在场敌怪都清空牌与法力以测纯跳过路径。
    for foe in engine.state.enemies:
        foe.dao_wen.clear()
        foe.current_mana = 0
    engine.state.turn_side = "opponent_side"
    engine.state.combat_subphase = "player_actions"
    engine.combat._ended_turn_sides.clear()
    result = engine.execute_action("prepare_monster_phase", {})
    assert result.get("success") and result.get("skipped"), result
    assert monster.actions_used_this_round == 0
    assert monster.actions_carried_next_round == 2

    _finish_round(engine, monster)
    assert engine.combat.single_round_action_count(monster) == 3


def test_round_penalty_applies_to_carried_budget_before_saving(tmp_path):
    from engine.models import Relic, StatusEffect

    engine = _new_engine(tmp_path)
    player = engine.state.player
    monster = engine.state.enemies[0]
    monster.status_effects.clear()
    monster.add_status(StatusEffect(
        name="无力", value=1, remaining_rounds=1, source="test",
    ))
    monster.actions_carried_this_round = 2
    assert engine._action_budget_of(monster) == 2

    engine.state.relics.append(Relic("沉重枷锁", ""))
    player.hostile_targeters_this_battle.add(monster.runtime_id)
    effects = engine.combat.resolve_heavy_shackles_on_skip(player)
    assert effects and effects[0]["remaining_after"] == 1
    assert engine._action_budget_of(monster) == 1

    engine.combat.save_skipped_action_carry("opponent_side")
    assert monster.actions_carried_next_round == 1


def test_validator_accepts_accumulated_action_budget(tmp_path):
    from engine.validator import RuleValidator

    engine = _new_engine(tmp_path)
    monster = engine.state.enemies[0]
    for _ in range(2):
        _finish_round(engine, monster)
    validator = RuleValidator(db_path=str(tmp_path / "violations.db"))
    validation = validator.validate(
        engine.state, {"action": "skip", "params": {}}, {"success": True},
    )
    assert not [
        warning for warning in validation["warnings"]
        if warning.get("rule_name") == "出手次数计算"
    ], validation["warnings"]


def test_save_load_and_new_duel_snapshot_boundary(tmp_path):
    engine = _new_engine(tmp_path)
    monster = engine.state.enemies[0]
    _finish_round(engine, monster)
    engine.save_dir = str(tmp_path / "saves")
    assert engine.save_game("carry").get("success")

    # 跨 GameEngine 实例读档，两拍字段都不能在持久化边界丢失。
    loaded = GameEngine(
        db_path=str(tmp_path / "loaded.db"), save_dir=engine.save_dir,
        rng_seed=2, autosave=False,
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "book.md"),
    )
    result = loaded.load_game("carry")
    assert result.get("success"), result
    player = loaded.state.player
    assert player.actions_carried_this_round == 1
    assert player.actions_carried_next_round == 0
    assert loaded.combat.single_round_action_count(player) == 2

    # 封存/死斗快照用于新场，不能把旧战斗的结转带给对手。
    player.actions_carried_this_round = 3
    player.actions_carried_next_round = 4
    snapshot = loaded._serialize_full_character()
    restored = loaded._restore_side_from_snapshot(snapshot)
    assert restored[0].actions_carried_this_round == 0
    assert restored[0].actions_carried_next_round == 0


def test_rule_text_and_generated_sources_share_cross_round_carry():
    """六类交付位置使用同一口径；生成物仍由各自生成器逐字守护。"""
    root = Path(__file__).resolve().parents[1]
    phrase = "保留并跨回合累积"
    old_phrase = "保留当前出手数量"
    for relpath in (
        "规则正文.md",
        "data/rules/game_rules.toml",
        "engine/handlers/available_actions.py",
        "engine/api.py",
        "webapp/server.py",
        "全道纹索引.md",
        "AI_CONTEXT.md",
    ):
        text = (root / relpath).read_text(encoding="utf-8")
        if relpath == "AI_CONTEXT.md":
            # 第一节关键词链接化会把「跨回合」包成链接，先还原纯文本再比对用词。
            text = re.sub(r"\[([^\]]+)\]\(#gloss-[^)]+\)", r"\1", text)
        assert phrase in text, relpath
        assert old_phrase not in text, relpath
