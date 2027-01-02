# 层级：实现层
"""胜负唯一计分 AI（WinOnlyAI）守卫测试。

胜 +1 / 败 −1，无论什么手段什么战术。
WinOnlyAI 用「整局推演的结局 ±1」做最终裁决（启发式只裁剪提案）。
本文件守住两件事：
1. 推演世界切换不泄漏——同 seed 复跑两次逐字节一致（世界换回不干净会立刻发散）；
2. 结构性结论在 ±1 口径下复现。按 2026-12-13 通用先手裁定，16 法限方先手并以阴阳X=16终结；换席后仍由该高法限方获胜。
"""
import hashlib
import os

import sim.duel_chronicle as dc
from sim.win_only_ai import WinOnlyAI, win_only_cls

W = dc.WINNER_DIR
CH_FULL = os.path.join(W, "普攻武斗_69.json")    # 26血/速12/法12
DF_FULL = os.path.join(W, "普攻武斗_429.json")   # 4血/速10/法16


def _render_md5(rec: dict) -> str:
    return hashlib.md5(dc.render(rec).encode()).hexdigest()


def test_win_only_world_swap_no_leak_same_seed_identical():
    """同 seed 复跑两次：判定+逐手实录逐字节一致（推演世界换回不净即发散）。"""
    r1 = dc.chronicle(CH_FULL, DF_FULL, 1, ai_cls=WinOnlyAI)
    r2 = dc.chronicle(CH_FULL, DF_FULL, 1, ai_cls=WinOnlyAI)
    assert r1["verdict"] == r2["verdict"]
    assert _render_md5(r1) == _render_md5(r2)


def test_win_only_strutsural_verdicts_both_seats():
    """按现行先手规则复现 ±1 结论：16 法限方无论坐哪席都先手并获胜。"""
    v = dc.chronicle(CH_FULL, DF_FULL, 1, ai_cls=WinOnlyAI)["verdict"]
    assert v["winner"] == "defender"  # 16法限守擂方先手
    rec2 = dc.chronicle(DF_FULL, CH_FULL, 1, ai_cls=WinOnlyAI)
    v2 = rec2["verdict"]
    if v2["winner"] != "challenger":
        # 失败时保留完整实录，便于定位先手后的首个分叉。
        with open("/tmp/win_only_structural_fail.txt", "w", encoding="utf-8") as f:
            f.write(f"verdict={v2}\n" + dc.render(rec2))
    assert v2["winner"] == "challenger"  # 16法限挑战方先手


def test_win_only_is_run_duel_pvp_default():
    """胜负唯一计分是死斗默认口径（不许悄悄改回去）。"""
    from sim.duel_pvp import _default_ai_cls
    assert _default_ai_cls() is WinOnlyAI


def test_win_only_is_pve_default_everywhere():
    """用户裁定二审：一切打分都用胜负唯一计分——PvE 默认也是 WinOnlyAI。"""
    import inspect
    from sim import build_learner as bl
    src = inspect.getsource(bl._play)
    assert "WinOnlyAI" in src          # 默认类落点在 _play
    from sim.duel_pvp import _default_ai_cls
    assert _default_ai_cls() is WinOnlyAI
    # 混合类：遗言桥为提案器、±1 为裁决（MRO 保证裁决覆写提案器口径）
    from sim.legacy_mentor import LegacyAwareAI
    hybrid = win_only_cls(LegacyAwareAI)
    assert issubclass(hybrid, WinOnlyAI) and issubclass(hybrid, LegacyAwareAI)


def test_win_only_pve_playout_signs():
    """PvE 推演判分：残局收割=+1（世界换回不净会污染第二段）。"""
    import shutil
    import tempfile
    from engine.api import GameEngine
    from tests.setup_support import finish_initial_daowen, hand_priority_to_player
    from sim.optional_actions import start_battle, start_round

    tmp_seal = tempfile.mktemp(suffix=".json")
    shutil.copy(os.path.join(W, "普攻武斗_69.json"), tmp_seal)
    # 2026-12 配方式增援下 seed 7 第1场有1只增援波次，推演清场需无待进增援；
    # seed 42 实测怪物为无增援的孢子母体，残局收割推演稳定判胜 +1。
    e = GameEngine(db_path=tempfile.mktemp(suffix=".db"), rng_seed=42,
                   sealed_candidate_path=tmp_seal, death_book_path=dc.CANON_BOOK)
    e.execute_action("setup_attributes", {"name": "探针", "blood_points": 3,
                                           "mana_points": 12})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    setup = e.execute_action("setup_choose_region", {"region": "扭曲都市"})
    e.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    e.state.energy = 0
    start_battle(e)
    start_round(e)
    # 先手判定后优先权可能仍停在 opponent_side；须先把优先权交给轮回者，
    # 否则 WinOnlyAI 推演每次 _probe 全被优先权闸门拒绝。
    hand_priority_to_player(e)
    ai = WinOnlyAI(e)
    # 旧普攻候选已删除（2026-12-09 裁定）：伤害候选只能来自道纹（杀伐）。
    cand = next(c for c in ai._daowen_candidates() if c.get("kind") == "damage")
    for m in e.state.enemies:
        m.current_hp = 1
    assert ai._playout_score(cand) == 1      # 收割残局 → 胜 +1
    # 「满血墙 → 推不出胜负 ≠+1」已失效（2026-09-10 实测）：攻次×攻力改制后
    # 纯普攻 10 回合可磨死 258 血墙，墙打不动人时第 5 回合死于凡庸钟——满血墙
    # +1 是合法终局，旧断言物理上不可能成立。伪造 +1 的结构保障在 _playout_pve
    # 只因「深拷贝世界内敌方全灭」返回 1；世界泄漏由本文件第一条逐字节守卫钉死。
    # 此处改钉：推演后真实世界毫发无损（预演零副作用）。
    for m in e.state.enemies:
        m.current_hp = m.blood_limit
    ai._playout_score(cand)
    for m in e.state.enemies:
        assert m.is_alive and m.current_hp == m.blood_limit


