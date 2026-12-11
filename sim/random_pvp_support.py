"""随机 PvP 角色构建与对局组装助手。

这是被测试和 CLI 审计脚本 import 的研究库，按仓库约定保留在 sim/ 根目录；
不被 engine/ 或 webapp/ 生产代码依赖。
"""
from __future__ import annotations

import copy
import random
from pathlib import Path

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.gamedata import BIRTH_DAOWEN
from engine.enums import GamePhase

ATTRIBUTE_BUDGET = 25
REGION = "龙心谷"
RESONANCES = ("转换", "反转", "曲解")

# 2026-12-10：献锋已删除，持续续航改用母本【再生】。
ARCHETYPES = {"高速爆发": {"attribute_points": (5, 14, 6), "daowen": ("连击", "超频", "弱化")}, "持续续航": {"attribute_points": (13, 6, 6), "daowen": ("自愈", "再生", "疯长")}}


def legal_attribute_splits() -> list[tuple[int, int, int]]:
    """合法的（血限属性点、速限属性点、法限属性点）分配，总额固定25。"""
    return [
        (blood, speed, mana)
        for blood in range(1, ATTRIBUTE_BUDGET + 1)
        for speed in range(2, ATTRIBUTE_BUDGET - blood + 1, 2)
        for mana in range(2, ATTRIBUTE_BUDGET - blood - speed + 1, 2)
        if blood + speed + mana == ATTRIBUTE_BUDGET
    ]


def _require_success(result: dict, step: str) -> dict:
    if not result.get("success"):
        raise RuntimeError(f"{step}失败：{result}")
    return result


def create_random_character(
    seed: int, name: str, workdir: Path,
    attribute_points: tuple[int, int, int] | None = None,
    archetype: str | None = None,
) -> tuple[GameEngine, dict]:
    """使用公开开局 action 创建角色；随机只负责从合法发现候选中选取。"""
    rng = random.Random(seed)
    blood_points, speed_points, mana_points = (
        attribute_points if attribute_points is not None
        else rng.choice(legal_attribute_splits())
    )
    engine = GameEngine(
        db_path=str(workdir / f"{name}.sqlite"),
        rng_seed=seed,
        sealed_candidate_path=str(workdir / f"{name}-sealed.json"),
        death_book_path=str(workdir / f"{name}-death-book.md"),
    )
    setup = _require_success(engine.execute_action("setup_attributes", {
        "name": name,
        "blood_points": blood_points,
        "speed_points": speed_points,
        "mana_points": mana_points,
    }), f"{name}属性分配")

    relic_choices = list(setup["result"]["relic_choices"])
    if not relic_choices:
        raise RuntimeError(f"{name}开局遗物候选为空")
    relic_name = rng.choice(relic_choices)
    _require_success(engine.execute_action("choose_discovered_relic", {
        "relic_name": relic_name,
    }), f"{name}选择开局遗物")

    daowen_choices = list(engine.state.pending_initial_daowen_choices)
    if not daowen_choices:
        raise RuntimeError(f"{name}初始道纹候选为空")
    daowen_name = rng.choice(daowen_choices)
    _require_success(engine.execute_action("setup_choose_initial_daowen", {
        "daowen_name": daowen_name,
    }), f"{name}选择初始道纹")

    resonance = rng.choice(RESONANCES)
    _require_success(engine.execute_action("setup_choose_resonance", {
        "resonance_type": resonance,
    }), f"{name}选择残韵")
    _require_success(engine.execute_action("setup_choose_region", {
        "region": REGION,
    }), f"{name}选择副本")

    player = engine.state.player
    if archetype is not None:
        profile = ARCHETYPES[archetype]
        daowen_names = list(profile["daowen"])
        registered = set(DaoWenEngine.list_all())
        if any(name not in registered for name in daowen_names):
            raise RuntimeError("流派配置包含未注册道纹")
        # 只保留出生自带道纹（现行注册名由 BIRTH_DAOWEN 给出）。
        # 旧写法写死【透支】，改名并入【聚能】后这里永远匹配不到，
        # 流派角色会静默丢掉出生道纹（daowen_count 3 而不是 3+1）。
        player.dao_wen = {name: player.dao_wen[name] for name in BIRTH_DAOWEN
                          if name in player.dao_wen}
        for name in daowen_names:
            engine._grant_named_daowen(player, name)
        engine._init_relic_pool()
        relic_pool = list(engine.state.relics_pool)
        if len(relic_pool) < 2:
            raise RuntimeError("真实遗物池不足2件")
        selected_relics = rng.sample(relic_pool, 2)
        engine.state.relics = copy.deepcopy(selected_relics)
        player.relics = copy.deepcopy(selected_relics)
        relic_name = [r.name for r in selected_relics]
        daowen_name = daowen_names
    # 兼容 PvP 双侧残韵读取：挑战者走 State 兼容账本，守擂者走 Entity 独立账本。
    player.resonance = dict(engine.state.resonance)
    build = {
        "name": name,
        "attribute_points": {
            "blood": blood_points,
            "speed": speed_points,
            "mana": mana_points,
            "total": blood_points + speed_points + mana_points,
        },
        "stats": {
            "blood_limit": player.blood_limit,
            "mana_limit": player.mana_limit,
            "speed_limit": player.speed_limit,
            "action_count": player.action_count,
        },
        "relic": relic_name,
        "relic_choices": relic_choices,
        "daowen": daowen_name,
        "daowen_choices": daowen_choices,
        "resonance": resonance,
        "archetype": archetype or "随机",
        "daowen_count": len(player.dao_wen),
        "relic_count": len(engine.state.relics),
    }
    return engine, build


def _initiative_key(entity) -> tuple[int, int, int, int]:
    return (entity.speed_limit, entity.mana_limit, entity.blood_limit, entity.current_hp)


def assemble_duel(challenger_engine: GameEngine, defender_engine: GameEngine,
                  seed: int) -> str:
    """把两个独立合法开局角色组装为 PvP 状态；返回先手侧。"""
    challenger = challenger_engine.state.player
    defender = copy.deepcopy(defender_engine.state.player)
    if challenger is None or defender is None:
        raise RuntimeError("随机角色构建不完整")

    defender.name = defender.name or "随机守擂者"
    defender.resonance = dict(defender_engine.state.resonance)
    defender.relics = copy.deepcopy(defender_engine.state.relics)

    state = challenger_engine.state
    state.enemies = [defender]
    state.opponent_relics = copy.deepcopy(defender_engine.state.relics)
    state.in_final_duel = True
    state.phase = GamePhase.IN_COMBAT.value
    state.combat_subphase = "await_round_start"
    state.duel_rounds_started = 0

    left = _initiative_key(challenger)
    right = _initiative_key(defender)
    if left == right:
        first = random.Random(seed ^ 0xD0E1).choice(("player_side", "opponent_side"))
        state.duel_tie_alternating = True
    else:
        first = "player_side" if left > right else "opponent_side"
        state.duel_tie_alternating = False
    state.duel_round_first = first
    state.duel_turn = first
    return first
