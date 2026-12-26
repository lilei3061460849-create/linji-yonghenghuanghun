"""资源设计标准的机械护栏（落地）。

道纹和遗物的类型定义与结构写在《规则正文》「基础定义」；《AI_EXPERIENCE.md》只保留新增资源资格与资源转换标准：

- **新增资源资格**：新增道纹、无耐久遗物，必须实现现有资源无论如何组合都无法实现的效果；有耐久的遗物不受此限制。
- **资源转换标准**：凡是不符合自身类型定义的资源，应转换为其他符合其自身定义的资源类型。

本文件只做「能机械判定」的那部分。设计层判断（是否真的独一无二、触发时机是否自洽）
留给 DM 与评审，不在此处伪造通过。

两类债务快照（X 变量、触发时机）用「当前已知集合相等」写法：修好一件必须同步缩小集合，
新增违例会让测试直接失败。对应待办见 GitHub Issue，不在本文件写日期流水账。
"""
from __future__ import annotations

import inspect
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine, OUT_OF_COMBAT_DAOWEN  # noqa: E402
from engine.daowen import DaoWenEngine  # noqa: E402
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ITEM_INDEX = ROOT / "物品索引.md"
RULES_TEXT = ROOT / "规则正文.md"
KNOWLEDGE = ROOT / "AI_EXPERIENCE.md"

# 「X 不影响任何效果字段」的已知例外。
# 【真理】的 X＝陈述句数（truth_sentences）；2026-11-17 用户裁定禁言不是【真理】的
# 效果，旧 silence_rounds 字段随之删除，X 不再同时抬高"无法开口回合数"。
# 2026-12-21：铸盾（格挡量=timed_shield，随X变化）、看破（持续=duration，随X变化）均已按原话落地，
# 不再属于「X 不影响任何效果字段」的例外。
# Q02：扭曲条文改为 X 不缩放（只改条文不改代码），故登记为已知例外。
X_DOES_NOT_SCALE: set[str] = {"扭曲"}

# 遗物条文中出现 X 变量的已知违例。「遗物彻底重做、不保留原效果」
# 后，血族/龙族/鲛族/事件/草案共 13 件全部改为无 X，违例清空。此集合保持为空：
# 新增任何带 X 的遗物都会让快照测试立刻失败（遗物一律无 X）。
RELIC_X_DEBT: set[tuple[str, str]] = {
    ("副本专属遗物", "染血嫁衣"),  # Q16 新口径：D 取最近平方得X、发动阴阳X，X 为条文定义变量
}

# 遗物条文没有可识别触发时机的已知违例。同日重做后 13 件均补齐触发时机，清空同上。
# 2026-11-07 用户新版条目登记两件常驻例外：【不离】（所有角色无法离场）与
# 【孤独的王】（按场上其他角色数缩放三限）均为持续生效的 standing 效果，
# 没有离散触发时点，故条文不含时机词；若日后改写出时机表述，从此集合移除。
RELIC_TRIGGER_DEBT: set[tuple[str, str]] = {
    ("荒疫古城遗物（草案）", "原初之水"),  # 仅有待补全占位，不擅定效果（第2批Q25移入草案区）。
    ("荒疫古城遗物（草案）", "原初之泉"),
    ("尚未开放的副本遗物", "不离"),
    ("尚未开放的副本遗物", "孤独的王"),
}

TRIGGER_TOKENS = (
    "战始", "战终", "回始", "回终", "敌回始", "敌回终", "回合结束", "每回合",
    "每次", "每当", "时", "前", "后", "即将", "进入", "获得", "失去", "受到",
    "造成", "选择", "死亡", "命零", "闪避", "出手", "行动",
)


def _relic_entries() -> list[tuple[str, str, str]]:
    """从《物品索引》取 (章节简称, 名称, 首行效果文本)；只取标题含「遗物」的章节。"""
    entries: list[tuple[str, str, str]] = []
    section = ""
    name = ""
    body: list[str] = []

    def flush() -> None:
        nonlocal name, body
        if name and "遗物" in section:
            first = next((ln.strip() for ln in body
                          if ln.strip() and not ln.strip().startswith(">")), "")
            entries.append((section, name, first))
        name, body = "", []

    for line in ITEM_INDEX.read_text(encoding="utf-8").splitlines():
        heading = re.match(r"^##\s+(.*)", line)
        if heading:
            flush()
            section = heading.group(1).strip()
            continue
        sub = re.match(r"^###\s+(.*)", line)
        if sub:
            flush()
            name = sub.group(1).strip()
            continue
        if name:
            body.append(line)
    flush()
    return entries