class _VetoProbe(WinOnlyAI):
    """最小桩：只喂一个候选，其余协作方全部替身（只测提案层否决与裁决序）。"""

    def __init__(self, mutation, labels_scores, *, threshold_after=50, sensitive_after=True):
        self._actor = None
        player = type("P", (), {
            "mutation_count": mutation, "name": "探针", "is_alive": True,
            "current_mana": 0, "current_hp": 1, "shield": 0,
        })()
        state = type("S", (), {"player": player, "enemies": []})()
        self.engine = type("E", (), {"state": state, "execute_action": staticmethod(
            lambda a, p: {"success": True, "action": a})})()
        self._pv = type("V", (), {
            "preview": staticmethod(lambda a, p: {
                "result": {"success": True},
                "diff": {"player": {"mutation_after": mutation + p.get("x", 0) * 8,
                                    "mutation_threshold_after": threshold_after,
                                    "mutation_sensitive_after": sensitive_after}},
                "all_gone": False}),
            "preview_sequence": staticmethod(lambda steps: {
                "result": {"success": True},
                "diff": {"player": {"mutation_delta": 0}},
                "all_gone": False})})()
        self.used = {}
        self._labels_scores = labels_scores          # {label: 启发式分}

    @property
    def previewer(self):
        return self._pv

    def _daowen_candidates(self):
        return [{"label": lb, "action": f"cast_{lb}", "params": {"x": 1}}
                for lb in self._labels_scores]

    def _resonance_candidates(self):
        return []

    def _ladder_candidates(self):
        return []

    def _score_candidate(self, diff, label, kind=None, target=None):
        return self._labels_scores[label]

    def _playout_score(self, cand):
        return -1                                    # 推演全败：考验平局裁决序

    def _run_steps(self, steps):
        return {"success": True}


def test_collapse_line_veto_rejects_mutation_suicide():
    """预演后达自身阈值（P=25，48+8≥50），提案层否决。"""
    ai = _VetoProbe(mutation=48, labels_scores={"封印X=1": 5.0})
    assert ai._dynamic_action() is None              # 唯一候选 projected=56 → 否决


def test_collapse_line_veto_allows_safe_cast():
    """P=100 时 48+8 不达阈值 200；同样的动作照常执行。"""
    ai = _VetoProbe(mutation=48, labels_scores={"封印X=1": 5.0}, threshold_after=200)
    r = ai._dynamic_action()
    assert r is not None and r.get("success")


def test_mutation_veto_uses_previewed_race():
    ai = _VetoProbe(mutation=48, labels_scores={"封印X=1": 5.0}, sensitive_after=False)
    assert ai._dynamic_action()["success"]


def test_survival_tiebreak_prefers_later_death():
    """存活时长裁决（六审训练）：推演全败时，死得晚的候选胜出。"""
    ai = _VetoProbe(mutation=10, labels_scores={"甲": 5.0, "乙": 5.0})

    def fake_score(cand):
        ai._last_survival = 5 if cand["label"] == "乙" else 2
        return -1
    ai._playout_score = fake_score
    r = ai._dynamic_action()
    assert r is not None
    # 推演全败（同 -1）→ 死得晚的「乙」胜出（非提案序首选）
    assert r["action"] == "cast_乙", f"存活裁决失效: {r}"


def test_candidate_merge_tolerates_list_params():
    """提案去重键要能吃下列表参数（2026-10-31 死斗崩溃回归）。

    【波及】的参数是 `targets=[{...}, {...}]`，【冰冻】是
    `freeze_daowen=[...]`，【流动/遗忘】是 `status_indices={ref: [...]}`。
    旧实现用 `tuple(sorted(params.items()))` 拼键，列表一进元组就
    `TypeError: unhashable type: 'list'`，整场死斗直接崩在 WinOnlyAI 里。
    """
    from sim.win_only_ai import _candidate_key, _merge_ladder

    bobo = {"action": "cast_daowen", "label": "波及X=1",
            "params": {"daowen_name": "波及", "x": 1,
                       "targets": [{"target_ref": "enemy:0", },
                                         {"target_ref": "enemy:1", }]}}
    ice = {"action": "cast_daowen", "label": "冰冻X=2",
           "params": {"daowen_name": "冰冻", "x": 2,
                      "freeze_daowen": ["杀伐", "再生"]}}
    # 两个带列表的候选必须各有各的键
    assert len({_candidate_key(bobo), _candidate_key(ice)}) == 2
    # 列表与等价元组归一到同一个键（参数容器不同不该被当成两个动作）
    assert (_candidate_key({"action": "a", "params": {"t": [1, 2]}})
            == _candidate_key({"action": "a", "params": {"t": (1, 2)}}))
    # 爬梯席并提案席：重复的不进，新的进，全程不抛 TypeError
    merged = _merge_ladder([bobo], [dict(ice), dict(bobo)])
    assert [c["label"] for c in merged] == ["波及X=1", "冰冻X=2"]
