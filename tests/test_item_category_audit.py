"""三类物品审计的机械口径守护（2026-10-14，按已裁定的三类物品口径守护）。

用户定义：遗物被动；道纹/消耗品主动；道纹耗出手+资源；消耗品不耗出手但耗自身。
快照类断言写法：断言「当前已知集合」相等——修了必须同步改测试，防悄悄漂移。
"""
import inspect
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine, TWISTED_TOOL_LIBRARY
from engine.daowen import DaoWenEngine
from engine.enums import TriggerTiming
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity, Relic
from tests.setup_support import finish_initial_daowen

ROOT = Path(__file__).resolve().parents[1]


def _setup(mana=100):
    engine = GameEngine(rng_seed=42)
    engine.execute_action("setup_attributes", {"blood_points": 11,  "mana_points": 8})
    finish_initial_daowen(engine)
    engine.state.current_region = "罪孽都市"
    engine.state.phase = "in_combat"
    engine.state.player.current_mana = mana
    engine.state.relics = []  # 钉死：本文件断言与开局随机遗物无关
    return engine


def _grant(engine, names):
    for n in names:
        engine.state.player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _add_monster(engine, hp=100):
    m = Entity(name="靶怪", entity_type="怪物", blood_limit=hp, current_hp=hp,
               )
    engine.state.enemies.append(m)
    return m


# ==================== 道纹：耗出手＋资源 ====================

COST_AMOUNT_KEYS = ("cost", "cost_attribute_points", "cost_hp", "cost_blood_limit", "cost_speed",
                    "cost_mutation", "fake_cost", "real_cost", "forget_daowen",
                    "cost_speed_limit", "cost_mana_limit",
                    "cost_real_attribute_points", "cost_fake_attribute_points", "cost_attack",
                    "cost_mana_cap")  # 2026-10-14：【透支·枯竭通道】；2026-10-31：属性点计价；2026-11-01：法限计价（操作）；2026-11-09：衍生道纹的假属性点／攻击力单途径


# 以「出手」为代价的道纹（规则正文：聚能X：支付2X次出手）。
ACTION_COST_DAOWEN = frozenset({"聚能"})  # 2026-12-09：【太极】已删除


def test_daowen_registry_every_daowen_has_positive_cost_channel():
    """现行道纹 X=1 时必有金额>0 的资源或特殊机制代价通道。"""
    DaoWenEngine.register_all()
    inventory = json.loads((Path(__file__).resolve().parents[1] /
        "内部/审查报告/全道纹标准审查清单-2026-10-28.json").read_text(encoding="utf-8"))
    expected = {row["name"] for row in inventory["rows"] if row["runtime"]}
    # 2026-12-14：运行时删除【搏命】后，2026-10-28审查清单作为历史来源保留。
    expected.discard("搏命")
    # 2026-12-21：封印→穿梭、逃离→传送；新增普通后天【格挡】与先天【看破】（不写回历史审查清单 rows）。
    expected.discard("封印")
    expected.discard("逃离")
    # 第2批§5甲：删除【虚耗】（运行时注册表已移除），历史审查清单保留。
    expected.discard("虚耗")
    expected.update({"穿梭", "传送", "铸盾", "看破"})
    assert set(DaoWenEngine._registry) == expected  # 比较确切名称，不以旧数量40冒充覆盖
    # 删除/遗物化边界必须是硬约束，防止后续注册时意外复活旧道纹。
    assert "坠落" not in DaoWenEngine._registry
    assert "眩晕" not in DaoWenEngine._registry
    assert "飞行" in DaoWenEngine._registry  # 已恢复为支付冷却X的原始怪物道纹
    for name, fn in sorted(DaoWenEngine._registry.items()):
        kw = {}
        if "target" in inspect.signature(fn).parameters:
            kw["target"] = Entity("代价审计靶", "轮回者", blood_limit=100,current_hp=50,
                reversible_cost_layers={"血限":2})
        if "caster" in inspect.signature(fn).parameters:
            kw["caster"] = None
        if "cost_choices" in inspect.signature(fn).parameters:
            kw["cost_choices"]=[{"type":"血限"}]
        calc = DaoWenEngine.resolve(name, 1, **kw)
        # 2026-12-21：格挡/看破已按用户原话定稿（均支付法力X），无 pending_ruling_text 豁免。
        assert not calc.get("pending_ruling_text"), f"{name}仍挂占位标记"
        amounts = [(k, calc[k]) for k in COST_AMOUNT_KEYS if k in calc]
        if name == "呼唤":
            assert calc.get("cost") == 1 and calc["summon_creations"]  # 法力X（Q04）
            continue
        if name in ACTION_COST_DAOWEN:
            # 出手型道纹（【聚能】）的代价是行动预算，不是任何一种资源：
            # 条文写明「支付2X次出手」，成交价记在 action_cost，不进资源账。
            assert calc.get("action_cost", 0) > 0, f"{name}：出手型道纹必须有 action_cost"
            continue
        assert amounts, f"{name}：无代价金额键（疑似免费道纹？）"
        assert all(v is not None and v > 0 for _, v in amounts), f"{name}：代价金额非正 {amounts}"


