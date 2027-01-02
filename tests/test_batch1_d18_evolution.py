# 层级：规则层
"""第一批 D18 证明：进化改异变5X + 借目标自身未拥有的随机X种道纹。

- 借用种数==X、全部来自目标现持有、怪物原本未持有、值抄目标；
- 候选不足X种时拒绝且不扣异变；
- 旧式指定单种（daowen 参数）被拒绝。
"""
from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity
from tests.setup_support import finish_initial_daowen


def _engine(player_kinds=("杀伐", "脆弱", "庇护")):
    e = GameEngine(db_path="/tmp/d18_evo.db", rng_seed=7)
    e.execute_action("setup_attributes",
                     {"name": "贾凡", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e)
    for n in player_kinds:
        e.state.player.dao_wen[n] = DaoWenInstance(
            dao_wen=DaoWen(name=n, formula="", cost_type="消耗",
                           cost_formula="X", effect_formula=""), x_value=3)
    e.combat.reset_monster_activation()
    e.state.phase = "in_combat"
    m = Entity(name="困境怪", entity_type="怪物", blood_limit=120, current_hp=30)
    e.state.enemies.append(m)
    return e, m


def test_d18_borrows_x_kinds_copied_values():
    e, m = _engine()
    r = e.execute_action("declare_evolution", {"monster": "困境怪", "x": 2})
    assert r["success"], r.get("error")
    assert len(r["borrowed"]) == 2
    for b in r["borrowed"]:
        assert b["name"] in e.state.player.dao_wen
        assert m.dao_wen[b["name"]].x_value == e.state.player.dao_wen[b["name"]].x_value, "值应抄目标"
    assert m.mutation_count == 10  # 异变5X（X=2）


def test_d18_rejects_insufficient_candidates_without_cost():
    e, m = _engine(player_kinds=("杀伐",))
    e.state.player.dao_wen = {"杀伐": e.state.player.dao_wen["杀伐"]}
    r = e.execute_action("declare_evolution", {"monster": "困境怪", "x": 2})
    assert not r["success"] and "不足" in r["error"]
    assert m.mutation_count == 0


def test_d18_rejects_legacy_single_daowen_param():
    e, m = _engine()
    r = e.execute_action("declare_evolution",
                         {"monster": "困境怪", "daowen": "杀伐", "x": 1})
    assert not r["success"] and m.mutation_count == 0