def _grant(engine, names: list[str]) -> None:
    for n in names:
        engine.state.player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


@pytest.fixture(scope="module")
def engine() -> GameEngine:
    eng = GameEngine(rng_seed=42)
    eng.execute_action("setup_attributes",
                       {"blood_points": 11,  "mana_points": 8})
    finish_initial_daowen(eng)
    eng.state.current_region = "罪孽都市"
    eng.state.relics = []
    return eng


# ==================== 道纹：名称二字 ====================

def test_every_registered_daowen_name_is_exactly_two_chars():
    """道纹名单有且仅有二字；注册表与派生索引必须同时满足。"""
    DaoWenEngine.register_all()
    bad = [n for n in DaoWenEngine._registry if len(n) != 2]
    assert bad == [], f"道纹名必须二字：{bad}"

    index = (ROOT / "全道纹索引.md").read_text(encoding="utf-8")
    names = set()
    for line in index.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells and re.fullmatch(r"[\u4e00-\u9fff]{1,6}", cells[0]) and cells[0] not in {"道纹", "名称"}:
            names.add(cells[0])
    assert names, "未从 全道纹索引.md 解析出道纹名"
    bad = sorted(n for n in names if len(n) != 2)
    assert bad == [], f"索引里出现非二字道纹：{bad}"


# ==================== 道纹：X 必须改变强度、持续时间或目标数量 ====================

# 只有这些字段代表已经识别的实际结算量/效果规模。摘要、目标对象、选择索引、
# 资源支付、内部元数据即使随 X 变化，也不能单独证明 X 有效。
X_EFFECT_FIELDS = {
    "action_cost_penalty", "attack_actions", "attack_bonus", "attack_count_to_speed_limit",
    "attack_power_to_mana_limit", "attack_reduction", "bizhong_gain",
    "blood_pact_multiplier", "block_target_rounds", "borrow_daowen_count",
    "catalysis_count", "consumable_destroy_threshold", "consumable_durability_gain",
    "consumable_durability_loss", "consumable_effect_multiplier", "consumable_forge_uses",
    "corpse_copies", "creation_attack_count", "creation_attack_power",
    "creation_mana_limit", "creation_blood_limit",
    "damage", "target_damage", "others_life_loss", "total_damage", "delay_rounds", "diaoling_threshold",
    "duration", "extend_duration", "extra_target_rounds", "fake_attribute_points",
    "fragile_repeats", "freeze_count", "heal_accumulation_doublings", "hits",
    # 2026-12-07：【破碎】复制次数（每次伤害额外复制X次）、【逃离】层数（X层）。
    "damage_copy_times", "escape_layers",
    "hunger_blood_limit", "infect_daowen_count", "infect_daowen_names",
    "item_steal", "mana_gain", "manipulation_uses", "map_illusions",
    "map_terrain_count", "mark_targets", "merge_creations", "preserve_daowen_changes",
    "purified_layers", "recast_max", "recast_min", "reforge_discovery_uses",
    "relic_discovery", "relic_disable", "relic_enable", "relic_names", "relic_steal",
    "revive_count",
    "remove_status_count", "replay_numeric", "attribute_point_burn", "attribute_point_gain",
    "share_slots", "shelter_charges", "speed_boost", "parry_charges",
    "summon_creations", "tamper_activations", "target_heal",
    "target_life_loss", "targets", "temp_hp", "transfer_daowen_count",
    "transfer_daowen_names", "transfer_status_count", "truth_sentences",
    "convert_cost_layers", "cost_reductions", "layers", "demand_amount",
    "discover_daowen", "mana_gain",
    # 2026-12-10：化力=抵消次数，明灭=切换遗物件数（均随X缩放）。
    "negate_charges", "relic_toggle",
    # 2026-12-21：格挡=本次赋予的持续1格挡点数（X点格挡抵消X点【伤害】，随X缩放）。
    "timed_shield",
}


