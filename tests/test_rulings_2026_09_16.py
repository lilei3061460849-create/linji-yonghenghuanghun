# 层级：规则层
"""2026-09-16 裁定批次的回归测试。

覆盖 报告.md 清单里本次已处理项：
- A5 真拒绝判定收紧为「开头/分词」匹配，并显式排除带代价/收益的「拒绝改造」
- B2 副本专属道纹补进正文
- B4 命零属性点公式禁止改写，事件收益改为独立列项奖金
- B5 死斗守擂侧（怪物）出手预算封顶，不得无限出手
- D1 血炼周天补内置流程（2026-11-09 起为 再生+燃命）；血溅五步删除
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from engine.api import GameEngine
from engine.events import parse_events
from engine.enums import CostType
from engine.models import DaoWen, DaoWenInstance, Entity
from tests.setup_support import finish_initial_daowen


# ========================================================================
# A5 真拒绝判定
# ========================================================================

@pytest.mark.parametrize("text,expected", [
    ("拒绝：无事发生", True),
    ("3.拒绝：无事发生", True),
    ("拒绝下注", True),                       # 正文点名：地下角斗场·拒绝下注
    ("捂住耳朵：无事发生", True),
    ("绕桥而行", True),
    ("离开", True),
    ("目送", True),
    ("无视他", True),
    ("转身就走", True),
    ("避开陷阱", True),
    # 带实质得失的「拒绝改造」不算真拒绝
    ("拒绝改造：流血5，获得10属性点", False),
    ("拒绝：失去10属性点", False),
    ("献祭血肉：衰老8，获得1点[速限]", False),
    # 句中出现「无事发生」但整体是带代价的赌局 → 不是真拒绝
    ("下注生命：流血X。50%获得2X[属性点]，50%无事发生。", False),
])
def test_true_rejection_matching(text, expected):
    assert GameEngine._is_reject_option_text(text) is expected


def test_true_rejection_counts_match_documented_numbers():
    """事件池统计：35 个事件；当前有33个事件含真拒绝，共33个真拒绝选项。"""
    events = parse_events("副本索引.md")
    with_reject = 0
    total = 0
    for name, data in events.items():
        hits = sum(1 for opt in data.get("options") or []
                   if GameEngine._is_reject_option_text(opt["text"]))
        if hits:
            with_reject += 1
            total += hits
    assert len(events) == 35
    assert with_reject == 33
    assert total == 33


# ========================================================================
# B2 副本专属道纹已进正文
# ========================================================================

def test_dungeon_daowen_are_documented_in_authoritative_source():
    """已实现副本道纹进通用正文，草案道纹留在各自副本文档。

    期望名单取自引擎，文档范围取自副本清单；不把沉沦海草案误塞进已实现正文。
    """
    from engine.dungeons import load_dungeon_manifest
    from engine.gamedata import REGION_EXCLUSIVE_DAOWEN

    # 第2批§1：第2批搬迁后副本专属条文进了《全道纹索引》对应节；
    # 已实现副本的道纹按条头 `### 名` 出现在索引中即可。section 取索引全文。
    section = open("全道纹索引.md", encoding="utf-8").read()
    statuses = {entry.name: entry.status
                for entry in load_dungeon_manifest(Path("副本索引.md"))}

    expected = sorted({name for names in REGION_EXCLUSIVE_DAOWEN.values()
                       for name in names})
    assert expected, "引擎没有登记任何副本专属道纹，名单来源可能已改名"
    for region, names in REGION_EXCLUSIVE_DAOWEN.items():
        if statuses[region] == "已实现":
            for name in names:
                assert f"### {name}\n" in section, f"索引缺少已实现副本道纹【{name}】条头"
        else:
            draft = (Path("副本") / f"{region}.md").read_text(encoding="utf-8")
            for name in names:
                assert re.search(rf"^\d+\.{re.escape(name)}X", draft, re.M), \
                    f"{region}草案缺少道纹【{name}】定义"

    # 已删除的道纹不得以**生效条文**的形式残留：删除注记（- ~~【X】~~）允许保留，
    # 但活条文会让人以为它还能用。
    for name in ("镇尸", "尸爆", "爆裂", "活血"):
        live = [ln for ln in section.split("\n")
                if f"【{name}】" in ln and not ln.lstrip().startswith("- ~~")]
        assert not live, f"已删除的【{name}】在正文中仍是生效条文: {live}"


# ========================================================================
# B4 命零属性点公式禁止改写
# ========================================================================

def _engine_with_dead_monster(tmp_path, hp=200, daowen=("杀伐",), **mods):
    e = GameEngine(db_path=str(tmp_path / "b4.db"), rng_seed=5)
    e.execute_action("setup_attributes", {"blood_points": 11, 
                                          "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    e.execute_action("setup_choose_region", {"region": "罪孽都市"})
    foe = Entity(name="靶怪", entity_type="怪物", blood_limit=hp, current_hp=hp,
                 )
    foe.battle_start_blood_limit = hp
    for name in daowen:
        foe.dao_wen[name] = DaoWenInstance(
            DaoWen(name=name, formula="", cost_type="消耗",
                   cost_formula="X", effect_formula=""), x_value=1)
    foe.is_alive = False
    e.state.enemies.append(foe)
    e.state.phase = "in_combat"
    e.state.combat_subphase = "player_actions"
    e.state.event_modifiers.update(mods)
    e.combat._grant_kill_reward(foe, e.state.player)  # 击杀者当场获得
    return e


def test_shard_formula_never_scaled_by_event_modifiers(tmp_path):
    """arena_double_loot 不得乘进命零公式，只能作为独立奖金另发。"""
    import math
    base = _engine_with_dead_monster(tmp_path)
    r = base.execute_action("battle_end", {})
    assert r["success"], r
    # 2026-12-21 用户裁定：命零公式＝败者 20% 属性点（面板折算，向上取整）
    formula = math.ceil(200 / 6) * 0.2
    formula = math.ceil(formula)
    assert r["result"]["attribute_point_reward"] == formula
    assert r["result"]["event_bonus_attribute_points"] == 0

    doubled = _engine_with_dead_monster(tmp_path, arena_double_loot=True)
    r2 = doubled.execute_action("battle_end", {})
    assert r2["success"], r2
    # 公式本身不变，翻倍的是另发的「角斗场奖金」
    assert r2["result"]["attribute_point_reward"] == formula, "命零公式被改写了"
    assert r2["result"]["event_bonus_attribute_points"] == formula
    assert any(b["name"] == "角斗场奖金" for b in r2["result"]["event_bonuses"])


def test_bounty_paid_as_separate_line_item(tmp_path):
    """通缉悬赏金的 30 属性点是独立奖金，不并入命零公式。"""
    import math
    e = _engine_with_dead_monster(tmp_path, bounty_reward=30)
    r = e.execute_action("battle_end", {})
    assert r["success"], r
    formula = math.ceil(math.ceil(200 / 6) * 0.2)   # 败者 20% 属性点（2026-12-21）
    assert r["result"]["attribute_point_reward"] == formula
    assert r["result"]["event_bonus_attribute_points"] == 30
    assert any(b["name"] == "悬赏金" for b in r["result"]["event_bonuses"])


# ========================================================================
# B5 死斗守擂侧（怪物）出手预算封顶
# ========================================================================

def test_duel_monster_defender_is_capped_not_unlimited(tmp_path):
    """所有角色基础1出手；怪物同样封顶，不得无限出手（通用预算规则）。

    夹具给怪物【疯狂】+1（预算 2）：同一回合内攻击次数必须被预算封顶，不能无限出手。最终死斗已删除，本条按通用战斗验证。
    """
    from tests.attack_support import resolve_yinyang, arm_attacker

    ch = GameEngine(autosave=False)
    player = Entity("挑战者", "轮回者", blood_limit=60, current_hp=60,
                    mana_limit=20, current_mana=20)
    mob = Entity(name="守擂怪物", entity_type="怪物", blood_limit=9999,
                 current_hp=9999, mana_limit=20, current_mana=20)
    from engine.models import GameState
    ch.state = GameState(player=player, enemies=[mob])
    ch.combat.state = ch.state
    ch.state.phase = "in_combat"
    ch.state.combat_subphase = "player_actions"
    arm_attacker(mob)  # 【太极】＋预算 2 → 恰能攻击 1 次
    arm_attacker(player)
    budget = ch._action_budget_of(mob)
    assert budget == 2, "怪物与其他角色一样：基础 1 出手＋【疯狂】+1"

    acted = 0
    round0 = ch.state.current_round
    for _ in range(4):
        if ch.state.current_round != round0:
            break  # 已进入下一回合（预算重置是合法的）：只数同一回合内的攻击
        ch.state.turn_side = "opponent_side"  # 通用交替出手：轮到敌方时怪物行动
        if resolve_yinyang(ch, mob.name, [], arm=False)["success"]:
            acted += 1
    # 夹具常数 ATTACK_ACTION_COST=2 是旧攻击口径的近似；引擎太极当前每次付 1 出手，
    # 本条只锁「预算封顶」契约：同一回合内攻击次数有限、预算用满后继续攻击必被拒。
    assert acted >= 1, f"守擂怪物同一回合应能攻击，实际 {acted}"
    assert mob.actions_used_this_round >= budget, "预算必须被用满封顶，不得无限出手"
    ch.state.turn_side = "opponent_side"
    again = resolve_yinyang(ch, mob.name, [], arm=False)
    assert not again["success"], f"预算用满后应拒绝继续攻击，实际 {again}"

# ========================================================================
# D1 血炼周天内置流程（再生+燃命）/ 血溅五步已删除
# ========================================================================

def test_blood_cycle_spell_has_builtin_flow(tmp_path):
    e = GameEngine(db_path=str(tmp_path / "d1.db"), rng_seed=1)
    flow = e.combat.SPELL_FLOWS.get("血炼周天")
    assert flow is not None, "血炼周天缺内置流程"
    # 第三批§2：无限循环合法——血炼周天是无界循环，不再声明 10000 次上限。
    assert flow.get("loop") is True
    assert flow.get("declared_iterations") is None
    daowen = [e.combat._step_daowen(s) for s in flow["steps"]]
    assert daowen == ["再生", "燃命"], daowen
    assert e.SPELL_REGISTRY.get("血炼周天") == ["再生", "燃命"]


def test_blood_splash_removed_from_death_book():
    book = open("死者之书.md", encoding="utf-8").read()
    index = open("法术索引.md", encoding="utf-8").read()
    assert "血溅五步" not in book, "血溅五步应已从《死者之书》删除"
    assert "血溅五步" not in index, "血溅五步应已从《法术索引》删除"


# ========================================================================
# 旧「唯一」支付义项已删除；现行唯一是使用历史禁令，由 resource_daowen 测试覆盖
# ========================================================================

def test_legacy_unique_cost_type_is_retired():
    from engine.enums import SPECIAL_COST_TYPES
    assert "UNIQUE" not in CostType.__members__
    assert SPECIAL_COST_TYPES == {"枯竭", "失忆", "异变", "冷却"}
