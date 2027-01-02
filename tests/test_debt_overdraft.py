# 层级：规则层
"""
import math

怪物属性点代价透支成负债 + 动态还债阈值10+历史最高属性点余额 的回归锚点。

背景：引擎曾对所有属性点类代价做余额门禁——怪物属性点守恒≥0，【还债】
（规则正文：余额达到 -(10+本局历史最高属性点余额) 时触发）在 20万+ 局实跑中零触发。
修复：仅怪物侧，真属性点轨道余额不足时不再拒绝发动，attribute_points 扣成负数（负债）。
玩家/朋友/员工/api 侧仍维持"余额不足拒绝发动"。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import derivatives as derivative_rules
from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine
from engine.models import DaoWen, DaoWenInstance, Entity, GameState, Relic, debt_limit_of


def _make_combat(monster: Entity) -> CombatEngine:
    state = GameState()
    state.current_region = "罪孽都市"
    state.player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60)
    state.enemies.append(monster)
    return CombatEngine(state, DiceEngine())


def _haoduo_monster(x: int = 1, attribute_points: int = 0, fake: int = 0) -> Entity:
    m = Entity(name="刷卡怪", entity_type="怪物", blood_limit=100, current_hp=100,
                 attribute_points=attribute_points, fake_attribute_points=fake)
    m.dao_wen["豪夺"] = DaoWenInstance(DaoWen(
        name="豪夺", formula="豪夺X", cost_type="代价",
        cost_formula="5X属性点", effect_formula=""), x_value=x)
    return m


def _activate_haoduo(combat, monster):
    return combat._resolve_monster_daowen_choice(
        monster,
        {"name": "豪夺", "target_ref": "player:0",  },
        {"player:0": combat.state.player}, set(), {})


def test_haoduo_is_refused_when_caster_cannot_pay_attribute_points():
    """豪夺是「支付5X属性点去夺遗物」，不是抢属性点：自己付不起就是发不动。

    支付[属性点]的额度＝真属性点＋假属性点（先扣假属性点）。
    所以"付不起"只在这种情况成立——两池合计仍不足。
    负债只由目标侧的失去属性点产生，施法者自己的属性点代价不能透支。
    """
    combat = _make_combat(_haoduo_monster(x=1, attribute_points=0, fake=0))
    monster = combat.state.enemies[0]
    combat.state.relics.append(Relic(name="防弹插板", effect="伤害减半"))
    result = _activate_haoduo(combat, monster)
    assert result.get("daowen_skipped") == "豪夺" and result.get("reason") == "无法支付代价", result
    assert monster.attribute_points == 0 and monster.fake_attribute_points == 0, "付不起时两个池子都不许动"
    assert [r.name for r in combat.state.relics] == ["防弹插板"], "发不动时不得转移遗物"


def test_haoduo_is_skipped_without_stealable_relic():
    """2026-11-01：没有可夺遗物 → 不付5X属性点、不空放（跳过而非扣费后无事发生）。"""
    combat = _make_combat(_haoduo_monster(x=1, attribute_points=100, fake=0))
    monster = combat.state.enemies[0]
    result = _activate_haoduo(combat, monster)
    assert result.get("daowen_skipped") == "豪夺", result
    assert "遗物" in result.get("reason", "")
    assert monster.attribute_points == 100 and monster.fake_attribute_points == 0


def test_fake_attribute_points_pay_a_real_attribute_point_cost_fake_first():
    """假属性点是真属性点代价的合法支付来源，且优先被扣。

    真属性点3＋假属性点100、代价5 → 假属性点扣5，真属性点分文不动。
    """
    combat = _make_combat(_haoduo_monster(x=1, attribute_points=3, fake=100))
    monster = combat.state.enemies[0]
    combat.state.relics.append(Relic(name="防弹插板", effect="伤害减半"))
    result = _activate_haoduo(combat, monster)
    assert result.get("daowen_activated") == "豪夺", result
    assert monster.fake_attribute_points == 95 and monster.attribute_points == 3, "应先扣假属性点，真属性点不动"
    assert all(r.get("type") != "debt_bind" for r in combat.settle_victory_paths())


def test_buymai_shard_channel_has_no_fake_shard_twin():
    """假属性点途径取消，属性点只留【买命】一条（属性点1X）。

    旧实现里【碎伐】（只认真属性点）与【伪伐】（只认假属性点）是两条通道；现在只有
    【买命】一条，走通用【属性点】口径：额度＝真＋假、先扣假、真属性点补足。
    """
    spec = derivative_rules.spec_of("买命")
    assert spec.cost_kind == "属性点" and spec.rate == 1
    assert "伪伐" not in DaoWenEngine.list_all() and "碎伐" not in DaoWenEngine.list_all()
    assert DaoWenEngine.list_all().count("买命") == 1


def test_buymai_can_borrow_from_fake_attribute_points():
    """【买命】属性点X：额度＝真+假；真属性点为0、假属性点100 时先扣假属性点。"""
    combat = _make_combat(_haoduo_monster(attribute_points=0, fake=100))
    monster = combat.state.enemies[0]
    calc = DaoWenEngine.resolve("买命", 5, target=combat.state.player)
    combat.apply_daowen_effect("买命", calc, monster, combat.state.player)
    assert monster.fake_attribute_points == 95 and monster.attribute_points == 0, \
        f"应先扣假属性点，实 真{monster.attribute_points}／假{monster.fake_attribute_points}"


# ============ 玩家负债期的局外 0 费行动（2026-08-23 死锁修复） ============

import math

from engine.api import GameEngine
from tests.setup_support import finish_initial_daowen


def _debt_engine(tmp_path, debt: int = -25) -> GameEngine:
    """构造：完整开局 + pre_battle 阶段 + 玩家负债（裁定D逼真负债场景）。

    冒烟批实测（2026-08-23，当时【逼债】还在）：罪孽都市逼债寄存把玩家 attribute_points
    打到 -15/-76 后，局外所有 0费行动被 'attribute_points < cost' 误拒（-76 < 0），
    pre_battle 精力耗尽不了=死锁。【逼债】已于 2026-10-13 删除，本用例的负债改由
    豪夺透支构造（见上），口径不变。
    裁定D口径：负债冻结的是属性点**支出**(cost>0)，0费行动不属于支出。
    """
    e = GameEngine(
        db_path=str(tmp_path / "d.db"),
        save_dir=str(tmp_path / "saves"),
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "death.md"),
        rng_seed=20260823,
    )
    assert e.execute_action("setup_attributes", {
        "name": "测试", "blood_points": 11,  "mana_points": 6})["success"]
    assert finish_initial_daowen(e)["success"]
    assert e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})["success"]
    assert e.execute_action("setup_choose_region", {"region": "罪孽都市"})["success"]
    e.state.attribute_points = debt
    e.state.phase = "pre_battle"
    return e


def test_debt_zero_cost_world_action_allowed(tmp_path):
    """2026-12-21 修行已删：负债下 0费局外行动仍可执行，正费档仍被冻结。"""
    e = _debt_engine(tmp_path)
    e.state.player.current_hp = 30
    heal = math.ceil(e.state.player.blood_limit * 0.2)
    ok = e.execute_action("pre_battle_action", {
        "sub_action": "休整", "tier": 1,
        "heal_allocations": [{"target_ref": "player:0", "amount": heal}]})
    assert ok["success"], ok
    blocked = e.execute_action("pre_battle_action", {
        "sub_action": "学习", "tier": 2, "names": ["聚能", "召唤"]})
    # 2026-12-24：学习已删除，负债下也以未知行动拒绝（同样不扣属性点）。
    assert not blocked["success"] and "未知局外行动" in blocked["error"]
    assert e.state.attribute_points == -25, "被拒的正费行动不得扣属性点"


def test_debt_zero_cost_xiuzheng_and_world_entry_allowed(tmp_path):
    """负债下 0费休整可执行；开放世界初始化不依赖局外精力资源。"""
    e = _debt_engine(tmp_path)
    e.state.player.current_hp = 30
    amt1 = math.ceil(e.state.player.blood_limit * 0.2)
    ok = e.execute_action("pre_battle_action", {
        "sub_action": "休整", "tier": 1,
        "heal_allocations": [{"target_ref": "player:0", "amount": amt1}]})
    assert ok["success"], ok

    initialized = e.execute_action("world_initialize", {"width": 7, "height": 7})
    assert initialized["success"], initialized
    assert e.state.world_state["clock"]["turn"] == 0

    before = e.state.attribute_points
    legacy = e.execute_action("pre_battle_action", {"sub_action": "探索", "tier": 1})
    assert not legacy["success"] and "开放世界已删除独立探索行动" in legacy["error"]
    assert e.state.attribute_points == before


def test_debt_zero_cost_learn_and_repair_allowed(tmp_path):
    """负债下：学习已删除（未知行动拒绝、不扣点）；0费改造(tier2) 仍可执行。"""
    e = _debt_engine(tmp_path)
    ap_before = e.state.attribute_points
    ok = e.execute_action("pre_battle_action", {
        "sub_action": "学习", "tier": 1, "names": ["聚能"]})
    assert not ok["success"] and "未知局外行动" in ok["error"], ok
    assert e.state.attribute_points == ap_before
    from engine.models import Consumable
    e.state.current_region = "扭曲都市"   # 改造是扭曲都市专属行动
    e.state.consumables.append(Consumable(
        name="绷带", effect="", max_uses=3, current_uses=1))
    e.state.consumables.append(Consumable(
        name="止血粉", effect="", max_uses=2, current_uses=1))
    ok2 = e.execute_action("pre_battle_action", {
        "sub_action": "改造", "tier": 2, "names": ["绷带", "止血粉"], "target": "绷带"})
    assert ok2["success"], ok2


def test_removed_sha_qi_choice_cannot_spend_attribute_points(tmp_path):
    """旧 choose_sha_qi 端点已删除，不能再绕过新流程扣属性点。"""
    e = _debt_engine(tmp_path, debt=30)
    e.state.pending_sha_qi_choices = ["冥煞"]  # 仅为旧存档兼容字段，不再授权该行动
    held = next(iter(e.state.player.dao_wen))
    before = e.state.attribute_points
    result = e.execute_action("choose_sha_qi", {"sha_qi": "冥煞", "daowen_name": held})
    assert result["success"] is False
    assert e.state.attribute_points == before, "已删除的旧端点不得扣属性点"


def test_event_option_zero_cost_not_blocked_by_debt(tmp_path):
    """事件选项 0 属性点选项不被负债误拒（events.py 与 api 局外行动同口径修复）。

    未修复前：'失去0属性点'/无属性点文本的选项在 attribute_points<0 时被
    `attribute_point_cost > attribute_points`(0 > -1) 误拒；负债玩家遇全收费事件（库中不存在，
    已枚举36事件复核）之外的任何事件都可能拒不出去——待结算事件门禁一切
    其它行动（api.py:742）= pre_battle 死锁。冒烟配对：修复前 event/死锁
    各1局，修复后复扫0。"""
    from engine.events import resolve_option_effect
    e = _debt_engine(tmp_path, debt=-1)
    ok = resolve_option_effect("离开，离开此地", e, "通用事件", {})
    assert not ok.get("error"), ok
    # 正属性点选项负债仍拒（支出冻结语义不变）
    blocked = resolve_option_effect("失去10属性点，获得力量", e, "通用事件", {})
    assert "属性点不足10点" in str(blocked.get("error")), blocked  # B1：未提交逐点选择时的新错误口径
    assert e.state.attribute_points == -1, "被拒选项不得扣属性点"


# ============ 第2批§6：全角色同口径负债上限 ⌈血限÷6+法限×2⌉ ============

def test_s6_debt_limit_formula():
    """公式：血限30/法限10 → ⌈5+20⌉=25；血限31 → 26；双零面板 → 0。"""
    assert debt_limit_of(Entity("A", "轮回者", blood_limit=30, mana_limit=10)) == 25
    assert debt_limit_of(Entity("B", "怪物", blood_limit=31, mana_limit=10)) == 26
    assert debt_limit_of(Entity("C", "造物", blood_limit=0, mana_limit=0)) == 0


def test_s6_debt_limit_unlimited_status():
    """无限血限状态下上限无穷。"""
    from engine.models import StatusEffect
    e = Entity("D", "怪物", blood_limit=10, mana_limit=1)
    e.status_effects.append(StatusEffect("无限血限", 1, 1, "test"))
    assert math.isinf(debt_limit_of(e))


def _s6_combat():
    state = GameState()
    player = Entity("P", "轮回者", blood_limit=30, current_hp=30, mana_limit=10, current_mana=10)
    state.player = player
    return CombatEngine(state, DiceEngine()), state, player


def test_s6_player_balance_at_limit_survives_below_limit_dies():
    """25 点验收（玩家）：上限25 时余额-25 存活、-26 被还债吞噬死亡。"""
    combat, state, player = _s6_combat()
    state.attribute_points = -25  # 恰等于上限不触发
    results = combat.settle_victory_paths()
    assert player.is_alive and player.departure_reason == ""
    assert not any(r.get("type") == "debt_death" for r in results)
    state.attribute_points = -26
    results = combat.settle_victory_paths()
    assert not player.is_alive and player.current_hp == 0
    assert player.departure_reason == "还债"
    assert any(r.get("type") == "debt_death" and r.get("entity") == "P"
               and r.get("threshold") == 25 for r in results)


def test_s6_friend_at_limit_survives_below_limit_dies():
    """25 点验收（朋友，同口径）：-25 存活、-26 死亡离场。"""
    combat, state, player = _s6_combat()
    ally = Entity("欠债朋友", "朋友", blood_limit=30, current_hp=30, mana_limit=10,
                  attribute_points=-25)
    state.friends.append(ally)
    combat.settle_victory_paths()
    assert ally.is_alive and ally.departure_reason == ""
    ally.attribute_points = -26
    results = combat.settle_victory_paths()
    assert not ally.is_alive and ally.departure_reason == "还债"
    assert any(r.get("type") == "debt_death" and r.get("entity") == "欠债朋友" for r in results)


def test_s6_monster_at_limit_untouched_below_limit_binds():
    """怪物同上限：-25 不变；-26 触发还债绑定（转员工债务轨道）。"""
    combat, state, player = _s6_combat()
    m = Entity("欠债怪", "怪物", blood_limit=30, current_hp=30, mana_limit=10,
               attribute_points=-25)
    state.enemies.append(m)
    combat.settle_victory_paths()
    assert m.is_alive and m.entity_type == "怪物" and not m.is_debt_bound
    m.attribute_points = -26
    results = combat.settle_victory_paths()
    assert m.is_debt_bound and m.entity_type == "员工" and m in state.employees
    assert any(r.get("type") == "debt_bind" for r in results)


def test_s6_cap_follows_current_panel():
    """上限随当前面板变化：血限36/法限10 上限26，余额-26 恰等上限不触发。"""
    combat, state, player = _s6_combat()
    ally = Entity("面板朋友", "朋友", blood_limit=36, current_hp=36, mana_limit=10,
                  attribute_points=-26)
    state.friends.append(ally)
    combat.settle_victory_paths()
    assert ally.is_alive and ally.departure_reason == ""


def test_s6_gain_while_negative_repays_debt_first():
    """负余额获得先还债：-10+15 → +5（可支付量5）；-10+5 → -5（可支付量仍0）。"""
    combat, state, player = _s6_combat()
    state.attribute_points = -10
    state.attribute_points += 15  # 与引擎各增益路径一致的直加口径
    assert state.attribute_points == 5
    assert combat._attribute_points_of(player) == 5
    state.attribute_points = -10
    state.attribute_points += 5
    assert state.attribute_points == -5
    assert combat._attribute_points_of(player) == 0, "仍在负债：真属性点不产生可支付量"