def test_daowen_x_scales_strength_duration_or_target_count():
    """X 必须改变已识别的实际效果字段；成本、摘要、索引和内部元数据不算。"""
    DaoWenEngine.register_all()
    flat = []
    for name in sorted(DaoWenEngine._registry):
        kwargs = {"cost_choices": [{"type": "异变"}]} if name == "净化" else {}
        kwargs["target"] = Entity("审查靶", "怪物", blood_limit=100, current_hp=100,
                                  mana_limit=100, current_mana=100)
        # 【聚能】的效果与施法者的[法限]挂钩（法限10X%），不给 caster 就永远是 0，
        # X 看起来"不影响效果"。凡是签名收 caster 的道纹都传入同一个靶实体，
        # 这样 X 的缩放能被真实观察到，而不是被夹具抹平。
        if "caster" in inspect.signature(DaoWenEngine._registry[name]).parameters:
            kwargs["caster"] = kwargs["target"]
        # 【聚能】（2026-12-02）的效果＝20X%×属性点：不给属性点就永远是 0，X 看起来不缩放。
        if "attribute_points" in inspect.signature(DaoWenEngine._registry[name]).parameters:
            kwargs["attribute_points"] = 10
        if name == "净化":
            kwargs["target"].mutation_count = 100
        low = DaoWenEngine.resolve(name, 1, **kwargs)
        high = DaoWenEngine.resolve(name, 3, **kwargs)
        changed_effects = {
            key for key in X_EFFECT_FIELDS
            if low.get(key) != high.get(key)
        }
        if not changed_effects:
            flat.append(name)
    assert set(flat) == X_DOES_NOT_SCALE, (
        f"X 不改变强度/持续时间/目标数量的道纹集合应与已知例外一致："
        f"实际 {sorted(flat)}，已知 {sorted(X_DOES_NOT_SCALE)}")


def test_wave_x_is_explicitly_counted_as_target_scaling():
    """【波及】的 X 增加目标数量，属于现行基础定义允许的缩放维度。"""
    low = DaoWenEngine.resolve("波及", 1)
    high = DaoWenEngine.resolve("波及", 3)
    assert low.get("mark_targets") == 1
    assert high.get("mark_targets") == 3
    assert "mark_targets" in X_EFFECT_FIELDS


# ==================== 道纹：局外发动须明示 ====================

def test_out_of_combat_daowen_whitelist_is_explicit():
    """默认局内；已转为消耗品的逆命筹不再占用道纹局外发动白名单。"""
    assert OUT_OF_COMBAT_DAOWEN == frozenset({"真理", "唤潮", "蜃景"})
    assert "消灾" not in DaoWenEngine._registry


def test_unlisted_daowen_rejected_out_of_combat_and_converted_rune_is_retired(engine):
    """边界：未明示局外的道纹被拒；已转换的消灾不再接受道纹发动入口。"""
    _grant(engine, ["杀伐"])
    engine.state.phase = "pre_battle"

    blocked = engine.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1,
          "trigger_spell_choices": {}})
    assert not blocked["success"]
    assert "局外发动须条文明示" in blocked["error"], blocked

    retired = engine.execute_action("use_daowen", {
        "daowen_name": "消灾", "x": 1,
          "trigger_spell_choices": {}})
    assert not retired["success"], retired
    engine.state.phase = "in_combat"


def test_inverse_fate_consumable_registers_one_reroll_and_spends_durability(engine):
    """逆命筹是固定耐久消耗品；使用后只为下一次随机结算增加一次重投。"""
    previous_phase = engine.state.phase
    previous_rerolls = engine.dice.rerolls_pending
    engine.state.phase = "pre_battle"
    engine.dice.set_rerolls(0)
    item = Consumable(
        name="逆命筹",
        effect="使用后使引擎下一次随机结算额外投掷一次，并以第二次结果为准",
        current_uses=1,
        max_uses=1,
    )
    engine.state.consumables.append(item)
    try:
        used = engine.execute_action("use_relic", {"name": "逆命筹"})
        assert used["success"], used
        assert item.current_uses == 0
        assert engine.dice.rerolls_pending == 1

        roll = engine.dice.auto_roll("inverse_fate_regression", [1, 2, 3],
                                     context="逆命筹回归测试")
        assert roll["rerolled"] is True
        assert engine.dice.rerolls_pending == 0
    finally:
        engine.state.consumables.remove(item)
        engine.dice.set_rerolls(previous_rerolls)
        engine.state.phase = previous_phase


