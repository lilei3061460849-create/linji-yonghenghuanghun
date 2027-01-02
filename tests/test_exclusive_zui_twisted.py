# 层级：规则层
"""
罪孽都市（点金/典当/豪夺/假钞）与扭曲都市现行机制，以及逆命筹和退役道纹护栏。原道纹【赌命】已改为遗物【灾厄轮盘】，专项见 test_zui_ledger_migration。
2026-10-13：【逼债】删除，【典当】顶替其闭环格。
- 正常：按《副本/罪孽都市.md》《副本/扭曲都市.md》定义结算
- 边界：属性点不足/无遗物/无属性点/反噬致死/退化归零等
- 错误：假属性点不足/属性点不足被拒绝
"""
import os
import sys
import pytest

from tests.setup_support import finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Consumable, Entity, DaoWen, DaoWenInstance, Relic, StatusEffect
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.daowen import DaoWenEngine
from engine.models import GameState
from tests.attack_support import deal_damage
from tests.monster_phase_support import resolve_monster_phase


def _setup(region="罪孽都市", mana=100, speed_limit=99):
    engine = GameEngine(rng_seed=42)
    engine.execute_action("setup_attributes", {"blood_points": 11,  "mana_points": 8})
    finish_initial_daowen(engine)
    engine.state.current_region = region
    engine.state.phase = "in_combat"
    player = engine.state.player
    player.current_mana = mana
  # 默认面板攻击力1，测试固定为5以便断言伤害
    engine.state.phase = "in_combat"
    # 2026-10-13：遗物池删2件后同一种子开局遗物漂移（血誓戒→万钧印，万钧印改向攻击
    # 会干扰普攻/反噬断言）；本文件无用例依赖开局随机遗物，统一清空以钉死环境。
    engine.state.relics = []
    return engine


def _grant(engine, names):
    for n in names:
        engine.state.player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _add_monster(engine, name="靶怪", hp=100, atk=5, attribute_points=0, **kw):
    m = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
                 **kw)
    m.attribute_points = attribute_points
    engine.state.enemies.append(m)
    return m


def _forget_names(engine, count, keep="典当"):
    """测试侧的显式失忆选择：由调用方给出要永久销毁的道纹名（引擎不再代选）。"""
    player = engine.state.player
    return [n for n in player.dao_wen if n != keep][:count]


def _apply_monster_daowen(engine, caster, name, x, target=None, forget_daowen=None):
    target = target or caster
    calc = DaoWenEngine.resolve(name, x, target=target, caster=caster)
    if forget_daowen is not None:
        # 失忆代价：与玩家侧同一提交契约，由提交方显式给出要失去的道纹。
        calc["forget_daowen_names"] = engine.combat.resolve_forget_daowen(
            caster, name, int(calc.get("forget_daowen") or 0), forget_daowen)
    return engine.combat.apply_daowen_effect(name, calc, caster, target)


# ==================== 失忆（2026-09-28 由【点金】改名改值；前身【洗劫】已废弃）====================
# 道纹【失忆】：消耗8X法力 → 直接获得80X真属性点，与伤害彻底脱钩。
# 旧"血限扣减/印记/清算联动"本版本不存在；状态【洗劫】及其"造成伤害时夺取等量属性点"
# 机制**保留**，但已不由道纹发放，只剩【帮派令】在[战始]发放。


# 【点金】才是要的道纹（代价：失忆X；获得80X属性点），
# 2026-09-28 那次「改名为失忆 + 改成消耗8X法力」的裁定作废。原用例
# `test_normal_shiyi_converts_mana_to_attribute_points` 钉的是作废口径，与
# `tests/test_dianjin_cost.py::test_dianjin_pays_amnesia_not_mana_and_gains_attribute_points`
# 互斥，故删除；现役口径由后者与 `test_boundary_shiyi_insufficient_mana_rejected` 覆盖。



