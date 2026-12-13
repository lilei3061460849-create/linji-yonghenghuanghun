"""
pytest 风格测试 - 里程碑4b：出手预算校验

DM裁定记录：
- 出手次数：所有角色按`action_count`（基础1次 +【疯狂】/【无力】/【蓄锐·增】等修正）；
  造物不另设上限；怪物与玩家侧共用交替优先权及同一预算。
- 2026-12-09 用户裁定：独立攻击流程与【太极】已删除，不再存在消耗 2X 出手的攻击行动；
  消耗出手的代表行动是 use_daowen（含指挥朋友/员工，1手）。
  2026-12-07 用户裁定：旧的独立「逃跑」行动（declare_escape）整体删除，
  脱离战斗统一走【逃离】道纹（use_daowen，1 手 + 法力X）。
- 不消耗出手：consume_item(原文明确)、use_resonance(可任意时刻插队)、
  派遣员工（规则正文：不消耗轮回者出手）。
- 预算按回合重置(round_start时归零本回合已用出手数)。

运行方式：
    python -m pytest tests/test_action_budget.py -v
"""
import os
import sys

from tests.setup_support import finish_initial_daowen, grant_extra_actions
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from tests.attack_support import resolve_attack as resolve_player_attack, grant_taiji
from tests.monster_phase_support import resolve_monster_phase
from engine.api import GameEngine
from engine.models import Entity, DaoWen, DaoWenInstance, Consumable, StatusEffect, Relic


def _give_daowen(entity: Entity, name: str):
    entity.dao_wen[name] = DaoWenInstance(DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _new_engine(db_suffix: str, speed_points: int = 8) -> GameEngine:
    engine = GameEngine(db_path=f"data/test_budget_{db_suffix}.db", rng_seed=1)
    # DM裁定 2026-09-10：2属性点=1速限=1法限 → 速/法点数须为偶数，奇数余点归血限
    mana_points = 6
    blood_points = 25 - speed_points - mana_points  # 属性点总和必须=25
    engine.execute_action("setup_attributes",
                           {"blood_points": blood_points, "speed_points": speed_points, "mana_points": mana_points})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})  # 雇佣为罪孽都市专属
    choices = setup["result"]["relic_choices"]
    engine.execute_action("choose_discovered_relic", {"relic_name": choices[0]})
    engine.state.energy = 0
    relic_choices = {}
    # 2026-10-13：【三相残韵盘】删除，战始显式决策预填不再需要。
    engine.execute_action("battle_start", {"relic_choices": relic_choices})
    # battle_start会自动出怪，这里替换为受控的单一测试怪物，保证断言确定性
    engine.state.enemies.clear()
    # DM裁定 2026-09-10：攻力=当前法力，而下方会把 current_mana 设成 999，
    # 单次攻击即 攻次×999 伤害；靶怪血量必须远高于此，否则第一击就打死它，
    # 后续「没有合法攻击目标」会把出手预算的断言全部带偏。
    engine.state.enemies.append(Entity(name="靶怪", entity_type="怪物",
                                        blood_limit=10 ** 7, current_hp=10 ** 7,
                                        attack_count=1, attack_power=1))
    engine.execute_action("round_start", {})
    # 本夹具只测基础1出手，清空随机遗物以隔离其他被动效果。
    engine.state.relics.clear()
    engine.state.player.current_mana = 999
    # 2026-12-07：【逃离】是先天道纹，但本夹具在开局会清空玩家道纹（只留发现的1种），
    # 这里显式补回一条，使「道纹走 1 次出手」的断言可独立验证。
    if "逃离" not in engine.state.player.dao_wen:
        _give_daowen(engine.state.player, "逃离")
        engine.state.player.dao_wen["逃离"].x_free = True
    # 2026-12-09：finish_initial_daowen 的 only_prefer 会清掉先天道纹；补回【阴阳】，
    # 使「出手预算」断言有一个真实可发动的 1 手行动（攻击入口已删除）。
    if "阴阳" not in engine.state.player.dao_wen:
        _give_daowen(engine.state.player, "阴阳")
    return engine


# ========================================================================
# 正常路径
# ========================================================================

