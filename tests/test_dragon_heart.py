# 层级：规则层
"""
pytest 风格测试 - 里程碑9a：龙心谷"炼心"/【××龙心】消耗品系统（终音法器"共心环"的前置依赖）

现行规则：龙心谷【炼心】局外耗时1世界回合；战斗中不消耗出手，下一次实际支付数值型代价后生成对应龙心。
直到你下一次支付数值为X的代价后，获得对应类型的【××龙心】（消耗品（耐久X））。
消耗【××龙心】Y点耐久，可抵消Y点同类型代价；未被抵消的剩余代价照常支付。"

此前"炼心"只返回一句提示文字，从未真正生成过龙心消耗品对象，是纯占位。

运行方式：
    python -m pytest tests/test_dragon_heart.py -v
"""
import os
import sys

from tests.setup_support import begin_round, finish_initial_daowen, hand_priority_to_player
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import math

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def _new_engine(db_suffix: str) -> GameEngine:
    engine = GameEngine(db_path=f"data/test_dragonheart_{db_suffix}.db", rng_seed=1)
    engine.execute_action("setup_attributes", {"blood_points": 11,  "mana_points": 6})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "龙心谷"})
    optional = set()   # 2026-10-13：【三相残韵盘】删除，无需规避
    choice = next((n for n in setup["result"]["relic_choices"] if n not in optional),
                  setup["result"]["relic_choices"][0])
    engine.execute_action("choose_discovered_relic", {"relic_name": choice})
    # 龙心用例需连续支付代价；清空随机遗物以隔离无关被动效果。
    engine.state.relics = []
    engine.state.player.dao_wen["连击"] = DaoWenInstance(
        DaoWen(name="连击", formula="", cost_type="生命", cost_formula="X", effect_formula=""))
    return engine


def _start_with_enemy(engine):
    engine.execute_action("battle_start", {"relic_choices": {}})
    engine.state.enemies.clear()
    engine.state.enemies.append(Entity(name="靶怪", entity_type="怪物", blood_limit=999, current_hp=999))
    begin_round(engine)


def _use_daowen(engine, params):
    # 每次支付是独立探针；重置测试行动权，不修改生产1出手／交替规则。
    hand_priority_to_player(engine)
    engine.state.player.actions_used_this_round = 0
    return engine.execute_action("use_daowen", params)


# ========================================================================
# 正常路径
# ========================================================================

def test_lianxin_converts_next_cost_into_matching_dragon_heart():
    """正常路径：炼心后，下一次实际支付的生命代价转化为等值的[生命龙心]消耗品"""
    engine = _new_engine("convert_ok")
    r = engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    assert r["success"] is True
    assert engine.state.pending_lianxin is True

    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 4, "target": "靶怪"})
    hearts = [c for c in engine.state.consumables if c.kind == "dragon_heart"]
    assert len(hearts) == 1
    assert hearts[0].name == "生命龙心"
    assert hearts[0].current_uses == 8 and hearts[0].max_uses == 8    # 连击4生命价2X=8
    assert engine.state.pending_lianxin is False, "转化一次后应清空待生效标记"


def test_dragon_heart_offsets_future_same_type_cost():
    """正常路径：消耗龙心耐久可抵消未来同类型代价，未抵消的剩余部分照常支付"""
    engine = _new_engine("offset_ok")
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 4, "target": "靶怪"})  # 获得生命龙心(8/8)

    hp_before = engine.state.player.current_hp
    r = _use_daowen(engine, {"daowen_name": "连击", "x": 2, "target": "靶怪", "dragon_heart_use": 3})
    assert r["success"] is True
    bleed_effect = next(e for e in r["execution"]["effects"] if e["type"] == "bleed_cost")
    assert bleed_effect["dragon_heart_offset"] == 3
    assert bleed_effect["actual_damage"] == 1, "4点代价被抵消3点，实付1点"
    assert engine.state.player.current_hp == hp_before - 1
    heart = next(c for c in engine.state.consumables if c.kind == "dragon_heart")
    assert heart.current_uses == 5, "8点耐久用掉3点，剩5点"


def test_dragon_heart_merges_with_existing_same_name_consumable():
    """正常路径：再次炼心生成同名龙心时，按既有消耗品合并规则叠加耐久与耐久上限"""
    engine = _new_engine("merge_ok")
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 2, "target": "靶怪"})  # 生命龙心(4/4)

    engine.state.pending_lianxin = True
    _use_daowen(engine, {"daowen_name": "连击", "x": 3, "target": "靶怪"})  # 再转化一次
    hearts = [c for c in engine.state.consumables if c.kind == "dragon_heart"]
    assert len(hearts) == 1, "同名龙心应合并为一个对象，不是并存两个"
    assert hearts[0].current_uses == 10 and hearts[0].max_uses == 10  # 4+6


