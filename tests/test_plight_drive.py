# 层级：规则层
"""困境驱动回归（2026-12-24 J3：困境只是倾向，只挂进化、不强制）。

现行口径：怪物陷入困境（check_monster_difficulty ≥1 劣势信号）时——
  1. 有借用票（轮回者持有、自身未持有的道纹）且异变预算足够（支付5X后
     仍低于崩溃阈值50）→ 进化优先，借轮回者X值最高的道纹；
  2. 无票或预算不足 → 不强制任何行动（含不强制离场），按常规回合继续。
门禁：死斗不驱动；决斗敌方（轮回者，非怪物）永不驱动；每场战斗每怪限一次。
（旧裁定「无票强制逃跑离场」「高异变进化不受限」均已被 J2/J3 取代。）
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity
from sim.build_learner import _drive_plight_monsters
from tests.setup_support import finish_initial_daowen


def _engine(tmp_path, seed: int = 20260823) -> GameEngine:
    return GameEngine(
        db_path=str(tmp_path / "p.db"),
        save_dir=str(tmp_path / "saves"),
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "death.md"),
        rng_seed=seed,
    )


def _dw(entity: Entity, name: str, x: int = 1) -> None:
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=x)


def _combat(engine: GameEngine, monsters: list[Entity], player_daowen: dict) -> Entity:
    player = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=100, current_mana=100,  
                    )
    for name, x in player_daowen.items():
        _dw(player, name, x)
    engine.state.player = player
    engine.state.friends = []
    engine.state.employees = []
    engine.state.enemies = monsters
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.pending_monster_phase = {}
    engine.state.current_round = 2
    engine.combat.reset_monster_activation()   # 等价战始重置（绕过 battle_start 的夹具）
    return player


def _plight_monster(name: str = "困境兽", hp_ratio: float = 0.29) -> Entity:
    m = Entity(name, "怪物", blood_limit=100, current_hp=int(100 * hp_ratio),
               )
    _dw(m, "狂暴", 2)   # 与玩家道纹错开，保证借用池非空
    return m


def test_plight_evolution_first_borrows_player_daowen(tmp_path):
    """困境+有票+预算足 → 进化：随机借玩家3种未持有道纹（值抄目标），付异变5X。"""
    e = _engine(tmp_path)
    _full_ok(e)
    m = _plight_monster()
    _combat(e, [m], {"加害": 4, "自愈": 2})
    before = set(m.dao_wen)
    telemetry: dict = {}
    _drive_plight_monsters(e, telemetry)
    assert m.is_alive, "进化的怪物不应离场"
    borrowed = set(m.dao_wen) - before
    assert len(borrowed) == 2, f"借用池仅2种，策略X=min(预算,池大小)=2: {borrowed}"
    for name in borrowed:
        assert name in e.state.player.dao_wen, "借用须来自轮回者持有"
        assert m.dao_wen[name].x_value == e.state.player.dao_wen[name].x_value, "借用X应抄目标"
    assert m.mutation_count == 10, f"门票异变=5X=10，实际{m.mutation_count}"
    assert telemetry["plight"]["evolve"] == 1
    assert id(m) in e.combat._monster_evolved
    # 每场限一次：再次驱动不得重复触发
    _drive_plight_monsters(e, telemetry)
    assert telemetry["plight"]["evolve"] == 1


def test_plight_no_ticket_monster_not_driven(tmp_path):
    """玩家道纹怪物全持有（无借用票）→ J3 不强制任何行动：留在场上按常规回合继续。"""
    e = _engine(tmp_path)
    _full_ok(e)
    m = _plight_monster()
    _combat(e, [m], {"狂暴": 5})   # 怪物已持有狂暴 → borrowable 为空
    telemetry: dict = {}
    _drive_plight_monsters(e, telemetry)
    assert m.is_alive and not m.is_departed and m.departure_reason == ""
    assert id(m) not in e.combat._monster_evolved, "未进化也未消耗每场一次的名额"
    assert telemetry.get("plight", {}) == {}


@pytest.mark.parametrize("mutation_before", [46, 90])
def test_plight_high_mutation_not_driven_to_evolve(tmp_path, mutation_before):
    """J2/J3：高异变怪物的可用 X 被崩溃预算钳制为 0 → 不进化、也不强制离场。

    （旧口径「高异变仍进化且不受限」已被崩溃结算取代：支付达50层即命零，
    借纹在崩溃前不会生效，故预算口径保证支付后仍低于阈值。）"""
    e = _engine(tmp_path)
    _full_ok(e)
    m = _plight_monster()
    m.mutation_count = mutation_before
    _combat(e, [m], {"加害": 4})
    option = e.combat.get_plight_evolution_options()[0]
    assert option["max_x_by_mutation"] == 0 and option["mutation_lost_exempt"] is True
    telemetry: dict = {}
    _drive_plight_monsters(e, telemetry)
    assert m.is_alive and not m.is_departed
    assert m.mutation_count == mutation_before
    assert "加害" not in m.dao_wen
    assert telemetry.get("plight", {}) == {}


def test_plight_never_drives_non_monster(tmp_path):
    """决斗敌方是轮回者（entity_type≠怪物）：即使困境信号齐全也永不驱动。"""
    e = _engine(tmp_path)
    _full_ok(e)
    champ = Entity("卫冕冠军", "轮回者", blood_limit=100, current_hp=20,
                   )
    _combat(e, [champ], {"加害": 4})
    telemetry: dict = {}
    _drive_plight_monsters(e, telemetry)
    assert champ.is_alive and not champ.dao_wen.get("加害")
    assert telemetry.get("plight", {}) == {}


def test_plight_no_drive_without_signals(tmp_path):
    """无困境信号的怪物不驱动（idle循环不得每回合清空怪物）。"""
    e = _engine(tmp_path)
    _full_ok(e)
    m = Entity("强壮兽", "怪物", blood_limit=100, current_hp=100,
               )
    _dw(m, "狂暴", 2)
    _combat(e, [m], {"加害": 4})
    telemetry: dict = {}
    _drive_plight_monsters(e, telemetry)
    assert m.is_alive and not m.dao_wen.get("加害")
    assert telemetry.get("plight", {}) == {}


def _full_ok(engine: GameEngine) -> None:
    assert engine.execute_action("setup_attributes", {
        "name": "测试", "blood_points": 11,  "mana_points": 6})["success"]
    assert finish_initial_daowen(engine)["success"]
    assert engine.execute_action("setup_choose_resonance", {"resonance_type": "反转"})["success"]
    assert engine.execute_action("setup_choose_region", {"region": "龙心谷"})["success"]
