"""
pytest 风格测试 - 【逃离】道纹 + 新道纹【典当】+【逼债】删除。

2026-12-07 用户裁定：旧的独立「逃跑」行动（declare_escape）整体删除，
脱离战斗统一走【逃离】道纹（先天道纹，所有角色出生自带）：
支付法力X 获得X层逃离，层数 ≥ 敌方法限−自身法限 时立刻脱离本场战斗；
最终死斗/【不离】不可逃跑。
典当X（罪孽专属，顶替逼债的闭环格）：代价失忆2X；发现获得X种道纹
（发现池=局外【学习】口径；轮回者逐组3选1领取，怪物即时随机授予）。

运行方式：
    python -m pytest tests/test_escape_and_diandang.py -v
"""
import os
import sys

from tests.setup_support import finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.gamedata import INNATE_DAOWEN, learnable_daowen_pool, learnability_error
from engine.models import DaoWen, DaoWenInstance, Entity, Relic, StatusEffect


def _new_engine(db_suffix: str) -> GameEngine:
    engine = GameEngine(db_path=f"data/test_escape_dd_{db_suffix}.db", rng_seed=7)
    engine.execute_action("setup_attributes",
                          {"blood_points": 11, "speed_points": 8, "mana_points": 6})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})
    engine.execute_action("choose_discovered_relic",
                          {"relic_name": setup["result"]["relic_choices"][0]})
    engine.state.relics.clear()   # 保留列表身份，让死者之页绑定同步看到空遗物栏
    _restore_innate(engine)
    return engine


def _restore_innate(engine: GameEngine):
    """测试夹具会清空玩家道纹（只留发现的1种）；先天道纹按构造不变量补回。"""
    player = engine.state.player
    for name in INNATE_DAOWEN:
        if name not in player.dao_wen:
            player.dao_wen[name] = DaoWenInstance(
                DaoWen(name=name, formula=f"{name}X", cost_type="",
                       cost_formula="", effect_formula=""), x_free=True)


def _grant(engine: GameEngine, names):
    for n in names:
        engine.state.player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _start_with_enemy(engine: GameEngine, enemy: Entity):
    engine.execute_action("battle_start", {"relic_choices": {}})
    engine.state.enemies.clear()
    engine.state.enemies.append(enemy)
    engine.execute_action("round_start", {})


# ==================== 逃离（先天道纹） ====================

def _escape(engine, x=1, target_ref="player:0"):
    return engine.execute_action("use_daowen",
                                 {"daowen_name": "逃离", "x": x, "target_ref": target_ref})


def test_escape_daowen_reaches_threshold_and_forces_departure():
    """正常：层数达到门槛（怪法限=玩家+3 → 门槛3）时立刻脱离；敌方清空、阶段回战前。"""
    engine = _new_engine("ok")
    player = engine.state.player
    enemy = Entity(name="拦路怪", entity_type="怪物",
                   blood_limit=100, current_hp=100)
    _start_with_enemy(engine, enemy)
    enemy.mana_limit = player.mana_limit + 3            # 门槛 3
    mana_before = player.current_mana

    r = _escape(engine, x=3)
    assert r["success"], r
    assert player.current_mana == mana_before - 3       # 支付法力X
    assert player.actions_used_this_round == 1          # 与其它道纹同口径：1 次出手
    effect = next(e for e in r["execution"]["effects"] if e["type"] == "escape_layers")
    assert effect["threshold"] == 3 and effect["layers_total"] == 3 and effect["escaped"]
    assert engine.state.enemies == []
    assert engine.state.phase == "pre_battle"
    assert player.escape_layers == 0                    # 脱离后层数清零