def test_lianxin_in_battle_does_not_cost_action_and_banks_next_numeric_cost():
    """战斗中炼心不消耗出手；下一次实际支付数值型代价后生成对应龙心。"""
    engine = _new_engine("in_battle_ok")
    _start_with_enemy(engine)
    actions_before = engine.state.player.actions_used_this_round
    r = engine.execute_action("lianxin_in_battle", {})
    assert r["success"] is True
    assert engine.state.player.actions_used_this_round == actions_before
    assert engine.state.pending_lianxin is True

    # 连击X=1实际支付生命2，炼心应将这次实际支付转为2点生命龙心。
    _use_daowen(engine, {"daowen_name": "连击", "x": 1, "target": "靶怪"})
    heart = next(c for c in engine.state.consumables if c.kind == "dragon_heart")
    assert heart.name == "生命龙心"
    assert heart.current_uses == 2 and heart.max_uses == 2
    assert engine.state.pending_lianxin is False


def _register_aging_probe(engine, monkeypatch, name="血限样本", amount_per_x=1):
    """注册一个纯血限代价的探针道纹。

    2026-09-12 起【透支】改为生命5X→X法力，不再是血限道纹；本测试关心的是
    「血限代价 × 龙心」这条通路，与具体哪个道纹无关，故用探针道纹解耦。
    引擎每次 use_daowen 都会 register_all() 重建注册表，因此这里包一层，
    让探针在每次重建后仍然存在。
    """
    from engine.daowen import DaoWenEngine
    from engine.enums import CostType

    calc = lambda x: {
        "dao_wen": name, "x": x,
        "cost_type": CostType.AGING.value,
        "cost_blood_limit": amount_per_x * x,
        "summary": f"血限{amount_per_x * x}",
    }
    original = DaoWenEngine.register_all.__func__

    def register_all_with_probe(cls):
        original(cls)
        cls.register_calculator(name, calc, category="代价")
        # 只在当前探针重建期间存在，避免污染后续注册表快照测试。
        cls._extra_registry.pop(name, None)

    monkeypatch.setattr(DaoWenEngine, "register_all",
                        classmethod(register_all_with_probe))
    DaoWenEngine.register_all()
    engine.state.player.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="血限",
               cost_formula="X", effect_formula=""))
    return name


def test_different_cost_types_produce_different_named_hearts(monkeypatch):
    """正常路径：血限代价炼心后按§5并入【属性点龙心】（血限/法限龙心合并）"""
    engine = _new_engine("types_ok")
    probe = _register_aging_probe(engine, monkeypatch)
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": probe, "x": 3, "target": "轮回者"})
    names = {c.name for c in engine.state.consumables if c.kind == "dragon_heart"}
    assert names == {"属性点龙心"}


# ========================================================================
# 边界条件
# ========================================================================

def test_dragon_heart_use_capped_by_current_durability():
    """边界：请求抵消的点数超过龙心当前耐久时，最多只按当前耐久抵消，不会倒扣出负数耐久"""
    engine = _new_engine("cap_durability")
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 1, "target": "靶怪"})  # 生命龙心(2/2)

    r = _use_daowen(engine, {"daowen_name": "连击", "x": 5, "target": "靶怪", "dragon_heart_use": 999})
    bleed_effect = next(e for e in r["execution"]["effects"] if e["type"] == "bleed_cost")
    assert bleed_effect["dragon_heart_offset"] == 2, "最多抵消到当前耐久为止"
    assert bleed_effect["actual_damage"] == 8
    heart = next(c for c in engine.state.consumables if c.kind == "dragon_heart")
    assert heart.current_uses == 0


def test_dragon_heart_use_capped_by_raw_cost_not_overdrawn():
    """边界：请求抵消的点数超过本次原始代价时，最多只按原始代价抵消，不会倒欠"""
    engine = _new_engine("cap_rawcost")
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 2, "target": "靶怪"})  # 生命龙心(20/20)

    r = _use_daowen(engine, {"daowen_name": "连击", "x": 1, "target": "靶怪", "dragon_heart_use": 4})
    bleed_effect = next(e for e in r["execution"]["effects"] if e["type"] == "bleed_cost")
    assert bleed_effect["dragon_heart_offset"] == 2, "本次代价只有2，最多抵消2，不能抵消超过代价本身"
    assert bleed_effect["actual_damage"] == 0
    heart = next(c for c in engine.state.consumables if c.kind == "dragon_heart")
    assert heart.current_uses == 2