def test_use_daowen_in_combat_costs_exactly_one_action():
    """战中发动道纹必耗 1 出手。"""
    engine = _setup()
    _grant(engine, ["杀伐"])
    _add_monster(engine)
    assert engine.state.player.actions_used_this_round == 0
    r = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1,
                                             "target_ref": "enemy:0",

                                             "trigger_spell_choices": {}})
    assert r["success"], r
    assert engine.state.player.actions_used_this_round == 1


def test_retired_xiaozai_is_not_an_out_of_combat_daowen():
    """消灾已转换为逆命筹，不能保留旧局外×2施放通道。"""
    engine = _setup()
    _grant(engine, ["假钞", "消灾"])
    engine.state.phase = "pre_battle"
    engine.state.fake_attribute_points = 100
    r = engine.execute_action("use_daowen", {"daowen_name": "假钞", "x": 1,

                                             "trigger_spell_choices": {}})
    # 默认局内，局外须条文明示；错误文案随之改为「明示」口径。
    assert not r["success"] and "局外发动须条文明示" in r["error"]
    r = engine.execute_action("use_daowen", {"daowen_name": "消灾", "x": 1,

                                             "trigger_spell_choices": {}})
    assert not r["success"] and "局外发动须条文明示" in r["error"]
    assert engine.state.fake_attribute_points == 100
    assert engine.state.player.actions_used_this_round == 0


# ==================== 消耗品：不耗出手但耗自身 ====================

def _grant_consumable(engine, name, uses=3, kind="normal", effect=""):
    item = Consumable(name=name, effect=effect or name, current_uses=uses, max_uses=uses, kind=kind)
    engine.state.consumables.append(item)
    return item


def test_consume_twisted_tool_costs_no_action_and_decrements():
    """2026-12-24 B3：主动使用占 1 次出手（原“不耗出手”口径废止）。"""
    engine = _setup()
    engine.state.player.mana_limit = 100
    engine.state.player.current_mana = 0
    item = _grant_consumable(engine, "储能电池", uses=3,
                             effect=TWISTED_TOOL_LIBRARY["储能电池"][1])
    r = engine.execute_action("use_relic", {"name": "储能电池"})
    assert r["success"], r
    assert item.current_uses == 2 and engine.state.player.current_mana == 12
    assert engine.state.player.actions_used_this_round == 1


def test_consume_sculpture_costs_no_action_and_decrements():
    """石块（雕塑遗物）主动使用占 1 次出手（B3 新口径）。"""
    engine = _setup()
    item = _grant_consumable(engine, "石块", uses=2, kind="sculpture")
    r = engine.execute_action("use_relic", {"name": "石块", "mode": "shield"})
    assert r["success"], r
    assert item.current_uses == 1 and engine.state.player.shield == 20
    assert engine.state.player.actions_used_this_round == 1


def test_consume_dedicated_and_generic_cost_no_action_and_decrement():
    engine = _setup()
    engine.state.player.current_hp = 50
    jia = _grant_consumable(engine, "假钞贴", uses=2)
    # 肉块分发键是 kind 不是名字（与引擎授予口径一致，见 monster_life 癌变奖励）。
    meat = _grant_consumable(engine, "无限肉块", uses=1, kind="infinite_meat")
    assert engine.execute_action("use_relic", {"name": "假钞贴"})["success"]
    assert jia.current_uses == 1 and engine.state.fake_attribute_points == 20
    # B3：每次主动使用占 1 手；本用例连用两件，交回己方回合并重置预算后第二件照常结算。
    engine.state.turn_side = "player_side"
    engine.state.player.actions_used_this_round = 0
    engine.state.combat_subphase = "player_actions"
    assert engine.execute_action("use_relic", {"name": "无限肉块"})["success"]
    assert meat.current_uses == 0 and meat.is_depleted
    assert engine.state.player.current_hp == 60
    assert engine.state.player.actions_used_this_round == 1


def test_granted_but_unusable_consumables_snapshot():
    """F4 已执行（2026-10-14）：4 件全部有处理器——行为覆盖见 test_f1_f2_f4_execution。

    本快照只钉死「无发而无用项」：裸调不再报「没有已注册的效果处理器」
    （镇魂/黄符因缺参数失败，但错误必须是参数错误；赶尸铃战中裸调直接成功；
    替死鬼是被动触发，不走 consume_item，单独断言其拦截分支存在）。
    """
    engine = _setup()
    for name in ("镇魂铁钉", "黄符"):
        _grant_consumable(engine, name, uses=1)
        r = engine.execute_action("use_relic", {"name": name})
        assert "没有已注册的效果处理器" not in r.get("error", ""), (name, r)
        engine.state.consumables.pop()
    _grant_consumable(engine, "赶尸铃", uses=1)
    assert engine.execute_action("use_relic", {"name": "赶尸铃"})["success"]
    engine.state.consumables.pop()
    import inspect
    from engine.combat_parts import damage_death
    src = inspect.getsource(damage_death.DamageDeathMixin._apply_hostile_damage_inner)
    assert "替死鬼" in src