def test_escape_threshold_is_zero_when_player_mana_limit_is_not_lower():
    """边界：差值为零或负数 → 门槛 0，任意正的X立刻脱离。"""
    engine = _new_engine("floor1")
    player = engine.state.player
    enemy = Entity(name="慢怪", entity_type="怪物", blood_limit=100, current_hp=100)
    _start_with_enemy(engine, enemy)
    enemy.mana_limit = player.mana_limit                # 差 0
    r = _escape(engine, x=1)
    assert r["success"], r
    effect = next(e for e in r["execution"]["effects"] if e["type"] == "escape_layers")
    assert effect["threshold"] == 0 and effect["escaped"]
    assert engine.state.phase == "pre_battle"


def test_escape_uses_highest_enemy_mana_limit_and_keeps_layers_until_threshold():
    """边界：多怪取最高法限；不足门槛时层数保留累计，下次发动可叠加脱离。"""
    engine = _new_engine("multi")
    player = engine.state.player
    slow = Entity(name="慢怪", entity_type="怪物", blood_limit=100, current_hp=100)
    fast = Entity(name="快怪", entity_type="怪物", blood_limit=100, current_hp=100)
    _start_with_enemy(engine, slow)
    engine.state.enemies.append(fast)
    player.mana_limit = 10                              # 先定自身法限，再算门槛
    player.current_mana = 10                            # 法力要够两次发动（2 + 3）
    slow.mana_limit = 2
    fast.mana_limit = player.mana_limit + 5             # 最高者定门槛：5

    r = _escape(engine, x=2)
    assert r["success"], r
    assert player.escape_layers == 2                    # 未达门槛：保留
    assert engine.state.phase == "in_combat" and engine.state.enemies

    engine.state.duel_turn = "player_side"              # 交替出手：交回优先权再发动
    player.actions_used_this_round = 0                  # 新的一回合
    r2 = _escape(engine, x=3)                           # 2+3=5 ≥ 5 → 脱离
    assert r2["success"], r2
    assert engine.state.phase == "pre_battle"
    assert player.escape_layers == 0


def test_enemy_side_escape_only_removes_that_unit():
    """边界：逃离打在**敌方**身上，脱离的只有那一个单位，不是整场战斗。

    2026-12-07 裁定：逃离是人人持有的先天道纹，怪物也会用。它一旦「达成」就把
    整场战斗清空，等于一只怪逃走玩家就脱战——所以敌方一侧达成的语义必须是
    「该单位离场」（统一【离场】，不视为击杀、不给碎片），战斗继续。
    """
    engine = _new_engine("enemy_side")
    player = engine.state.player
    enemy = Entity(name="胆小的怪", entity_type="怪物", blood_limit=100, current_hp=100)
    _start_with_enemy(engine, enemy)
    player.mana_limit = 10
    player.current_mana = 10
    enemy.mana_limit = 2                                # 门槛 = 玩家法限10 − 2 = 8

    r = _escape(engine, x=8, target_ref="enemy:0")
    assert r["success"], r
    effect = next(e for e in r["execution"]["effects"] if e["type"] == "escape_layers")
    assert effect["threshold"] == 8 and effect["escaped"]
    assert effect.get("departed") is True
    assert engine.state.phase == "in_combat", "敌方逃脱不得结束玩家的战斗"
    assert enemy.is_departed and enemy.removed_without_kill
    assert not enemy.is_alive
    assert enemy.escape_layers == 0
    # 离场不是击杀：引擎的离场标记就是判据（碎片与胜利判定都读它）。
    assert enemy.departure_reason == "逃离"