def test_boundary_shiyi_insufficient_mana_rejected():
    """边界：法力不够付 8X 时应当被拒绝，而不是半结算。"""
    engine = _setup(mana=15); _grant(engine, ["失忆"])  # 失忆X=2 需 8X=16，15 点不够
    player = engine.state.player
    _add_monster(engine, attribute_points=20)
    shard0 = engine.state.attribute_points
    r = engine.execute_action("use_daowen", {"daowen_name": "失忆", "x": 2, "target": None})
    assert r["success"] is False
    assert engine.state.attribute_points == shard0 and player.current_mana == 15


# 2026-09-28：【点金】已正式改名为【失忆】，旧名不再接受（避免出现双注册与
# diff_project_daowen 报警）。如果需要旧存档兼容，可在 use_daowen 层做 alias。
def test_legacy_dianjin_name_rejected():
    engine = _setup(); _grant(engine, ["失忆"])
    m = _add_monster(engine, attribute_points=20)
    r = engine.execute_action("use_daowen", {"daowen_name": "点金", "x": 1, "target": m.name})
    assert r["success"] is False, "旧名【点金】已废弃，必须用新名【失忆】"


def test_xijie_status_still_steals_attribute_points_on_damage():
    """状态【洗劫】机制保留：直接挂状态（帮派令口径）后，造成伤害仍夺等量属性点。"""
    # 攻力=当前法力（2026-09-10），所以把法力压到 5 才能得到可断言的每手 5 点伤害
    engine = _setup(mana=5)
    player = engine.state.player
    player.add_status(StatusEffect(name="洗劫", value=2, remaining_rounds=2, source=player.name))
    m = _add_monster(engine, attribute_points=20)
    res = deal_damage(engine.combat, player, m, 5)
    assert res["damage_dealt"] == 5
    assert m.attribute_points == 15, f"应夺5属性点，实{m.attribute_points}"
    assert engine.state.attribute_points == 26 + 5  # 25-11-8+20 起始并入


def test_boundary_xijie_status_no_attribute_points_no_steal():
    engine = _setup(mana=5)   # 同上：法力即攻力
    player = engine.state.player
    player.add_status(StatusEffect(name="洗劫", value=1, remaining_rounds=2, source=player.name))
    m = _add_monster(engine, attribute_points=0)
    res = deal_damage(engine.combat, player, m, 5)
    assert res["damage_dealt"] == 5
    assert m.attribute_points == 0 and engine.state.attribute_points == 26  # 无属性点则夺取无效


def test_monster_xijie_steals_player_attribute_points_fake_first():
    engine = _setup()
    player = engine.state.player
    engine.state.fake_attribute_points = 10
    m = _add_monster(engine, attribute_points=0)
    m.add_status(StatusEffect(name="洗劫", value=1, remaining_rounds=2, source=m.name))
    res = deal_damage(engine.combat, m, player, 5)
    assert res["damage_dealt"] == 5
    assert engine.state.fake_attribute_points == 5, "玩家被洗劫应先扣假属性点"  # 10-5
    assert engine.state.attribute_points == 26


# ==================== 典当（2026-10-13 顶替【逼债】的闭环格）====================

def test_normal_diandang_forgets_2x_and_pends_discovery():
    engine = _setup(); _grant(engine, ["典当", "杀伐", "篡改"])
    player = engine.state.player
    m = _add_monster(engine, attribute_points=10)
    r = engine.execute_action("use_daowen", {
        "daowen_name": "典当", "x": 1, "target": m.name,
        "forget_daowen": ["杀伐", "篡改"]})
    assert r["success"], r
    # 代价失忆2：只销毁调用方显式点名的两种（这里是杀伐、篡改），典当自身保留
    assert "杀伐" not in player.dao_wen and "篡改" not in player.dao_wen
    assert "典当" in player.dao_wen
    # 发现获得1种：pending 一组3选1（学习口径：已持有/异副本专属不出池）
    queue = engine.state.pending_diandang_discoveries
    assert len(queue) == 1 and 1 <= len(queue[0]) <= 3
    assert "典当" not in queue[0]
    pick = queue[0][0]
    r2 = engine.execute_action("choose_diandang_daowen", {"daowen_name": pick})
    assert r2["success"], r2
    assert pick in player.dao_wen
    assert engine.state.pending_diandang_discoveries == []