# ==================== 遗物：被动（触发/选择不耗出手） ====================

def test_relic_round_start_choice_costs_no_action():
    """回锋刀回始目标选择：打伤害但不耗出手（批次一：缺口按法限算）。"""
    engine = _setup()
    player = engine.state.player
    player.mana_limit = 10
    player.current_mana = 6  # 缺口 4 → 伤害 12
    engine.state.relics = [Relic("回锋刀", "")]
    m = _add_monster(engine, hp=100)
    logs = engine.combat.process_relics(TriggerTiming.ROUND_START, {
        "relic_choices": {"回锋刀": {"enemy_index": 0}}})
    assert m.current_hp == 88, logs
    assert player.actions_used_this_round == 0


def test_scarlet_fruit_is_pure_passive_hp_may_exceed_blood_limit():
    """F1 已执行（2026-10-14）：猩红果实是纯被动——无战始决策，生命可超血限。

    旧效果「战始可选流血10、战终血限+2」已移交道纹【增殖】（见 test_zengzhi_*）。
    """
    engine = _setup()
    player = engine.state.player
    engine.state.relics = [Relic("猩红果实", "")]
    # 无决策：空 choices 战始直接通过。
    engine.combat.validate_battle_start_relic_choices({})
    logs = engine.combat.process_relics(TriggerTiming.BATTLE_START, {"relic_choices": {}})
    assert player.current_hp == player.blood_limit, logs
    assert "scarlet_fruit_active" not in engine.state.event_modifiers
    # 被动：回复不再按血限封顶。
    engine.state.apply_heal(player, player.blood_limit)
    assert player.current_hp == 2 * player.blood_limit
    # 钳制也不削溢出。
    engine.combat.clamp_immortal_body(player)
    assert player.current_hp == 2 * player.blood_limit
    # 封印后豁免消失。
    engine.state.sealed_relics["猩红果实"] = 1
    engine.combat.clamp_immortal_body(player)
    assert player.current_hp == player.blood_limit


def test_pool_relic_text_snapshot():
    """遗物池文本快照：按明确名称比对、无持续X/自选X；含「可」的遗物集合固定（F3 池内子集）。

    共罪转为道纹，疯狂已遗物化；不能拿过时数量替代确切名称集合。
    """
    defs = GameEngine.RELIC_DEFS
    names = [n for n, _ in defs]
    # 第2批Q20/Q23：疯狂遗物改名狂热、逆命筹入池，池共27件。
    expected={"缓厄沙漏","叠鳞甲","血誓戒","同魂笔","回锋刀","避风铃","守夜灯","无所求","忘忧香",
        "承露盏","千荆甲","癫狂之脑","活血衣","增生药剂","灾厄轮盘","逆血龙鳞","蚀命刻尺",
        "噬伤血囊","倍速齿轮","沉重枷锁","寂灭面具","衰变沙漏","蚀界残钟",
        "窥隙法匣","共生血囊","狂热","逆命筹"}
    assert set(names)==expected and len(names)==len(expected)
    # 2026-10-25：引擎早有实现的【共生血囊】补登记；【煌妖幡】（旧名万魂幡）归法器并退出本池。
    assert "共生血囊" in names and "万魂幡" not in names
    for n, fx in defs:
        assert not re.search(r"持续\d*X", fx), f"{n}：遗物不得有持续X"
        assert "自选" not in fx, f"{n}：遗物数值不得自选"
    with_ke = {n for n, fx in defs if "可" in fx}
    assert with_ke == {"同魂笔"}, with_ke
    assert "共罪" not in names


def test_pool_relics_all_in_index():
    """遗物池每件都必须在物品索引有条目（防池与索引漂移）。"""
    text = (ROOT / "物品索引.md").read_text(encoding="utf-8")
    for n, _ in GameEngine.RELIC_DEFS:
        assert f"### {n}" in text, f"遗物池【{n}】在物品索引无条目"


def test_qianjingjia_wording_is_life_loss_not_damage():
    """【千荆甲】条文改「攻击者失去等量生命」。

    反噬是直接失血，不产生一次新的伤害。旧的「攻击者受到等量伤害」会被读成
    再打一次伤害（从而被格挡/减伤/伤害触发链吃住），池文本与索引必须同时改口。
    """
    pool = dict(GameEngine.RELIC_DEFS)["千荆甲"]
    index = (ROOT / "物品索引.md").read_text(encoding="utf-8")
    for text, where in ((pool, "RELIC_DEFS"), (index, "物品索引.md")):
        assert "攻击者失去等量生命" in text, f"{where}：千荆甲条文未改口"
        assert "攻击者受到等量伤害" not in text, f"{where}：千荆甲仍留着有歧义的旧措辞"