def test_shelter_blocks_enemy_escape_selection():
    """庇护免疫敌方选中目标后的效果：敌方不能用逃离移走受庇护者。"""
    engine = _new_engine("shelter_escape")
    player = engine.state.player
    enemy = Entity(name="试图逃跑的怪", entity_type="怪物",
                   blood_limit=100, current_hp=100)
    _start_with_enemy(engine, enemy)
    player.mana_limit = 10
    player.current_mana = 10
    enemy.mana_limit = 2
    enemy.current_mana = 2
    player.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    enemy.dao_wen["逃离"] = DaoWenInstance(
        DaoWen(name="逃离", formula="逃离X", cost_type="", cost_formula="", effect_formula=""),
        x_free=True,
    )
    engine.state.duel_turn = "opponent_side"

    result = engine.execute_action("use_daowen", {
        "daowen_name": "逃离", "x": 1, "target_ref": "player:0",
        "actor_ref": "enemy:0",
    })
    assert result["success"], result
    assert engine.state.phase == "in_combat"
    assert player.escape_layers == 0
    assert player.is_alive
    assert sum(s.value for s in player.status_effects if s.name == "庇护") == 0
    blocked = next(e for e in result["execution"]["effects"] if e["type"] == "escape_layers")
    assert blocked["escaped"] is False
    assert blocked["layers_added"] == 0
    assert blocked["shelter"]["charges_left"] == 0


def test_escape_rejected_before_payment_by_buli_and_final_duel():
    """错误输入：【不离】/最终死斗下不能在支付前发动——不扣法力、不加层数。"""
    engine = _new_engine("buli")
    player = engine.state.player
    _start_with_enemy(engine, Entity(name="拦路怪", entity_type="怪物",
                                     blood_limit=100, current_hp=100))
    engine.state.relics.append(Relic(name="不离", effect=""))
    mana_before = player.current_mana
    r = _escape(engine, x=1)
    assert r["success"] is False and "不离" in r["error"]
    assert player.current_mana == mana_before and player.escape_layers == 0

    engine.state.relics = []
    engine.state.in_final_duel = True
    player.actions_used_this_round = 0
    engine.state.duel_turn = "player_side"
    r2 = _escape(engine, x=1)
    assert r2["success"] is False and "死斗" in r2["error"]
    assert player.current_mana == mana_before and player.escape_layers == 0
    engine.state.in_final_duel = False


def test_escape_undeploys_employees_and_resets_retreat_marks():
    """正常：脱战沿用原买路财清理口径——员工撤部署、撤退标记重置。"""
    engine = _new_engine("cleanup")
    player = engine.state.player
    _start_with_enemy(engine, Entity(name="拦路怪", entity_type="怪物",
                                     blood_limit=100, current_hp=100))
    emp = Entity(name="雇员甲", entity_type="员工", blood_limit=40, current_hp=40)
    emp.is_deployed = True
    emp.deployed_at_round = 2
    emp.has_retreated = True
    engine.state.employees.append(emp)

    r = _escape(engine, x=1)                        # 门槛 0：立刻脱离
    assert r["success"], r
    assert emp.is_deployed is False and emp.deployed_at_round == 0
    assert emp.has_retreated is False


# ==================== 典当 ====================

def test_diandang_x2_forgets_4_and_pends_2_groups_with_capacity_gate():
    """正常+边界：典当X=2 失忆4种、pending 两组；承载满时拒收不消费，腾额后可重试。"""
    engine = _new_engine("dd2")
    player = engine.state.player
    # 现行承载按死者之页计算，与血限无关；用2页小预算构造满载边界。
    player.death_page_count = 2
    assert player.daowen_capacity == 2
    # 承载按死者之页只算后天道纹（先天不占页）：杀伐+典当+再生+束缚+迟滞 = 5。
    _grant(engine, ["典当", "再生", "束缚", "迟滞"])
    assert len(player.acquired_daowen) == 5
    m = Entity(name="靶怪", entity_type="怪物", blood_limit=100, current_hp=100)
    engine.state.enemies.append(m)
    engine.state.phase = "in_combat"

    # 失忆2X 必须由调用方显式指定要永久销毁的 4 种道纹。
    r = engine.execute_action("use_daowen", {
        "daowen_name": "典当", "x": 2,
        "forget_daowen": ["杀伐", "再生", "束缚", "迟滞"]})
    assert r["success"], r
    assert set(player.dao_wen) == set(INNATE_DAOWEN) | {"典当"}, (
        "只保留未被指定的典当，其余4种全部永久销毁")
    queue = engine.state.pending_diandang_discoveries
    assert len(queue) == 2

    # 第一组领取成功（1→2种，未超承载）
    first = queue[0][0]
    r2 = engine.execute_action("choose_diandang_daowen", {"daowen_name": first})
    assert r2["success"], r2
    assert first in player.dao_wen
    assert len(engine.state.pending_diandang_discoveries) == 1

    # 第二组：承载已满 → 拒收且本组保留
    # 取本组里仍然可学的一员（池子随道纹增减而变，不能假定固定下标就是合法项）
    second = next(n for n in engine.state.pending_diandang_discoveries[0]
                  if n not in player.dao_wen)
    r3 = engine.execute_action("choose_diandang_daowen", {"daowen_name": second})
    assert r3["success"] is False
    assert "承载" in r3["error"]
    assert len(engine.state.pending_diandang_discoveries) == 1

    # 增加一张死者之页腾出额度后重试成功。
    player.death_page_count = 3
    r4 = engine.execute_action("choose_diandang_daowen", {"daowen_name": second})
    assert r4["success"], r4
    assert second in player.dao_wen
    assert engine.state.pending_diandang_discoveries == []