def test_player_action_count_formula_and_budget_enforced():
    """所有角色基础1出手；用后既不能抢优先权，也没有第二份预算。

    2026-12-09 裁定：攻击入口（prepare_attack/【太极】）已删除——预算消耗的代表
    行动是 use_daowen（1 手）。先钉基础预算：一次行动付 1 手，用尽后同一入口拒绝，
    门禁拒绝零副作用。
    """
    engine = _new_engine("player_budget", speed_points=8)
    player = engine.state.player
    assert player.action_count == 1
    first = resolve_player_attack(engine, player.name, [], arm=False)
    assert first["success"] is True, first
    assert player.actions_used_this_round == 1, "一次道纹行动付 1 出手"
    # 优先权已翻到敌方；交回玩家后预算已尽——同一入口拒绝且不扣出手
    engine.state.duel_turn = "player_side"
    second = resolve_player_attack(engine, player.name, [], arm=False)
    assert second["success"] is False
    assert "出手" in second["error"], second
    assert player.actions_used_this_round == 1, "门禁拒绝不扣出手"


def test_budget_resets_at_round_start():
    """正常路径：用完基础1手后，下一回合round_start必须重置。"""
    engine = _new_engine("reset_budget")
    player = engine.state.player
    assert player.action_count == 1
    r1 = resolve_player_attack(engine, player.name, [])
    assert r1["success"] is True
    r2 = resolve_player_attack(engine, player.name, [])
    assert r2["success"] is False

    engine.state.combat_subphase = "await_round_end"  # 单元测试直接同步API子阶段
    engine.execute_action("round_end", {})
    engine.execute_action("round_start", {})
    r3 = resolve_player_attack(engine, player.name, [])
    assert r3["success"] is True, "新回合应重置出手预算"


def test_heavy_shackles_is_triggered_by_explicit_skip_only():
    """主动跳过触发当前回合扣减，并返回实际生效清单。"""
    engine = _new_engine("heavy_shackles_skip")
    player = engine.state.player
    monster = engine.state.enemies[0]
    engine.state.relics.append(Relic("沉重枷锁", ""))
    monster.add_status(StatusEffect("疯狂", 1, 1, "test"))
    player.hostile_targeters_this_battle.add(monster.runtime_id)
    monster.actions_used_this_round = 1  # 已用一手，剩一手准备留到后手
    assert engine._action_budget_of(monster) == 2

    result = engine.execute_action("skip", {"actor_ref": "player:0"})

    assert result["success"] is True, result
    assert result["result"]["heavy_shackles"][0]["target"] == monster.name
    assert result["result"]["heavy_shackles"][0]["remaining_after"] == 0
    assert engine._action_budget_of(monster) == 1
    assert monster.actions_used_this_round == 1, "扣的是剩余预算，不篡改已发生的行动"
    assert engine._action_budget_of(player) == 1


def test_ally_action_count_is_fixed_one_like_everyone():
    """全体角色基础1次，与攻击次数/速限无关；额外来源只走通用修正。"""
    engine = _new_engine("ally_formula")
    friend = Entity(name="力士", entity_type="朋友", blood_limit=40, current_hp=40,
                     attack_count=7, attack_power=3, speed_limit=0)
    engine.state.friends.append(friend)
    assert friend.action_count == 1, "基础出手固定1次，攻次7不增加预算"


def test_creation_uses_common_action_budget_without_special_cap():
    creation = Entity("造物", "造物", blood_limit=1, current_hp=1,
                      mana_limit=1, current_mana=1, speed_limit=1, current_speed=1)
    assert creation.action_count == 1
    creation.add_status(StatusEffect("疯狂", 3, 1, "test"))
    creation.add_status(StatusEffect("蓄锐·增", 2, 1, "test"))
    assert creation.action_count == 3  # 两个通用+1修正均保留，无造物专用夹顶

    weakened = Entity("无力造物", "造物", blood_limit=1, current_hp=1)
    weakened.add_status(StatusEffect("无力", 1, 1, "test"))
    assert weakened.action_count == 0


def test_deploy_employee_does_not_consume_player_budget():
    """派遣员工不消耗轮回者出手，也不占用其基础出手预算。"""
    engine = _new_engine("deploy_budget")
    engine.state.employees.append(Entity(
        name="小李", entity_type="员工", blood_limit=96, current_hp=96,
        attack_count=4, attack_power=8, is_deployed=False,
    ))
    player = engine.state.player
    r = engine.execute_action("deploy_employee", {"name": "小李"})
    assert r["success"] is True
    assert player.actions_used_this_round == 0
    r2 = resolve_player_attack(engine, player.name, [])
    assert r2["success"] is True, "派遣不应占用轮回者基础出手"


