"""
怪物代价类道纹支付与防复读规则测试。
规则：怪物与轮回者、微光者同口径持有[法限]（废止了旧条文
「怪物不持有法力、发动道纹不支付法力」）；本文件聚焦**代价类**道纹（代价类型
非【消耗】，不走法力制），发动时必须照常支付对应代价：
- 发动【冷却X】道纹（如束缚/迟滞）后立即进入冷却，同场内禁止复读；
  冷却数额≤法限对怪物同样生效（用户裁定2026-12-25：怪物不再有特例，
  与微光者同口径，无「冷却代价类 X≤1」钳制，面板 X 按原值结算）；
- 发动【流血X】（如连击）扣除自身生命，生命不足无法发动；
- 发动【衰老X】扣除血限，发动【疲惫X】扣除速度，发动【异变5X】累加异变。
"""
import pytest
from engine.api import GameEngine
from engine.models import Entity, DaoWen, DaoWenInstance


from tests.setup_support import (begin_battle, begin_round, finish_initial_daowen,
                                 strip_monster_relics)
def _setup_engine(tmp_path):
    e = GameEngine(db_path=str(tmp_path / "test.db"), rng_seed=4)
    e.execute_action("setup_attributes", {
        "name": "贾希希", "blood_points": 5,  "mana_points": 12
    })
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    s = e.execute_action("setup_choose_region", {"region": "龙心谷"})
    e.execute_action("choose_discovered_relic", {"relic_name": s["result"]["relic_choices"][0]})
    # 开局随机遗物与支付断言无关；setup 完成后清空，避免千荆甲反噬混入流血成本。
    e.state.relics.clear()
    return e


def _begin_player_round(engine):
    """本文件聚焦支付/冷却；排除怪物随机遗物并明确轮回者侧优先权。"""
    strip_monster_relics(engine)
    result = begin_round(engine, priority="player_side")
    assert result["success"], result
    return result


def _install_test_monster(engine, monster):
    """支付测试不覆盖出怪波次/雕塑：固定单一活靶并清空无关增援。"""
    monster.mana_limit = max(monster.mana_limit, 5)
    monster.current_mana = monster.mana_limit
    engine.state.enemies[:] = [monster]
    engine.state.monster_reinforcements.clear()


def test_monster_cooldown_daowen_sets_cooldown_and_cannot_repeat(tmp_path):
    """正常路径：怪物发动【迟滞】后，道纹进入冷却，后续回合不再列出，禁止复读。

    2026-12-07：【全速】改名【破碎】、支付改为法力（不再属冷却类），
    本用例改用仍是冷却代价的【迟滞】验证「冷却数额≤法限 + 防复读」。
    用户裁定（2026-12-25）：怪物不再有「冷却代价类 X≤1」特例，与微光者同口径。
    """
    e = _setup_engine(tmp_path)
    p = e.state.player
    started = begin_battle(e)
    assert started["success"], started
    m = Entity("靶怪", "怪物", blood_limit=80, current_hp=80, )
    _install_test_monster(e, m)

    # 第一回合提交先天阴阳；独立攻击入口已删除，空行动不合法。
    assert _begin_player_round(e)["success"]
    assert e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": m.name})["success"]
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    actor = prepared["result"]["actors"][0]
    resolved = e.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"],
        "choices": [{"actor_ref": actor["actor_ref"],
                     "daowen": {"name": "阴阳", "x": 1, "target_ref": "player:0"}}],
    })
    assert resolved["success"], resolved
    assert e.execute_action("round_end", {})["success"]

    # 第2回合：怪物获得【迟滞】（2026-09-15 删除白板后，怪物持有道纹即当回合可发动）
    m.dao_wen["迟滞"] = DaoWenInstance(
        DaoWen(name="迟滞", formula="", cost_type="冷却", cost_formula="X", effect_formula=""),
        x_value=3
    )
    assert _begin_player_round(e)["success"]
    assert e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": m.name})["success"]
    pmp2 = e.execute_action("prepare_monster_phase", {})
    actor2 = pmp2["result"]["actors"][0]
    daowen_names = [opt["name"] for opt in actor2["daowen_options"]]
    assert "迟滞" in daowen_names

    # 提交发动迟滞
    resolved = e.execute_action("resolve_monster_phase", {
        "token": pmp2["result"]["token"],
        "choices": [{
            "actor_ref": actor2["actor_ref"],
            "daowen": {"name": "迟滞", "target_ref": "player:0"},
        }]
    })
    assert resolved["success"], resolved
    assert e.execute_action("round_end", {})["success"]

    # 验证（口径）：用户裁定（2026-12-25）怪物与微光者同口径，废止
    # 「冷却代价类 X≤1」——面板 X=3、法限≥5 时按原值结算，进入冷却3场；
    # can_use 为 False（防复读不变）
    assert m.dao_wen["迟滞"].cooldown_remaining == 3
    assert m.dao_wen["迟滞"].can_use() is False

    # 下一回合（第3回合）：prepare 不应再列出【迟滞】（防复读）。
    # 迟滞X=3 现按原值结算：目标每次行动所需出手+1、持续3场，轮回者预算1
    # 不足以发动【杀伐】（需2次），故本回合以 skip（不消耗出手）推进到怪物阶段。
    assert _begin_player_round(e)["success"]
    assert e.execute_action("skip", {"actor_ref": "player:0"})["success"]
    pmp3 = e.execute_action("prepare_monster_phase", {})
    actor3 = pmp3["result"]["actors"][0]
    daowen_names3 = [opt["name"] for opt in actor3["daowen_options"]]
    assert "迟滞" not in daowen_names3, "冷却中的道纹不得再次列为可用选项，严禁复读"