def test_fully_offset_cost_does_not_trigger_pending_lianxin_banking():
    """边界：本次代价被完全抵消为0时，即使炼心处于待生效状态，也不应银行一个耐久为0的龙心"""
    engine = _new_engine("zero_actual_no_bank")
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 5, "target": "靶怪"})  # 生命龙心(10/10)

    engine.state.pending_lianxin = True  # 再次准备炼心
    _use_daowen(engine, {"daowen_name": "连击", "x": 2, "target": "靶怪", "dragon_heart_use": 4})
    hearts = [c for c in engine.state.consumables if c.kind == "dragon_heart"]
    assert len(hearts) == 1 and hearts[0].current_uses == 6, "本次代价被完全抵消，不应银行新龙心"
    assert engine.state.pending_lianxin is True, "本次未实际支付，炼心待生效状态应保留，等待下一次真正支付"


# ========================================================================
# 错误输入 / 非法配置
# ========================================================================

def test_dragon_heart_use_wrong_type_does_nothing(monkeypatch):
    """错误输入：请求用[生命龙心]抵消[血限]代价这种类型不匹配的情况，应完全不生效"""
    engine = _new_engine("wrong_type")
    probe = _register_aging_probe(engine, monkeypatch)
    engine.execute_action("pre_battle_action", {"sub_action": "炼心"})
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 4, "target": "靶怪"})  # 生命龙心(8/8)

    blood_limit_before = engine.state.player.blood_limit
    r = _use_daowen(engine, {"daowen_name": probe, "x": 3, "target": "轮回者", "dragon_heart_use": 5})
    aging_effect = next(e for e in r["execution"]["effects"] if e["type"] == "aging_cost")
    assert aging_effect["dragon_heart_offset"] == 0, "生命龙心不能抵消血限代价"
    assert engine.state.player.blood_limit == blood_limit_before - 3
    heart = next(c for c in engine.state.consumables if c.kind == "dragon_heart")
    assert heart.current_uses == 8, "类型不匹配时不应扣减生命龙心耐久"


def test_no_pending_lianxin_does_not_create_heart():
    """错误输入/非预期状态：没有发动过炼心时，正常支付代价不应意外生成龙心"""
    engine = _new_engine("no_pending")
    _start_with_enemy(engine)
    _use_daowen(engine, {"daowen_name": "连击", "x": 5, "target": "靶怪"})
    hearts = [c for c in engine.state.consumables if c.kind == "dragon_heart"]
    assert hearts == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def test_lianxin_skips_mana_without_consuming_pending():
    engine = _new_engine("eligible")
    player = engine.state.player
    engine.state.pending_lianxin = True
    # 速度代价已随速度退役，连心跳过项只剩法力。
    engine.combat.pay_numeric_cost(player, "法力", 1)
    assert engine.state.pending_lianxin
    assert not any(c.kind == "dragon_heart" for c in engine.state.held_relics(player))
    engine.combat.pay_numeric_cost(player, "生命", 1)
    assert not engine.state.pending_lianxin
    assert any(c.name == "生命龙心" for c in engine.state.held_relics(player))


def test_shared_heart_respects_holder_seal_and_external_restrictions():
    from engine.models import Relic
    engine = _new_engine("shared")
    state = engine.state
    friend = Entity("同伴", "朋友")
    enemy = Entity("对手", "怪物")
    state.friends.append(friend)
    heart = Relic(name="生命龙心", current_uses=3, max_uses=3, kind="dragon_heart", dragon_heart_type="生命")
    state.relics.extend([heart, Relic(name="共心环")])
    state.shared_dragon_heart_type = "生命"
    offset = engine.combat._offset_with_dragon_heart
    assert offset(enemy, "生命", 2, 1) == (2, 0)
    assert offset(friend, "生命", 2, 1) == (1, 1)
    state.sealed_relics[heart.name] = 1
    assert offset(state.player, "生命", 2, 1) == (2, 0)
    state.sealed_relics.clear()
    heart.enabled = False
    assert offset(state.player, "生命", 2, 1) == (2, 0)
    heart.enabled = True
    heart.personality = "偏执"
    heart.paranoia_owner_id = state.player.runtime_id
    assert offset(friend, "生命", 2, 1) == (2, 0)
    assert offset(state.player, "生命", 2, 1) == (1, 1)
    assert heart.current_uses == 1