def test_diandang_discovery_pool_matches_learnability():
    """发现池严格等于局外【学习】口径：候选一律可学、已持有/异副本专属不出池。"""
    engine = _new_engine("pool")
    player = engine.state.player
    _grant(engine, ["典当", "再生"])
    engine.state.phase = "in_combat"
    r = engine.execute_action("use_daowen", {
        "daowen_name": "典当", "x": 1, "forget_daowen": ["杀伐", "再生"]})
    assert r["success"], r
    group = engine.state.pending_diandang_discoveries[0]
    assert 1 <= len(group) <= 3
    owned = set(player.dao_wen)
    known = DaoWenEngine.list_all()
    pool = set(learnable_daowen_pool(owned=owned, region=engine.state.current_region,
                                    known=known))
    for name in group:
        assert name not in owned, f"{name} 已持有，不应出池"
        assert name in pool, f"{name} 不在学习口径池内"
        assert learnability_error(name, owned=owned, region=engine.state.current_region,
                                  known=known) is None


def test_diandang_stale_group_discarded_without_consuming():
    """边界：整组候选在领取前已全部获得 → 本组作废（成功返回，不报错不卡死）。"""
    engine = _new_engine("stale")
    player = engine.state.player
    _grant(engine, ["典当", "再生"])
    engine.state.phase = "in_combat"
    r = engine.execute_action("use_daowen", {
        "daowen_name": "典当", "x": 1, "forget_daowen": ["杀伐", "再生"]})
    assert r["success"], r
    group = list(engine.state.pending_diandang_discoveries[0])
    # 模拟发现之后通过其他途径获得全部候选
    for n in group:
        player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    r2 = engine.execute_action("choose_diandang_daowen", {"daowen_name": group[0]})
    assert r2["success"], r2
    assert r2["result"]["discarded_group"] == group
    assert engine.state.pending_diandang_discoveries == []


def test_diandang_reject_wrong_choice_lists_valid():
    """错误输入：所选不在本组 → 报错并给出合法候选，不消费本组。"""
    engine = _new_engine("wrong")
    _grant(engine, ["典当", "再生"])
    engine.state.phase = "in_combat"
    r = engine.execute_action("use_daowen", {
        "daowen_name": "典当", "x": 1, "forget_daowen": ["杀伐", "再生"]})
    assert r["success"], r
    group = list(engine.state.pending_diandang_discoveries[0])
    # 【典当】自身已持有，永不出池 → 必不在组
    assert "典当" not in group
    r2 = engine.execute_action("choose_diandang_daowen", {"daowen_name": "典当"})
    assert r2["success"] is False
    assert r2.get("choices") == group
    assert len(engine.state.pending_diandang_discoveries) == 1
