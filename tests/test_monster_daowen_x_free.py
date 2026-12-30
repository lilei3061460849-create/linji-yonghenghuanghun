"""面板不写死 X（x_free）时，怪物 AI 在发动时自选 X 的契约测试。

道纹 X 不再写死在面板上，改由怪物 AI 在发动时自选，
**上限只受法限或者代价限制**。面板不带数字 → x_free，X 由提交方在 [1, max_x] 内自选；
面板带数字 → 固定 X，行为与旧版一致（迁移期两种写法都必须能跑）。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.api import GameEngine
from engine.gamedata import BIRTH_DAOWEN
from engine.models import DaoWen, DaoWenInstance, Entity


def _engine(tmp_path, seed: int = 20260822) -> GameEngine:
    return GameEngine(
        db_path=str(tmp_path / "w.db"),
        save_dir=str(tmp_path / "saves"),
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "death.md"),
        rng_seed=seed,
    )


def _monster(mana: int = 14, free_daowen=("弱化",)):
    m = Entity("测试怪", "怪物", blood_limit=234, current_hp=234,
                
               mana_limit=mana, current_mana=mana, )
    for name in free_daowen:
        m.dao_wen[name] = DaoWenInstance(
            DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X",
                   effect_formula=""),
            x_value=0, x_free=True)
    return m


def _setup(e: GameEngine, monster: Entity):
    player = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=100, current_mana=100,  
                    )
    e.state.player = player
    e.state.friends = []
    e.state.employees = []
    e.state.enemies = [monster]
    e.state.phase = "in_combat"
    e.state.combat_subphase = "player_actions"
    e.state.turn_side = "opponent_side"  # 本组直接驱动怪物阶段，显式交给敌方优先权
    e.state.pending_monster_phase = {}
    e.state.current_round = 2      # 跳过白板回合，怪物可发动道纹
    return player


def _prepare(e):
    prep = e.execute_action("prepare_monster_phase", {})
    actor = prep["result"]["actors"][0]
    return prep, actor


def _opt(actor, name=None):
    """取本次要测的那条道纹选项。

    任何角色出生自带 BIRTH_DAOWEN（现为【聚能】，原【透支】），它同样出现在
    daowen_options 里；本文件测的是面板/提交的 X 契约，默认按
    engine/gamedata.py::BIRTH_DAOWEN 跳过出生自带项，不写死旧名。
    """
    for option in actor["daowen_options"]:
        if name is not None:
            if option["name"] == name:
                return option
        elif option["name"] not in BIRTH_DAOWEN:
            return option
    raise AssertionError(f"面板里没有可测的道纹选项：{actor['daowen_options']}")


def _resolve(e, prep, actor, x, name=None):
    # prepare 快照已无 attack_target_options（攻击入口删除）；目标取该道纹自己的 target_options。
    opt = _opt(actor, name)
    dao = {"name": opt["name"],
           "trigger_spell_choices": {}}
    if x is not None:
        dao["x"] = x
    if opt["requires_target"]:
        dao["target_ref"] = opt["target_options"][0]["ref"]
    return e.execute_action("resolve_monster_phase", {
        "token": prep["result"]["token"],
        "choices": [{"actor_ref": actor["actor_ref"], "daowen": dao}],  # 单槽＝一个道纹，不附带攻击
    })


# ---------------- 正常路径 ----------------

def test_x_free_daowen_accepts_submitted_x_and_scales_cost(tmp_path):
    """正常路径：面板不写 X 时，提交方自选 X，代价按 X 缩放。

    弱化是【消耗】类，代价 2X。法限 14 → 上限 X=7，付 2×7=14。
    """
    for x, expected_paid in ((1, 2), (3, 6), (7, 14)):
        e = _engine(tmp_path)
        m = _monster(mana=14)
        _setup(e, m)
        prep, actor = _prepare(e)
        opt = _opt(actor, "弱化")
        assert opt["x_free"] is True and opt["max_x"] == 7, opt
        before = m.current_mana
        r = _resolve(e, prep, actor, x)
        assert r["success"], r.get("error")
        assert before - m.current_mana == expected_paid, (
            f"X={x} 应扣 {expected_paid} 法力，实际扣 {before - m.current_mana}")


def test_fixed_x_daowen_unchanged(tmp_path):
    """错误对照：面板写死 X 的道纹走固定 X 分支，不受自选 X 影响。"""
    e = _engine(tmp_path)
    m = Entity("测试怪", "怪物", blood_limit=234, current_hp=234,
                 mana_limit=14, current_mana=14,
               )
    m.dao_wen["弱化"] = DaoWenInstance(
        DaoWen(name="弱化", formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=2, x_free=False)
    _setup(e, m)
    prep, actor = _prepare(e)
    opt = _opt(actor, "弱化")
    assert opt["x_free"] is False and opt["x"] == 2
    before = m.current_mana
    r = _resolve(e, prep, actor, None)      # 不提交 x 也应成功
    assert r["success"], r.get("error")
    assert before - m.current_mana == 4     # 固定 X=2 → 2×2


# ---------------- 边界 ----------------

def test_max_x_boundary_accepted_and_exceeded_rejected(tmp_path):
    """边界：X=max_x 可发动，X=max_x+1 被拒。"""
    e = _engine(tmp_path)
    m = _monster(mana=14)                    # 上限 7
    _setup(e, m)
    prep, actor = _prepare(e)
    assert _resolve(e, prep, actor, 7)["success"]

    e = _engine(tmp_path)
    m = _monster(mana=14)
    _setup(e, m)
    prep, actor = _prepare(e)
    r = _resolve(e, prep, actor, 8)
    assert r["success"] is False
    assert "超出可负担范围" in r.get("error", ""), r.get("error")


@pytest.mark.parametrize("mutation_before", [0, 49, 150])
def test_monster_mutation_daowen_has_no_lost_cap(tmp_path, mutation_before):
    """全力按异变5X计费且成功结算；怪物异变叠满只发免疫，不迷失也不崩溃致死。"""
    e = _engine(tmp_path)
    m = _monster(mana=14, free_daowen=())
    m.mutation_count = mutation_before
    m.dao_wen["全力"] = DaoWenInstance(
        DaoWen(name="全力", formula="", cost_type="异变", cost_formula="5X",
               effect_formula=""), x_value=0, x_free=True)
    _setup(e, m)
    prep, actor = _prepare(e)
    opt = next(o for o in actor["daowen_options"] if o["name"] == "全力")
    assert opt["max_x"] == e.combat._DAOWEN_X_PROBE_CAP, opt
    result = _resolve(e, prep, actor, 10)
    assert result["success"], result
    assert m.mutation_count == mutation_before + 50
    assert m.is_alive and m.current_hp > 0
    from engine.models import MUTATION_IMMUNITY_INTERVAL, mutation_immunity_pool_for
    expected = min(m.mutation_count // MUTATION_IMMUNITY_INTERVAL,
                   len(mutation_immunity_pool_for(m)))
    assert len(m.mutation_immunities) == expected
    assert len(set(m.mutation_immunities)) == expected, "免疫不重复"
    assert "迷失" not in m.mutation_immunities, "迷失不只作用于微光者，不在怪物池里"


@pytest.mark.parametrize("name,per_x", [("全力", 5), ("必中", 1)])
def test_monster_mutation_cost_is_paid_exactly_once(tmp_path, name, per_x):
    """异变代价只付一次，且数值＝条文自己的 cost_mutation（没有怪物专用倍率）。

    Issue #150 D：曾经「怪物阶段先付一次 + 效果层再付一次」重复计费（全力X=10 实付 100 而非 50）；
    现在两条路径经同一个幂等入口，只结算一次。
    """
    for x in (1, 3):
        e = _engine(tmp_path)
        m = _monster(mana=40, free_daowen=(name,))
        m.mutation_count = 0
        _setup(e, m)
        prep, actor = _prepare(e)
        result = _resolve(e, prep, actor, x, name=name)
        assert result["success"], result
        assert m.mutation_count == per_x * x, \
            f"{name}X={x} 应只付{per_x * x}层异变，实付{m.mutation_count}"


def test_player_and_monster_pay_the_same_mutation_cost(tmp_path):
    """同一个道纹，轮回者与怪物付的异变层数必须一致。"""
    e = _engine(tmp_path)
    m = _monster(mana=40, free_daowen=(("必中"),))
    m.mutation_count = 0
    _setup(e, m)
    prep, actor = _prepare(e)
    assert _resolve(e, prep, actor, 2, name="必中")["success"]
    monster_paid = m.mutation_count

    player = e.state.player
    player.dao_wen["必中"] = DaoWenInstance(
        DaoWen(name="必中", formula="", cost_type="异变", cost_formula="X", effect_formula=""))
    before = player.mutation_count
    r = e.execute_action("use_daowen", {"daowen_name": "必中", "x": 2,
                                        "target_ref": "player:0", })
    assert r["success"], r
    assert player.mutation_count - before == monster_paid, \
        "同一道纹的异变代价不得因身份不同而改变"


def test_unaffordable_daowen_filtered_from_prepare(tmp_path):
    """边界：连 X=1 都付不起时，prepare 不列出该道纹。"""
    e = _engine(tmp_path)
    m = _monster(mana=1)                     # 弱化 2X，X=1 就要 2 点法力 → 付不起
    _setup(e, m)
    prep, actor = _prepare(e)
    assert not [o for o in actor["daowen_options"] if o["name"] == "弱化"], \
        "付不起的道纹不应出现在 prepare 候选里"


# ---------------- 错误输入 ----------------

@pytest.mark.parametrize("bad_x", ["3", 3.0, True, [3]])
def test_non_integer_x_rejected(tmp_path, bad_x):
    """错误输入：提交的 x 必须是整数，否则拒绝。

    注意 True 是 int 的子类，必须显式排除（否则会被当成 X=1）。
    """
    e = _engine(tmp_path)
    m = _monster(mana=14)
    _setup(e, m)
    prep, actor = _prepare(e)
    r = _resolve(e, prep, actor, bad_x)
    assert r["success"] is False
    assert "x必须是整数" in r.get("error", ""), r.get("error")


def test_missing_x_falls_back_to_max(tmp_path):
    """不提交 x 时回退到可负担上限，而不是报错。

    这是"改面板不能改坏"的兜底：sim/ 下几十处怪物阶段驱动各自拼装提交字典，
    面板去掉 X 后它们不会凭空多出 x 字段。若硬报错，迁面板就等于让模拟器
    与手操流程当场跑不起来。回退到上限保证旧驱动继续可用。
    """
    e = _engine(tmp_path)
    m = _monster(mana=14)                    # 弱化 2X → 上限 7
    _setup(e, m)
    prep, actor = _prepare(e)
    before = m.current_mana
    r = _resolve(e, prep, actor, None)
    assert r["success"], r.get("error")
    assert before - m.current_mana == 14     # 回退到 X=7 → 2×7=14


def test_negative_and_zero_x_rejected(tmp_path):
    """错误输入：X 必须 ≥1。"""
    for bad in (0, -1):
        e = _engine(tmp_path)
        m = _monster(mana=14)
        _setup(e, m)
        prep, actor = _prepare(e)
        r = _resolve(e, prep, actor, bad)
        assert r["success"] is False
        assert "超出可负担范围" in r.get("error", ""), r.get("error")


# ---------------- 预演评分选 X（选案 C） ----------------

def _preview_scenario(tmp_path, dw, *, monster_hp=300, monster_mana=40,
                      monster_speed=2, player_mana=10, player_speed=3,
                      seed=20260822):
    """构造一个可预演的怪物阶段，返回 (engine, monster, actor, prep)。"""
    e = _engine(tmp_path, seed)
    m = Entity("测试怪", "怪物", blood_limit=monster_hp, current_hp=monster_hp,
                
               mana_limit=monster_mana, current_mana=monster_mana,
               )
    m.dao_wen[dw] = DaoWenInstance(
        DaoWen(name=dw, formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=0, x_free=True)
    p = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100,
               mana_limit=player_mana, current_mana=player_mana,
                
               )
    e.state.player = p
    e.state.friends = []
    e.state.employees = []
    e.state.enemies = [m]
    e.state.phase = "in_combat"
    e.state.combat_subphase = "player_actions"
    e.state.turn_side = "opponent_side"
    e.state.pending_monster_phase = {}
    e.state.current_round = 2
    prep = e.execute_action("prepare_monster_phase", {})
    return e, m, prep["result"]["actors"][0], prep


def _chosen_x(e, m, actor, prep, dw):
    """走 sim 侧完整的提交拼装（含正确的自身/敌方选目标）后取评分选出的 X。"""
    from sim.monster_targets import pick_monster_daowen_target, pick_monster_daowen_x
    opt = next(o for o in actor["daowen_options"] if o["name"] == dw)
    dao = {"name": dw,
           "trigger_spell_choices": {}}
    # 必须用怪物 AI 的选目标：把自身回血打到玩家身上等于喂养敌方，
    # 评分会惩罚，X 恒为 1（曾据此误判"持续类被低估"）。
    if opt["requires_target"]:
        dao["target_ref"] = pick_monster_daowen_target(e, actor["actor_ref"], opt)
    choice = {"actor_ref": actor["actor_ref"], "daowen": dao}  # 单槽＝一个道纹，不附带攻击
    return pick_monster_daowen_x(e, m, opt, choice, prep["result"]["token"])


def test_heal_x_scales_with_missing_hp(tmp_path):
    """正常路径：【再生】按需回血，不浪费法力过量治疗。

    目标必须选自身——打到玩家身上等于喂养敌方，评分会惩罚。
    """
    # 满血：不治疗，取最小值
    e, m, actor, prep = _preview_scenario(tmp_path, "再生")
    assert _chosen_x(e, m, actor, prep, "再生") == 1
    # 缺 60 生命（再生回 4X）→ X=15 正好补满
    e, m, actor, prep = _preview_scenario(tmp_path, "再生", monster_hp=300)
    m.current_hp = 240
    assert _chosen_x(e, m, actor, prep, "再生") == 15


def test_persistent_duration_buff_scales_with_expected_rounds(tmp_path):
    """边界：持续X类道纹（此处用【全力】代替已删的【狂暴】【减速】）duration=X，
    效果下回合才兑现——单步预演看不到收益。

    2026-12 Issue #150 P3 裁定：攻击面板（攻次×攻力）退役后，按攻击估算的
    每回合产出不复存在，sim.monster_targets._persistent_duration_value 恒为 0
    ——时长不再随「预期还能打几回合」缩放，两种时局都只由预演分数决定（同解）。
    """
    # 敌方每回合仅 6 伤（旧口径：预期能打很久，曾取更长持续时间）
    e, m, actor, prep = _preview_scenario(tmp_path, "全力", player_mana=2)
    long_x = _chosen_x(e, m, actor, prep, "全力")

    # 敌方每回合 90 伤（旧口径：朝不保夕，曾买短时长）
    e, m, actor, prep = _preview_scenario(tmp_path, "全力", player_mana=30)
    short_x = _chosen_x(e, m, actor, prep, "全力")
    assert long_x == short_x, (
        f"时长补项已随攻击面板退役（恒0），两种时局应同解：{long_x} vs {short_x}")


def test_original_monster_mutation_cost_can_trigger_redemption(tmp_path):
    e = _engine(tmp_path)
    m = _monster(mana=14, free_daowen=("必中",))
    m.blood_limit = 100
    m.current_hp = 20
    m.mutation_count = 40
    _setup(e, m)
    prep, actor = _prepare(e)
    r = _resolve(e, prep, actor, 1, name="必中")
    assert r["success"], r
    # 【必中X】条文是「支付：异变X」，怪物与轮回者同口径，付 1 层（不是 5 层）。
    # 45 层会超出救赎的异变上限 49 之外的另一条门禁（≤49 才可救赎），
    # 所以这里用 49→50 之外的真实路径：先付 1 层到 41 且生命≤20%，仍可救赎。
    assert m.mutation_count == 41, "【必中X】按条文付异变X，不再有怪物专用5倍"
    assert e.state.pending_redemption["runtime_id"] == m.runtime_id
    assert not m.has_status("必中")


def test_original_monster_mutation_cost_queues_without_applying_effect(tmp_path):
    e = _engine(tmp_path)
    m = _monster(mana=14, free_daowen=("必中",))
    m.blood_limit, m.current_hp, m.mutation_count = 100, 20, 40
    _setup(e, m)
    first = Entity("已待决", "怪物", blood_limit=100, current_hp=20, mana_limit=4,
                     mutation_count=40)
    e.state.enemies.insert(0, first)
    prep = e.execute_action("prepare_monster_phase", {})
    actor = next(a for a in prep["result"]["actors"] if a["actor_ref"] == "enemy:1")
    option = _opt(actor, "必中")
    e.combat.check_redemption(first)
    # 2026-12-13 裁定：必中改为对目标施加持续状态（需要target_ref）；血影字段已删除。
    choice = {"name": "必中", "x": 1, "target_ref": "player:0",
              "trigger_spell_choices": {}}
    r = e.combat._resolve_monster_daowen_choice(
        m, choice, e.combat._combat_entity_refs(), set(), option)
    assert r["interrupted_by_redemption"]
    # 【必中X】按条文付异变X（X=1 → 1 层），与轮回者同口径。
    assert m.mutation_count == 41 and e.combat.is_redemption_pending(m)
    # 新语义：必中应施加给目标而非施法者；救赎中断后目标也不应被施加。
    assert not m.has_status("必中")
    assert not e.state.player.has_status("必中")