def test_consume_item_and_resonance_do_not_consume_budget():
    """正常路径：消耗品与残韵不占用出手预算，用完全部出手后仍可使用"""
    engine = _new_engine("no_budget_actions")   # 固定2次出手
    player = engine.state.player
    player.dao_wen["杀伐"] = DaoWenInstance(DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    engine.state.consumables.append(Consumable(name="急救箱", effect="使自身获得[回复25]", current_uses=2, max_uses=2))
    for _ in range(player.action_count):           # 用光全部出手
        resolve_player_attack(engine, player.name, [])
    r_item = engine.execute_action("use_relic", {"name": "急救箱"})
    assert r_item["success"] is True, "消耗品不应受出手预算限制"

    engine.state.resonance["反转"] = 1
    r_res = engine.execute_action("use_resonance", {"source_daowen": "杀伐", "resonance_type": "反转",
                                                 "target_daowen": "再生"})
    assert r_res["success"] is True, f"残韵可任意时刻插队使用，不应受出手预算限制: {r_res}"


# ========================================================================
# 边界条件
# ========================================================================

def test_daowen_actions_share_one_budget_pool():
    """边界：同一实体的道纹行动共用同一份出手预算，不是分别独立计数。

    2026-12-09 裁定：攻击入口已删除——夹具补到 2 手，两次 use_daowen 正好耗尽
    同一池，第三次（交回优先权后）被预算门禁拒绝。
    """
    engine = _new_engine("shared_pool")
    player = engine.state.player
    grant_extra_actions(player, 1)  # 夹具补到2手（道纹 1＋道纹 1），验证共用同一池
    player.dao_wen["杀伐"] = DaoWenInstance(DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    r1 = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": "靶怪"})
    assert r1["success"] is True
    assert player.actions_used_this_round == 1
    # 交替出手：把优先权交回玩家（skip 会结束敌方整侧本回合，不属本用例）
    engine.state.duel_turn = "player_side"
    r2 = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": "靶怪"})
    assert r2["success"] is True, "第2次出手仍可发动道纹（与前一次共用同一份预算）"
    assert player.actions_used_this_round == 2
    # 预算用尽：交回优先权后，预算门禁拒绝（不是交替出手门禁）
    engine.state.duel_turn = "player_side"
    r3 = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target": "靶怪"})
    assert r3["success"] is False, "2次出手用完后，再发动道纹应被拒绝"
    assert "出手" in r3["error"], r3["error"]


def test_failed_target_lookup_does_not_consume_budget():
    """边界：因攻击者不存在而提前失败的行动，不应消耗任何人的出手（不能因为无效指令白白扣掉一次机会）"""
    engine = _new_engine("no_consume_on_fail")
    player = engine.state.player
    r_fail = resolve_player_attack(engine, "不存在的攻击者", [])
    assert r_fail["success"] is False
    assert player.actions_used_this_round == 0, "查找攻击者失败不应消耗任何人的出手"
    # 验证出手预算确实完好：随后一次正常攻击应能成功
    r_ok = resolve_player_attack(engine, player.name, [])
    assert r_ok["success"] is True


# ========================================================================
# 错误输入 / 非法配置
# ========================================================================

def test_escape_daowen_rejected_when_action_budget_is_exhausted():
    """错误输入：出手耗尽后【逃离】必须被拒绝（且不扣法力、不加层数）"""
    engine = _new_engine("wit_escape_budget")   # 固定2次出手
    player = engine.state.player
    for _ in range(player.action_count):        # 用光全部出手
        resolve_player_attack(engine, player.name, [])
    # 本用例只关心"出手耗尽后被拒"；把优先权交回玩家，
    # 否则交替出手门禁会先拒绝（那条错误来自另一条规则，不属本用例）。
    engine.state.duel_turn = "player_side"
    assert "逃离" in player.dao_wen               # 先天道纹：出生自带
    used_before = player.actions_used_this_round
    mana_before = player.current_mana
    r = engine.execute_action("use_daowen",
                              {"daowen_name": "逃离", "x": 1, "target_ref": "player:0"})
    assert r["success"] is False
    assert "出手已用完" in r["error"] or "无法出手" in r["error"], r["error"]
    assert player.actions_used_this_round == used_before
    assert player.current_mana == mana_before and player.escape_layers == 0


def test_escape_daowen_pays_mana_and_needs_one_action():
    """【逃离】支付法力X、占 1 次出手；层数不足门槛时不脱离，层数保留累计。"""
    engine = _new_engine("escape_daowen")
    player = engine.state.player
    enemy = engine.state.enemies[0]
    enemy.mana_limit = player.mana_limit + 5          # 门槛 5
    used_before = player.actions_used_this_round
    mana_before = player.current_mana
    r = engine.execute_action("use_daowen",
                              {"daowen_name": "逃离", "x": 2, "target_ref": "player:0"})
    assert r["success"], r
    assert player.actions_used_this_round == used_before + 1     # 与其它道纹同口径
    assert player.current_mana == mana_before - 2                # 法力X
    assert player.escape_layers == 2                             # 未达门槛，保留累计
    assert engine.state.enemies and engine.state.phase == "in_combat"


def test_deploy_employee_rejected_when_player_budget_exhausted():
    """错误输入：玩家出手耗尽后不能再派遣员工，必须报错而不是免费执行"""
    engine = _new_engine("deploy_no_budget")   # 固定2次出手
    engine.state.employees.append(Entity(
        name="小周", entity_type="员工", blood_limit=96, current_hp=96,
        attack_count=4, attack_power=8, is_deployed=False,
    ))
    player = engine.state.player
    for _ in range(player.action_count):        # 用光全部出手
        resolve_player_attack(engine, player.name, [])
    r = engine.execute_action("deploy_employee", {"name": "小周"})
    assert r["success"] is False
    emp = next(e for e in engine.state.employees if e.name == "小周")
    assert emp.is_deployed is False, "预算不足时不应部署成功"


def test_rules_text_gives_every_role_one_base_action_without_creation_cap():
    """[造物]条目须写明全体基础1手，且不得恢复造物专用夹顶。"""
    from pathlib import Path

    rules = (Path(__file__).resolve().parents[1] / "规则正文.md").read_text(encoding="utf-8")
    line = next(l for l in rules.splitlines() if l.startswith("[造物]："))
    assert "出手预算与所有角色共用基础1次" in line
    assert "不另设专用上限" in line
    assert "攻击次数" not in line


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


# ========================================================================
# 怪物出手记账：与其它角色同口径（Issue #150 A/统一行动入口）
# ========================================================================

def test_monster_action_spending_shares_the_same_budget_entry():
    """怪物结算一手后，其出手记账与其它角色走同一个入口，并真实推进。

    曾经 `_consume_action_or_error` / `charge_reaction_penalty` 对怪物直接 return None
    （「怪物在非死斗战斗中不出手记账」），与正文「所有角色基础 1 次出手」相悖。
    """
    engine = _new_engine("monster_budget")
    monster = engine.state.enemies[0]
    # 通用修正：基础1次 + 【疯狂】1次 = 2 次
    monster.add_status(StatusEffect(name="疯狂", value=1, remaining_rounds=1, source="test"))
    before = monster.actions_used_this_round
    assert engine._consume_action_or_error(monster, action_type="use_daowen") is None
    assert monster.actions_used_this_round == before + 1

    # 用完预算后再出手被拒（同一预算、同一条错误路径）
    while monster.actions_used_this_round < engine.combat.single_round_action_count(monster):
        engine._consume_action_or_error(monster)
    denied = engine._consume_action_or_error(monster)
    assert denied and "出手已用完" in denied["error"]


def test_latecomer_penalty_charges_monster_action_budget():
    """【迟滞】的回合外加价同样扣怪物的出手，不再对怪物豁免。"""
    engine = _new_engine("monster_chi")
    monster = engine.state.enemies[0]
    monster.add_status(StatusEffect("迟滞", 1, 1, "test"))   # action_cost_penalty 由状态派生
    monster.actions_used_this_round = 0
    assert engine.combat.charge_reaction_penalty(monster, "闪避") is None
    assert monster.actions_used_this_round == 1


def test_multi_action_budget_includes_haste_penalty_once():
    """多出手行动同样承担【迟滞】的每次行动+1修正。"""
    engine = _new_engine("multi_action_chi")
    player = engine.state.player
    # 疯狂状态为+1出手；再叠【癫狂之脑】遗物+1，使基础预算达到3。
    player.add_status(StatusEffect("疯狂", 1, 1, "test"))
    from engine.models import Relic
    engine.state.relics.append(Relic(name="癫狂之脑", effect="所有角色每回合出手次数+1"))
    player.add_status(StatusEffect("迟滞", 1, 1, "test"))
    assert engine.combat.single_round_action_count(player) == 3

    result = engine._consume_actions_or_error(
        player, 2, action_label="聚能X=1", action_type="use_daowen")
    assert result is None
    assert player.actions_used_this_round == 3



def test_zero_base_cost_action_still_pays_latecomer_penalty():
    """基础0出手的主动行动仍受【迟滞】修正，并经过统一行动资格门禁。"""
    engine = _new_engine("zero_cost_chi")
    player = engine.state.player
    player.add_status(StatusEffect("迟滞", 1, 1, "test"))
    result = engine._consume_action_budget(
        player, 0, action_type="use_daowen", allow_zero=True)
    assert result is None
    assert player.actions_used_this_round == 1