# ==================== 遗物：无 X 变量 / 必有触发时机 ====================

def test_relic_pool_has_no_x_variable():
    """通用遗物池是「无 X」的标杆面，退化成含 X 会直接失败。"""
    for name, effect in GameEngine.RELIC_DEFS:
        assert not re.search(r"X", effect), f"遗物池【{name}】出现 X 变量：{effect}"


def test_relic_x_variable_debt_is_frozen():
    """耐久、被移除的持续状态以及水府份数并非道纹发动参数。"""
    hits = set()
    for section, name, effect in _relic_entries():
        text = effect.replace("耐久X", "耐久").replace("X/Y", "耐久").replace("持续X", "持续")
        if name == "归潮梭":
            text = text.replace("X份鲛绡", "鲛绡")
        if "X" in text:
            hits.add((section, name))
    assert hits == RELIC_X_DEBT, (
        f"遗物 X 违例集合变化：新增 {sorted(hits - RELIC_X_DEBT)}，"
        f"已修复 {sorted(RELIC_X_DEBT - hits)}")


def test_relic_missing_trigger_debt_is_frozen():
    """遗物必须有触发时机；2026-10-23 重做后清零，新增无时机遗物会立刻失败。"""
    missing = {(s, n) for s, n, effect in _relic_entries()
               if effect and not any(tok in effect for tok in TRIGGER_TOKENS)}
    assert missing == RELIC_TRIGGER_DEBT, (
        f"缺触发时机的遗物集合变化：新增 {sorted(missing - RELIC_TRIGGER_DEBT)}，"
        f"已修复 {sorted(RELIC_TRIGGER_DEBT - missing)}")


# ==================== 副本专属遗物：来源与普通池隔离 ====================

def test_artifact_section_exists_and_entries_are_unique():
    """副本专属遗物按来源分组，条目不得与遗物池同名重覆解释。"""
    text = ITEM_INDEX.read_text(encoding="utf-8")
    assert "\n## 副本专属遗物\n" in text
    section = text.split("\n## 副本专属遗物\n", 1)[1].split("\n## ", 1)[0]
    names = re.findall(r"^###\s+(.*)$", section, re.MULTILINE)
    assert len(names) >= 18, f"专属遗物条目过少：{names}"  # Q17 删除燃魂灯后为18件
    assert len(set(names)) == len(names)

    relic_names = {n for n, _ in GameEngine.RELIC_DEFS}
    overlap = relic_names & set(names)
    # 【煌妖幡】（旧名万魂幡）已退出 RELIC_DEFS：专属遗物与遗物池不得再有任何重名。
    assert not overlap, f"专属遗物与遗物池重名：{sorted(overlap)}"


# ==================== 消耗品：不耗出手 / 主被动均可 ====================

def test_resource_type_definitions_live_in_rules_text():
    """道纹和遗物的类型定义统一以《规则正文》为事实源，知识库只保留跨类型设计原则。"""
    rules = RULES_TEXT.read_text(encoding="utf-8")
    assert ("**道纹：**" in rules and "必有 X 变量" in rules
            and "效果强度、持续时间或目标数量" in rules)
    # F19：无触发时机边界已压成单句「需要自动时机触发的效果，由法术或遗物承载」
    assert "需要自动时机触发的效果，由法术或遗物承载" in rules
    assert "无触发时机" not in rules
    assert "**遗物：**" in rules
    assert "不得自带第二种货币" not in rules  # F5：纯删
    assert "**法器：**" not in rules and "**消耗品：**" not in rules
    assert "统一承载原遗物、法器、消耗品与残韵的物品用途" in rules
    assert "可主动使用、被动响应、自动触发或提供持续效果" in rules
    assert "主动使用遗物占1次出手，被动与自动触发不占" in rules
    assert "遗物耐久（X/Y）" in rules

    knowledge = KNOWLEDGE.read_text(encoding="utf-8")
    assert "现有资源无论如何组合都无法实现的效果" in knowledge
    assert "资源转换标准" in knowledge
    # 类型定义不得在知识库重复维护。
    assert "- **道纹：" not in knowledge
    assert "- **遗物：" not in knowledge
    assert "- **法器：" not in knowledge
    assert "- **消耗品：" not in knowledge