def test_monster_bleed_cost_daowen_deducts_monster_hp(tmp_path):
    """正常路径：怪物发动连击必须扣除自身生命（支付流血代价）。"""
    e = _setup_engine(tmp_path)
    started = begin_battle(e)
    assert started["success"], started
    m = Entity("靶怪", "怪物", blood_limit=80, current_hp=80, )
    _install_test_monster(e, m)

    # 第一回合提交先天阴阳；独立攻击入口已删除，空行动不合法。
    assert _begin_player_round(e)["success"]
    assert e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": m.name})["success"]
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    actor = prepared["result"]["actors"][0]
    resolved = e.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"],
        "choices": [{"actor_ref": actor["actor_ref"],
                     "daowen": {"name": "阴阳", "x": 1, "target_ref": "player:0"}}],
    })
    assert resolved["success"], resolved
    assert e.execute_action("round_end", {})["success"]

    # 第2回合：怪物获得连击后发动（删除白板后，持有即可发动）
    m.dao_wen["连击"] = DaoWenInstance(
        DaoWen(name="连击", formula="", cost_type="流血", cost_formula="X", effect_formula=""),
        x_value=2
    )
    assert _begin_player_round(e)["success"]
    assert e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": m.name})["success"]
    hp_after_player_hit = m.current_hp

    pmp2 = e.execute_action("prepare_monster_phase", {})
    actor2 = pmp2["result"]["actors"][0]
    assert "连击" in [opt["name"] for opt in actor2["daowen_options"]]

    resolved = e.execute_action("resolve_monster_phase", {
        "token": pmp2["result"]["token"],
        "choices": [{
            "actor_ref": actor2["actor_ref"],
            "daowen": {"name": "连击", "target_ref": "player:0"},
        }]
    })

    assert resolved["success"], resolved
    # 验证：怪物生命真实扣除了连击2的代价（2026-11-09 最简比 生命2X：2×2=4点）
    assert m.current_hp == hp_after_player_hit - 4, f"怪物发动连击2应扣4生命，实扣{hp_after_player_hit - m.current_hp}"


def test_monster_cannot_cast_when_hp_insufficient_for_cost(tmp_path):
    """边界条件/错误输入：怪物当前生命不足以支付代价时，无法发动代价道纹。"""
    e = _setup_engine(tmp_path)
    started = begin_battle(e)
    assert started["success"], started
    # 低血夹具用高异变隔离救赎，专测生命代价不足。
    m = Entity("靶怪", "怪物", blood_limit=80, current_hp=10,  
               mutation_count=50)
    m.dao_wen["连击"] = DaoWenInstance(
        DaoWen(name="连击", formula="", cost_type="流血", cost_formula="X", effect_formula=""),
        x_value=50
    )
    _install_test_monster(e, m)

    _begin_player_round(e)
    assert e.execute_action("skip", {"actor_ref": "player:0"})["success"]
    pmp = e.execute_action("prepare_monster_phase", {})
    assert pmp["success"], pmp
    actor = pmp["result"]["actors"][0]
    
    # 尝试非法强制提交付不起代价的道纹，必须被拒绝或跳过
    res = e.execute_action("resolve_monster_phase", {
        "token": pmp["result"]["token"],
        "choices": [{
            "actor_ref": actor["actor_ref"],
            "daowen": {"name": "连击", "target_ref": "player:0"},
        }]
    })
    # 应当被拒绝或结算为跳过，怪物不得自杀
    assert res["success"] is False or any(d.get("daowen_skipped") for d in res.get("result", {}).get("details", []))
    assert m.is_alive is True


def test_monster_cooldown_over_mana_limit_not_listed(tmp_path):
    """边界条件：冷却数额>法限时（如法限2、面板迟滞X=3），prepare 不得列出该道纹。

    用户裁定（2026-12-25）：怪物与微光者一样有法限，不再有「冷却代价类 X≤1」
    特例——冷却数额≤法限由 resolve 统一校验（B5），超限在准备阶段过滤，
    不得让整个准备阶段失败，也不得降为 X=1 放行。
    """
    e = _setup_engine(tmp_path)
    started = begin_battle(e)
    assert started["success"], started
    m = Entity("靶怪", "怪物", blood_limit=80, current_hp=80, )
    _install_test_monster(e, m)
    m.mana_limit = 2
    m.current_mana = 2
    m.dao_wen["迟滞"] = DaoWenInstance(
        DaoWen(name="迟滞", formula="", cost_type="冷却", cost_formula="X", effect_formula=""),
        x_value=3
    )

    _begin_player_round(e)
    assert e.execute_action("skip", {"actor_ref": "player:0"})["success"]
    pmp = e.execute_action("prepare_monster_phase", {})
    assert pmp["success"], pmp
    actor = pmp["result"]["actors"][0]
    daowen_names = [opt["name"] for opt in actor["daowen_options"]]
    assert "迟滞" not in daowen_names, "冷却数额3>法限2 应不可发动，prepare 不得列出"