def test_boundary_diandang_rejected_when_less_than_2x_owned():
    """DM口径：失忆2X付不起（持有<2X）→ 发动前拒绝，不忘不给。"""
    engine = _setup()
    player = engine.state.player
    player.dao_wen = {}
    _grant(engine, ["典当"])
    m = _add_monster(engine)
    r = engine.execute_action("use_daowen", {"daowen_name": "典当", "x": 1, "target": m.name})
    assert r["success"] is False
    assert "失忆2无法支付" in r["error"]
    assert list(player.dao_wen) == ["典当"]
    assert engine.state.pending_diandang_discoveries == []


def test_monster_diandang_grants_instantly_without_pending():
    """怪物发动【典当】（借用/面板）：没有发现界面，即时随机授予，不进 pending。

    失忆代价与玩家同一契约：要失去哪 2 种道纹由提交方显式给出（2026-11-30 裁定 A），
    引擎不再按持有顺序代选。
    """
    engine = _setup()
    m = _add_monster(engine, attribute_points=0)
    m.dao_wen = {}
    from engine.models import DaoWen as _D, DaoWenInstance as _I
    for n in ("典当", "全力"):
        m.dao_wen[n] = _I(_D(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    out = _apply_monster_daowen(engine, m, "典当", 1, engine.state.player,
                                forget_daowen=["典当", "全力"])
    kinds = [e["type"] for e in out.get("effects", [])]
    assert "amnesia" in kinds and "diandang_granted" in kinds
    assert len(m.dao_wen) == 1, f"忘记2种、即时获得1种，实{m.dao_wen.keys()}"
    assert engine.state.pending_diandang_discoveries == []


def test_boundary_battle_end_clears_sealed_relics_without_qingsuan():
    """[战终]仍清封印遗物；已删除的清算不再产生或保留挂账。"""
    engine = _setup()
    player = engine.state.player
    m = _add_monster(engine, attribute_points=0)
    engine.state.sealed_relics = {"避风铃": 3}
    assert not hasattr(player, "_qingsuan")
    m.current_hp = 0
    m.is_alive = False
    engine.execute_action("battle_end")
    assert not hasattr(player, "_qingsuan")
    assert engine.state.sealed_relics == {}, "战终应清封印遗物"


# ==================== 豪夺（2026-09-28 由【抵扣】改名改制） ====================
# 旧【抵扣】=消耗3X法力封印遗物；新【豪夺】=消耗5X属性点夺取遗物持续X回合。

def test_normal_haoduo_steals_relic_for_x_rounds():
    engine = _setup(); _grant(engine, ["豪夺"])
    player = engine.state.player
    # 目标（敌人）持有1件遗物
    m = _add_monster(engine, attribute_points=0)
    m.relics = [Relic(name="防弹插板", effect="伤害减半"), Relic(name="其他", effect="x")]
    engine.state.attribute_points = 100
    attribute_points_before = engine.state.attribute_points
    r = engine.execute_action("use_daowen", {
        "daowen_name": "豪夺", "x": 2, "target": m.name,
        "relic_name": "防弹插板"})   # 多件可夺遗物 → 必须显式指定
    assert engine.state.attribute_points == attribute_points_before - 10, "消耗5X=10属性点"
    # 敌人失去防弹插板
    assert not any(r.name == "防弹插板" for r in m.relics)
    # 玩家持有防弹插板
    assert any(r.name == "防弹插板" for r in engine.state.relics), "豪夺成功后施法者应获得该遗物"
    assert "防弹插板" in engine.state.stolen_relics
    assert engine.state.stolen_relics["防弹插板"]["remaining"] == 2


def test_haoduo_without_stealable_relic_is_refused_before_payment():
    """没有可夺遗物必须在扣费前中止，不许吞掉 5X 属性点空放。"""
    engine = _setup(); _grant(engine, ["豪夺"])
    m = _add_monster(engine, attribute_points=0)
    m.relics = []
    engine.state.attribute_points = 100
    r = engine.execute_action("use_daowen", {"daowen_name": "豪夺", "x": 1, "target": m.name})
    assert r["success"] is False and "没有可夺取的遗物" in r["error"], r
    assert engine.state.attribute_points == 100, "发不动时不得扣属性点"
    assert engine.state.stolen_relics == {}
    assert engine.state.player.actions_used_this_round == 0


def test_legacy_dikou_name_rejected():
    """旧名【抵扣】已从注册表移除，use_daowen 不再受理该名字。"""
    engine = _setup(); _grant(engine, ["豪夺"])
    m = _add_monster(engine)
    m.relics = [Relic(name="回锋刀", effect="x")]
    engine.state.attribute_points = 100
    r = engine.execute_action("use_daowen", {"daowen_name": "抵扣", "x": 1, "target": m.name})
    assert r["success"] is False, "旧名【抵扣】已废弃，必须用新名【豪夺】"


# ==================== 清算（已删除，不保留替代效果） ====================

def test_qingsuan_daowen_is_retired_and_cannot_drain_shield():
    engine = _setup(); _grant(engine, ["清算"])  # 模拟旧存档残留
    m = _add_monster(engine, attribute_points=0)
    m.shield = 50
    r = engine.execute_action("use_daowen", {"daowen_name": "清算", "x": 2, "target": m.name})
    assert not r["success"]
    engine.combat.round_start()
    assert m.shield == 50
    assert "清算" not in DaoWenEngine._registry


# ==================== 逆命筹（原消灾转换的消耗品） ====================

def _give_nimingchou(engine, uses=1):
    item = Consumable(name="逆命筹", effect="下一次随机结算重投",
                      current_uses=uses, max_uses=1)
    engine.state.consumables.append(item)
    return item


def test_normal_nimingchou_rerolls_next_auto_roll():
    engine = _setup()
    item = _give_nimingchou(engine)
    engine.state.fake_attribute_points = 60
    r = engine.execute_action("use_relic", {"name": "逆命筹"})
    assert r["success"], r
    assert item.current_uses == 0
    assert engine.state.fake_attribute_points == 60, "消耗品只扣耐久，不沿用旧道纹属性点价格"
    assert engine.dice.rerolls_pending == 1
    roll = engine.dice.auto_roll("t", ["a", "b", "c"])
    assert roll["rerolled"] is True, "下一次自动随机应被重投"
    assert engine.dice.rerolls_pending == 0


def test_nimingchou_does_not_spend_real_attribute_points():
    engine = _setup()
    _give_nimingchou(engine)
    engine.state.attribute_points = 10
    engine.state.fake_attribute_points = 0
    r = engine.execute_action("use_relic", {"name": "逆命筹"})
    assert r["success"], r
    assert engine.state.attribute_points == 10
    assert engine.dice.rerolls_pending == 1


def test_nimingchou_out_of_combat_has_same_durability_cost():
    engine = _setup()
    item = _give_nimingchou(engine)
    engine.state.phase = "pre_battle"
    engine.state.attribute_points = 10
    r = engine.execute_action("use_relic", {"name": "逆命筹"})
    assert r["success"], r
    assert item.current_uses == 0
    assert engine.state.attribute_points == 10


def test_error_nimingchou_depleted_is_rejected_without_attribute_point_cost():
    engine = _setup()
    _give_nimingchou(engine, uses=0)
    engine.state.attribute_points = 4
    r = engine.execute_action("use_relic", {"name": "逆命筹"})
    assert not r["success"]
    assert engine.state.attribute_points == 4
    assert engine.dice.rerolls_pending == 0


# ==================== 假钞 ====================

def test_jiachao_formula_two_per_x():
    # §7 三条验收：1X→2、2X→4、5X→10 假属性点，支付恒为法力X
    from engine.daowen import DaoWenEngine as DaowenSystem
    for x, want in ((1, 2), (2, 4), (5, 10)):
        calc = DaowenSystem.calculate_jiachao(x)
        assert calc["fake_attribute_points"] == want
        assert calc["cost"] == x and "法力" in calc["summary"]


def test_normal_jiachao_gains_fake_attribute_points():
    engine = _setup(); _grant(engine, ["假钞"])
    r = engine.execute_action("use_daowen", {"daowen_name": "假钞", "x": 2})
    assert r["success"], r
    assert engine.state.fake_attribute_points == 4, "假钞2应获得4假属性点（§7：10X→2X）"
    assert engine.state.attribute_points == 26, "真属性点不受影响"


def test_boundary_jiachao_fake_lost_first():
    engine = _setup()
    engine.state.fake_attribute_points = 20
    engine.state.attribute_points = 10
    engine.state.lose_attribute_points(15)
    assert engine.state.fake_attribute_points == 5, "应优先扣假属性点"
    assert engine.state.attribute_points == 10


# ==================== 千荆甲（通用遗物；承接已删【爆裂】的反噬口径） ====================
# 【爆裂】道纹删除，反噬语义改由遗物【千荆甲】承接
# （受到攻击伤害前，攻击者失去等量生命）。原爆裂的持续X到期用例随道纹删除一并移除。

def test_normal_qianjingjia_reflects_before_damage():
    """正常：怪物攻击持【千荆甲】的玩家 → 攻击者先受等量伤害，攻击照常落地。"""
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    engine.state.relics.append(Relic(name="千荆甲", effect=""))
    m = _add_monster(engine, hp=100, atk=5)
    hp_before = player.current_hp
    res = deal_damage(engine.combat, m, player, 5)
    assert res["damage_dealt"] == 5
    assert m.current_hp == 100 - 5, f"攻击者应先失去等量生命，实差{100 - m.current_hp}"
    assert player.current_hp == hp_before - 5


def test_boundary_qianjingjia_attacker_dies_attack_cancelled():
    """边界：反噬使攻击者归零 → 第2批§2乙延迟命零，本次攻击伤害照常落地。"""
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    engine.state.relics.append(Relic(name="千荆甲", effect=""))
    hp_before = player.current_hp
    m = _add_monster(engine, hp=4, atk=5)     # 5 点反噬直接打死 4 血怪
    res = deal_damage(engine.combat, m, player, 5)
    assert m.current_hp == 0 and m.is_alive, "攻击者被反噬归零挂起（延迟命零）"
    assert res["damage_dealt"] == 5
    assert player.current_hp == hp_before - 5, "归零延迟期间伤害照常落地"


def test_qianjingjia_only_triggers_on_attack_damage():
    """边界：非攻击伤害（道纹直伤）不触发反噬。"""
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    engine.state.relics.append(Relic(name="千荆甲", effect=""))
    m = _add_monster(engine, hp=100, atk=5)
    _apply_monster_daowen(engine, m, "杀伐", 2, target=player)
    assert m.current_hp == 100, "道纹伤害不得触发千荆甲"


def _add_rival_with_qianjingjia(engine, hp=60, atk=10):
    """敌方轮回者（守擂者）乙：敌方轮回者的遗物读 `state.opponent_relics`。"""
    rival = Entity("乙轮回者", "轮回者", blood_limit=hp, current_hp=hp,
                   mana_limit=50, current_mana=50,  
                   )
    engine.state.enemies = [rival]
    engine.state.opponent_relics = [Relic(name="千荆甲", effect="")]
    return rival


def test_qianjingjia_both_sides_no_pingpong():
    """双方都持千荆甲：A 普攻 B 只反噬一次，B 的千荆甲不会再弹回 A。

    反噬是直接失血（subtype=relic_reflect），不是"受到攻击伤害"，
    因此不构成 A→B→A 的循环：常规局面双方各掉等量生命，攻击照常落地。
    """
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    engine.state.relics.append(Relic(name="千荆甲", effect=""))
    rival = _add_rival_with_qianjingjia(engine, hp=60, atk=10)
    player.blood_limit, player.current_hp = 60, 60  # 第三批§2同步口径：先设上限再设当前值
    res = deal_damage(engine.combat, player, rival, 10)
    assert res["damage_dealt"] == 10
    assert player.current_hp == 50, "攻击者只被反噬一次（10），不会因自己也穿千荆甲而翻倍或反弹"
    assert rival.current_hp == 50, "受击方的千荆甲不抵销攻击本身，伤害照常落地"


def test_qianjingjia_both_sides_reflect_ignores_defender_shield():
    """双方都有千荆甲时，反噬按分配伤害全额结算，不吃受击方格挡。"""
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    engine.state.relics.append(Relic(name="千荆甲", effect=""))
    rival = _add_rival_with_qianjingjia(engine, hp=60, atk=10)
    player.blood_limit, player.current_hp = 60, 60  # 第三批§2同步口径：先设上限再设当前值
    player.shield = 6
    rival.shield = 6
    res = deal_damage(engine.combat, player, rival, 10)
    assert res["shield_absorbed"] == 6
    assert player.current_hp == 50, "反噬绕过格挡：攻击者照掉 10 点"
    assert rival.current_hp == 56, "受击方只掉穿甲后的 4 点"


def test_qianjingjia_mutual_kill_attacker_dies_first_damage_cancelled():
    """双方都有千荆甲、攻击者残血：反噬使攻击者归零挂起，本次攻击伤害照常落地（§2乙）。"""
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    engine.state.relics.append(Relic(name="千荆甲", effect=""))
    rival = _add_rival_with_qianjingjia(engine, hp=60, atk=10)
    player.current_hp, player.blood_limit = 4, 60
    res = deal_damage(engine.combat, player, rival, 10)
    assert player.current_hp == 0 and player.is_alive, "攻击者被反噬归零挂起（延迟命零）"
    assert res["damage_dealt"] == 10
    assert rival.current_hp == 50, "反噬后攻击照常落地，受击方吃满10点（其自身千荆甲再反噬攻击者10点→双方归零）"

    # 反向：受击方残血、攻击者血厚 → 双方同时掉血，受击方死，攻击者活着
    engine2 = _setup(region="扭曲都市")
    p2 = engine2.state.player
    engine2.state.relics.append(Relic(name="千荆甲", effect=""))
    r2 = _add_rival_with_qianjingjia(engine2, hp=4, atk=10)
    p2.blood_limit, p2.current_hp = 60, 60  # 第三批§2同步口径：先设上限再设当前值
    res2 = deal_damage(engine2.combat, p2, r2, 10)
    assert r2.current_hp == 0 and r2.is_alive, "受击方被反噬归零挂起（延迟命零）"
    assert res2["damage_dealt"] == 10
    assert p2.current_hp == 50, "反噬在伤害落地前就结算，攻击者照样掉 10"


def test_qianjingjia_absent_no_reflect():
    """边界：不持有遗物则无任何反噬。"""
    engine = _setup(region="扭曲都市")
    player = engine.state.player
    m = _add_monster(engine, hp=100, atk=5)
    deal_damage(engine.combat, m, player, 0)
    assert m.current_hp == 100


# ==================== 退化（扭曲都市） ====================

def test_normal_tuihua_reduces_daowen_x():
    engine = _setup(region="扭曲都市"); _grant(engine, ["杀伐"])
    player = engine.state.player
    m = _add_monster(engine, hp=100)
    player.add_status(StatusEffect(name="退化", value=2, remaining_rounds=-1, source="测试"))
    hp_before = m.current_hp
    r = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 3, "target": m.name})
    assert r["success"], r
    # 杀伐3 退化2 → 实际 X=1 → 伤害1（X²）
    assert m.current_hp == hp_before - 1, f"退化2应使X=1(伤害1)，实减{hp_before - m.current_hp}"


def test_boundary_tuihua_zero_floor():
    engine = _setup(region="扭曲都市"); _grant(engine, ["杀伐"])
    player = engine.state.player
    m = _add_monster(engine, hp=100)
    player.add_status(StatusEffect(name="退化", value=10, remaining_rounds=-1, source="测试"))
    hp_before = m.current_hp
    r = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 3, "target": m.name})
    assert r["success"], r
    assert m.current_hp == hp_before, "退化≥X 时数值最低为0（伤害0）"