def test_consumable_without_registered_handler_is_rejected(engine):
    """错误输入：无处理器、且文本不含可解析效果的消耗品必须被拒绝，不得只扣耐久。"""
    from engine.models import Consumable

    engine.state.phase = "in_combat"
    item = Consumable(name="临时测试道具", effect="此处写一段没人解析得动的效果",
                      current_uses=2, max_uses=2, kind="normal")
    engine.state.consumables.append(item)
    result = engine.execute_action("use_relic", {"name": item.name})
    assert not result["success"]
    assert "没有已注册的效果处理器" in result["error"]
    assert item.current_uses == 2, "被拒绝的消耗品不得扣耐久"
    engine.state.consumables.remove(item)

# ==================== 真理：X = 陈述句数 + 局外明示 ====================

def test_zhenli_x_equals_sentence_count_and_has_no_silence():
    """真理的 X 是句数；禁言不是【真理】的效果（2026-11-17 用户裁定），不得再返回 silence_rounds。"""
    DaoWenEngine.register_all()
    one = DaoWenEngine.resolve("真理", 1)
    three = DaoWenEngine.resolve("真理", 3)
    assert one["truth_sentences"] == 1 and three["truth_sentences"] == 3
    assert "silence_rounds" not in one and "silence_rounds" not in three
    assert "无法开口" not in three["summary"] and "命零" in three["summary"]


def test_zhenli_enforces_declared_sentence_count(engine):
    """边界：提交的陈述句数必须等于 X，否则整次发动被拒。"""
    from engine.models import DaoWen, DaoWenInstance, Entity

    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.player.dao_wen["真理"] = DaoWenInstance(
        DaoWen(name="真理", formula="真理X", cost_type="冷却",
               cost_formula="2场战斗", effect_formula="X句陈述"),
        cooldown_remaining=0)
    monster = Entity(name="受讯者", entity_type="怪物", blood_limit=50, current_hp=50,
                     )
    engine.state.enemies.append(monster)

    wrong = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "x": 3, "target_ref": "enemy:0",
        "statement": "只有一句话。"})
    assert not wrong["success"]
    assert "正好3句" in wrong["error"]

    right = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "x": 3, "target_ref": "enemy:0",
        "statement": "第一句。第二句！第三句？"})
    assert right["success"], right
    assert right["result"]["sentences"] == ["第一句", "第二句", "第三句"]
    assert "silence_rounds" not in right["result"]
    interrupt = right["result"]["interrupt"]
    assert [opt["id"] for opt in interrupt["options"]] == ["truth", "lie"]
    assert interrupt["context"]["target_runtime_id"] == str(monster.runtime_id)
    engine.submit_ruling(interrupt_type="自定义", ruling_text="逐句属实")
    assert monster.is_alive, "裁定属实时目标不得命零"
    engine.state.enemies.remove(monster)


def test_zhenli_can_be_used_out_of_combat(engine):
    """局外明示：【真理】列入白名单后，局外可用 target_name 指向不在场的对象。"""
    from engine.models import DaoWen, DaoWenInstance

    engine.state.phase = "pre_battle"
    engine.state.player.dao_wen["真理"] = DaoWenInstance(
        DaoWen(name="真理", formula="真理X", cost_type="冷却",
               cost_formula="2场战斗", effect_formula="X句陈述"),
        cooldown_remaining=0)
    result = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "x": 1,
        "target_name": "过路商人", "statement": "你卖过假货"})
    assert result["success"], result
    context = result["result"]["interrupt"]["context"]
    assert context["target"] == "过路商人"
    assert context["sentences"] == ["你卖过假货"]
    engine.submit_ruling(interrupt_type="自定义", ruling_text="属实")
    engine.state.phase = "in_combat"
