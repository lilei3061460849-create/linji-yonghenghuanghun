"""37 件固定耐久被动遗物（PASSIVE_DURABILITY）的统一耐久规则与逐件真实触发验证。

口径：
- 37 件被动放在 relics（不进 state.consumables），被动生效后每次结算扣 1 点耐久；
- current_uses 到 0 后 is_depleted=True、relic_passive_works=False，被动不再生效也不再扣，
  遗物本身不销毁、enabled 不被改动；
- 性格「恐惧」被动照常生效但不扣耐久；性格「痴迷」无耐久概念、永不耗尽；
  性格「疯狂」被动途径不生效也不扣耐久。
"""
from pathlib import Path

import pytest

from engine.combat import CombatEngine
from engine.combat_events import CombatEvent, CombatEventType
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine
from engine.effect_context import make_context
from engine.mechanisms import Phase
from engine.mechanisms.registry import Mechanism
from engine.mechanisms.triggers import Trigger, TriggerBus
from engine.models import (
    MONSTER_MANA_RELIC,
    PASSIVE_DURABILITY,
    Consumable,
    Entity,
    GameState,
    Relic,
    is_pure_passive_relic,
    relic_can_manual_use,
    relic_passive_works,
)

EXPECTED_PASSIVE_DURABILITY = {
    "守夜灯": 3,
    "忘忧香": 3,
    "苍白之花": 3,
    "猩红果实": 3,
    "帮派令": 3,
    "防弹插板": 3,
    "炉心坠": 3,
    "同魂笔": 3,
    "癫狂之脑": 3,
    "衰变沙漏": 3,
    "蚀界残钟": 3,
    "寂灭面具": 3,
    "窥隙法匣": 3,
    "狂热": 3,  # 第2批Q20：遗物改名（性格「疯狂」不变）
    "痛苦的偏爱": 3,
    "焦黑发丝": 3,
    "缓厄沙漏": 5,
    "叠鳞甲": 5,
    "回锋刀": 5,
    "避风铃": 5,
    "承露盏": 5,
    "活血衣": 5,
    "增生药剂": 5,
    "灾厄轮盘": 5,
    "逆血龙鳞": 5,
    "蚀命刻尺": 5,
    "噬伤血囊": 5,
    "倍速齿轮": 5,
    "共生血囊": 5,
    "缄默面具": 5,
    "皮衣": 5,
    "负岳索": 5,
    "烙痕钉": 5,
    "血誓戒": 7,
    "无所求": 7,
    "千荆甲": 7,
    "沉重枷锁": 7,
}

DIRECT_NAMES = sorted(set(EXPECTED_PASSIVE_DURABILITY) - {"同魂笔", "无所求"})


def _arena(holder_kind="player", name="叠鳞甲", personality=""):
    state = GameState(phase="in_combat", combat_subphase="player_actions")
    player = Entity("玩家", "轮回者", blood_limit=100, current_hp=80,
                    mana_limit=50, current_mana=10)
    enemy = Entity("怪物", "怪物", blood_limit=100, current_hp=80,
                   mana_limit=20, current_mana=5)
    # 测试其它遗物时去掉怪物出厂自带的痛苦的偏爱，避免回始等全场阶段互相干扰。
    enemy.relics[:] = [r for r in enemy.relics if r.name != MONSTER_MANA_RELIC]
    friend = Entity("朋友", "朋友", blood_limit=50, current_hp=40)
    state.player = player
    state.enemies = [enemy]
    state.friends = [friend]
    state.consumables = []
    state.current_round = 2
    combat = CombatEngine(state, DiceEngine(seed=7))
    for ent in (player, enemy, friend):
        state.link_entity(ent)
    relic = Relic(name, effect="", personality=personality)
    if holder_kind == "friend":
        friend.relics.append(relic)
    elif holder_kind == "enemy":
        enemy.relics.append(relic)
    else:
        state.relics.append(relic)
    return state, combat, player, enemy, friend, relic


def _attack_ctx(source, target, amount):
    return {
        "timing": "player_action", "source": "普攻", "source_type": "attack",
        "actor": source, "target": target, "mechanic": "damage",
        "subtype": "attack", "amount": amount,
    }


def _heal_ctx(actor):
    return make_context(
        timing="player_action", source="测试回复", source_type="test",
        actor=actor, target=actor, owner=actor,
        mechanic="heal", subtype="test", amount=10, tags={"test"},
    )


# 每个触发函数返回「本次被动效果是否真的发生了」（True=发生；False=被动未生效）。
# 参数均为 (st, cb, p, e, f, r)，且每次调用对应一次该被动的真实触发结算点。
TRIGGERS = {
    "守夜灯": lambda st, cb, p, e, f, r: (
        setattr(st, "current_round", 3),
        setattr(p, "current_mana", 0),
        cb._dispatch_phase(Phase.ROUND_INCREASE, target=p),
        p.current_mana == 3,
    )[-1],
    "忘忧香": lambda st, cb, p, e, f, r: (
        setattr(p, "current_hp", 100),
        setattr(p, "shield", 0),
        st.apply_heal(p, 6, ctx=_heal_ctx(p)),
        p.shield == 6,
    )[-1],
    "苍白之花": lambda st, cb, p, e, f, r: (
        setattr(p, "mana_limit", 10),
        setattr(p, "current_mana", 10),
        p.gain_mana(5),
        p.current_mana == 15,
    )[-1],
    "猩红果实": lambda st, cb, p, e, f, r: (
        setattr(p, "blood_limit", 100),
        setattr(p, "current_hp", 100),
        st.apply_heal(p, 10, ctx=_heal_ctx(p)),
        p.current_hp == 110,
    )[-1],
    "帮派令": lambda st, cb, p, e, f, r: (
        cb._dispatch_phase(Phase.BATTLE_START, target=p),
        p.has_status("洗劫"),
    )[-1],
    "防弹插板": lambda st, cb, p, e, f, r: (
        setattr(f, "shield", 0),
        cb._dispatch_phase(Phase.BATTLE_START_AFTER_CHOICES, target=f),
        f.shield == 15,
    )[-1],
    "炉心坠": lambda st, cb, p, e, f, r: (
        st.consumables.append(Consumable(
            "衰老龙心", "", 3, 3, kind="dragon_heart", dragon_heart_type="衰老")),
        cb.process_relics("battle_start", {"relic_choices": {"炉心坠": {"heart_name": "衰老龙心"}}}),
        st.consumables[-1].current_uses == 13,
    )[-1],
    "癫狂之脑": lambda st, cb, p, e, f, r: (
        setattr(p, "blood_limit", 200),
        setattr(p, "current_hp", 200),
        setattr(p, "shield", 0),
        cb._apply_hostile_damage(p, 6, "普通", source=e, ctx=_attack_ctx(e, p, 6)),
        200 - p.current_hp == 12,
    )[-1],
    "衰变沙漏": lambda st, cb, p, e, f, r: (
        setattr(e, "current_hp", 80),
        cb._apply_daowen_effect_impl(
            "杀伐", DaoWenEngine.resolve("杀伐", 2, target=e, caster=p), p, e),
        80 - e.current_hp == 1,
    )[-1],
    "蚀界残钟": lambda st, cb, p, e, f, r: (
        setattr(st, "current_round", 3),
        setattr(e, "current_mana", 5),
        setattr(e, "blood_limit", 80),
        cb.round_end(),
        80 - e.blood_limit == 15,
    )[-1],
    "寂灭面具": lambda st, cb, p, e, f, r: _jimi_suppressed(st, cb, p, e),
    "窥隙法匣": lambda st, cb, p, e, f, r: (
        setattr(p, "mana_limit", 50),
        setattr(p, "current_mana", 0),
        setattr(p, "_kuixi_pending_mana", 10),
        cb.round_start(),
        p.current_mana == 10,
    )[-1],
    "狂热": lambda st, cb, p, e, f, r: (
        cb.round_start(),
        cb.single_round_action_count(p) == max(0, p.action_count) + 1,
    )[-1],
    "痛苦的偏爱": lambda st, cb, p, e, f, r: (
        setattr(e, "mana_limit", 8),
        setattr(e, "current_mana", 0),
        cb.round_start(),
        e.current_mana == 8,
    )[-1],
    "焦黑发丝": lambda st, cb, p, e, f, r: (
        setattr(p, "mana_limit", 50),
        setattr(p, "current_mana", 0),
        setattr(e, "current_hp", 10),
        cb._apply_hostile_damage(e, 50, source=p),
        # 第2批§2乙：普通归零延迟到下回始命零，焦黑发丝那时触发
        cb.round_start(),
        not e.is_alive and p.current_mana == 2,
    )[-1],
    "缓厄沙漏": lambda st, cb, p, e, f, r: (
        setattr(p, "deferred_damage", []),
        cb._apply_hostile_damage(p, 10, source=e),
        sum(int(d.get("amount", 0)) for d in p.deferred_damage) == 5,
    )[-1],
    "叠鳞甲": lambda st, cb, p, e, f, r: (
        setattr(p, "shield", 0),
        setattr(p, "current_hp", 80),
        cb._apply_hostile_damage(p, 5, source=e),
        80 - p.current_hp == 4,
    )[-1],
    "回锋刀": lambda st, cb, p, e, f, r: (
        setattr(p, "mana_limit", 20),
        setattr(p, "current_mana", 5),
        setattr(e, "current_hp", 100),
        cb.process_relics("round_start", {"relic_choices": {"回锋刀": {"enemy_index": 0}}}),
        100 - e.current_hp == 45,
    )[-1],
    "避风铃": lambda st, cb, p, e, f, r: (
        setattr(p, "current_mana", 5),
        setattr(p, "shield", 0),
        cb.pay_numeric_cost(p, "法力", 5),
        p.current_mana == 0 and p.shield == 15,
    )[-1],
    "承露盏": lambda st, cb, p, e, f, r: (
        setattr(p, "mana_limit", 50),
        setattr(p, "current_mana", 0),
        cb._apply_hostile_damage(p, 10, source=e),
        p.current_mana == 1,
    )[-1],
    "活血衣": lambda st, cb, p, e, f, r: (
        setattr(p, "shield", 0),
        setattr(p, "current_hp", 80),
        cb._apply_hostile_damage(p, 10, "普通", source=e, ctx=_attack_ctx(e, p, 10)),
        80 - p.current_hp == 5,
    )[-1],
    "增生药剂": lambda st, cb, p, e, f, r: (
        setattr(p, "shield", 0),
        setattr(p, "current_hp", 80),
        cb._apply_hostile_damage(
            p, 10, "普通", source=p,
            ctx={"timing": "player_action", "source": "自伤", "tags": ["self_damage"]}),
        p.current_hp == 80,
    )[-1],
    "灾厄轮盘": lambda st, cb, p, e, f, r: (
        setattr(st, "friends", []),
        setattr(p, "current_hp", 80),
        setattr(e, "current_hp", 80),
        cb._dispatch_phase(Phase.ROUND_START_SETTLE, target=p),
        160 - (p.current_hp + e.current_hp) > 0,
    )[-1],
    "逆血龙鳞": lambda st, cb, p, e, f, r: (
        cb._raw_hp_loss(p, 4),
        setattr(e, "current_hp", 80),
        setattr(e, "shield", 0),
        cb._apply_hostile_damage(e, 3, source=p),
        80 - e.current_hp == 7,
    )[-1],
    "蚀命刻尺": lambda st, cb, p, e, f, r: (
        setattr(e, "blood_limit", 100),
        cb._apply_hostile_damage(e, 5, source=p),
        100 - e.blood_limit == 1,
    )[-1],
    "噬伤血囊": lambda st, cb, p, e, f, r: (
        setattr(p, "current_hp", 50),
        cb._apply_hostile_damage(e, 15, source=p),
        p.current_hp == 53,
    )[-1],
    "倍速齿轮": lambda st, cb, p, e, f, r: (
        setattr(p, "mana_limit", 20),
        setattr(p, "current_mana", 0),
        p.gain_mana(3),
        p.current_mana == 6,
    )[-1],
    "共生血囊": lambda st, cb, p, e, f, r: _gongsheng_heal(st, cb, p, e),
    "缄默面具": lambda st, cb, p, e, f, r: (
        cb._dispatch_phase(Phase.BATTLE_START, target=p),
        setattr(p, "mana_limit", p.mana_limit + 5),
        p.mana_limit == 60,
    )[-1],
    "皮衣": lambda st, cb, p, e, f, r: (
        setattr(p, "_hp_loss_events", [{"amount": 7}]),
        cb._dispatch_phase_all(Phase.ROUND_END_TRACKING, [p]),
        setattr(p, "shield", 0),
        cb._dispatch_phase(Phase.ROUND_START_PREPARE, target=p),
        p.shield == 7,
    )[-1],
    "负岳索": lambda st, cb, p, e, f, r: (
        cb.process_relics("battle_start", {"relic_choices": {"负岳索": {"target_ref": "friend:0"}}}),
        setattr(p, "current_hp", 50),
        setattr(f, "shield", 0),
        cb._apply_hostile_damage(f, 6, source=e),
        p.current_hp == 56,
    )[-1],
    "烙痕钉": lambda st, cb, p, e, f, r: (
        cb.process_relics("battle_start", {"relic_choices": {"烙痕钉": {"target_ref": "enemy:0"}}}),
        setattr(e, "current_hp", 80),
        cb._pay_bleed_cost(p, 2),
        80 - e.current_hp == 10,
    )[-1],
    "血誓戒": lambda st, cb, p, e, f, r: (
        setattr(p, "blood_oath_used_this_round", False),
        setattr(p, "shield", 0),
        cb._pay_bleed_cost(p, 4, cost_context={
            "timing": "player_action", "mechanic": "cost", "subtype": "bleed",
            "tags": ["active_payment"],
        }),
        p.shield == 4,
    )[-1],
    "千荆甲": lambda st, cb, p, e, f, r: (
        setattr(p, "shield", 0),
        setattr(e, "current_hp", 80),
        cb._apply_hostile_damage(p, 8, "普通", source=e, ctx=_attack_ctx(e, p, 8)),
        80 - e.current_hp == 8,
    )[-1],
    "沉重枷锁": lambda st, cb, p, e, f, r: (
        cb.note_target_lock(e, p),
        setattr(e, "actions_used_this_round", 0),
        setattr(e, "heavy_shackles_action_penalty", 0),
        cb.resolve_heavy_shackles_on_skip(p),
        getattr(e, "heavy_shackles_action_penalty", 0) == 1,
    )[-1],
}


def _jimi_suppressed(st, cb, p, e):
    bus = TriggerBus()
    probe = Mechanism(
        name="命零触发监听探针",
        when=Trigger.event(CombatEventType.ENTITY_DIED),
        target=None,
        effect=lambda ctx, targets: {"fired": True},
        priority=10,
    )
    bus.register(probe)
    event = CombatEvent(event_type=CombatEventType.ENTITY_DIED, target_name=e.name)
    out = bus.dispatch(event, cb, target=e)
    # 寂灭面具生效＝阻止命零时点的触发型效果（out == []）。
    return out == []


def _gongsheng_heal(st, cb, p, e):
    clone = Entity("持有者·造物", "朋友", blood_limit=30, current_hp=10,
                   mana_limit=10, current_mana=5)
    clone.copy_creator_runtime_id = p.runtime_id
    st.temp_friends = [clone]
    st.link_entity(clone)
    setattr(e, "current_hp", 80)
    cb._apply_hostile_damage(e, 10, source=clone)
    return clone.current_hp == 20


def _holder_of(st, name, r):
    if name == "防弹插板":
        return st.friends[0]
    if name == "痛苦的偏爱":
        return st.enemies[0]
    return st.player


def _owner_list(st, holder, r):
    # state.relics 属于玩家本局遗物池；朋友/怪物随身携带的在 entity.relics。
    if holder is st.player:
        return st.relics
    return holder.relics


def test_table_has_exact_37_items_and_expected_values():
    assert PASSIVE_DURABILITY == EXPECTED_PASSIVE_DURABILITY
    assert len(PASSIVE_DURABILITY) == 37


def test_item_index_has_matching_fixed_durability_lines_for_all_37():
    lines = Path("物品索引.md").read_text(encoding="utf-8").splitlines()
    found = {}
    current = None
    for line in lines:
        if line.startswith("### "):
            current = line[4:].strip()
        elif line.startswith("## "):
            current = None
        elif line.strip().startswith("> 固定耐久：") and current:
            found[current] = int(line.split("：", 1)[1].strip())
    assert found == EXPECTED_PASSIVE_DURABILITY


def test_relic_init_places_37_in_relics_with_full_durability_and_pure_passive():
    st = GameState()
    p = Entity("P", "轮回者")
    st.player = p
    for name, durability in EXPECTED_PASSIVE_DURABILITY.items():
        r = Relic(name, "被动效果", current_uses=durability, max_uses=durability)
        assert (r.current_uses, r.max_uses) == (durability, durability)
        assert not r.is_depleted
        assert relic_passive_works(r)
        assert is_pure_passive_relic(r)
        assert not relic_can_manual_use(r)
        st.relics.append(r)
    assert st.consumables == []
    non_durable_ids = {id(x) for x in st.held_relics(st.player, durable=False)}
    durable_ids = {id(x) for x in st.held_relics(st.player, durable=True)}
    for r in st.relics:
        assert id(r) in non_durable_ids
        assert id(r) not in durable_ids


@pytest.mark.parametrize("name", DIRECT_NAMES)
def test_each_fixed_passive_triggers_and_consumes_one_durability(name):
    holder_kind = "friend" if name == "防弹插板" else (
        "enemy" if name == "痛苦的偏爱" else "player")
    st, cb, p, e, f, r = _arena(holder_kind=holder_kind, name=name)
    full = EXPECTED_PASSIVE_DURABILITY[name]
    assert r.current_uses == full and r.max_uses == full
    DaoWenEngine.register_all()

    effect_happened = TRIGGERS[name](st, cb, p, e, f, r)

    holder = _holder_of(st, name, r)
    assert effect_happened, f"{name} 被动未按预期生效"
    assert r.current_uses == full - 1, f"{name} 触发一次应扣 1 点耐久"
    assert r in _owner_list(st, holder, r)


@pytest.mark.parametrize("name", DIRECT_NAMES)
def test_each_fixed_passive_stops_working_at_zero_without_destruction(name):
    holder_kind = "friend" if name == "防弹插板" else (
        "enemy" if name == "痛苦的偏爱" else "player")
    st, cb, p, e, f, r = _arena(holder_kind=holder_kind, name=name)
    r.current_uses = 0
    DaoWenEngine.register_all()

    assert r.is_depleted
    assert not relic_passive_works(r)
    assert not st._relic_active(_holder_of(st, name, r), name)

    effect_happened = TRIGGERS[name](st, cb, p, e, f, r)

    holder = _holder_of(st, name, r)
    assert not effect_happened, f"{name} 耗尽后被动仍生效"
    assert r.current_uses == 0
    assert r.enabled is True
    assert r in _owner_list(st, holder, r), f"{name} 耗尽后被销毁移出列表"


@pytest.mark.parametrize("name", DIRECT_NAMES)
@pytest.mark.parametrize("personality", ["恐惧", "痴迷"])
def test_fear_and_fanaticism_personalities_do_not_consume_durability(name, personality):
    holder_kind = "friend" if name == "防弹插板" else (
        "enemy" if name == "痛苦的偏爱" else "player")
    st, cb, p, e, f, r = _arena(holder_kind=holder_kind, name=name, personality=personality)
    full = EXPECTED_PASSIVE_DURABILITY[name]
    DaoWenEngine.register_all()

    if personality == "恐惧":
        assert r.current_uses == full
        expected_after = full
    else:
        assert r.current_uses is None and r.max_uses is None
        expected_after = None
    assert relic_passive_works(r)

    effect_happened = TRIGGERS[name](st, cb, p, e, f, r)

    assert effect_happened, f"{name} 性格{personality} 下被动应照常生效"
    assert r.current_uses == expected_after
    assert not r.is_depleted


def test_crazy_personality_disables_passive_path():
    # 性格疯狂关闭被动途径；同时确认纯被动不会因此获得手动使用资格。
    r = Relic("叠鳞甲", "你受到的所有伤害-1，最低为0。", personality="疯狂")
    assert not relic_passive_works(r)
    assert not relic_can_manual_use(r)


def test_mid_battle_depletion_after_partial_use(name="血誓戒"):
    st, cb, p, e, f, r = _arena(name="血誓戒")
    full = EXPECTED_PASSIVE_DURABILITY["血誓戒"]
    assert r.current_uses == full
    # 先触发满一次正常扣减
    assert TRIGGERS["血誓戒"](st, cb, p, e, f, r)
    assert r.current_uses == full - 1
    # 耗尽剩余次数：仍应只在真实生效时扣，扣到 0 后失效
    r.current_uses = 1
    assert TRIGGERS["血誓戒"](st, cb, p, e, f, r)
    assert r.current_uses == 0
    assert not TRIGGERS["血誓戒"](st, cb, p, e, f, r)
    assert r in st.relics


def _bare_engine():
    from engine.api import GameEngine

    eng = GameEngine.__new__(GameEngine)
    st = GameState(phase="in_combat", combat_subphase="player_actions")
    p = Entity("玩家", "轮回者", blood_limit=100, current_hp=80)
    st.player = p
    eng.state = st
    eng.combat = CombatEngine(st, DiceEngine(seed=1))
    return eng


def test_manual_use_of_37_via_use_relic_is_refused_as_passive():
    eng = _bare_engine()
    st = eng.state
    r = Relic("叠鳞甲", "你受到的所有伤害-1，最低为0。")
    st.relics.append(r)
    res = eng._use_held_relic({"name": "叠鳞甲"}, st.player)
    assert res["success"] is False
    assert "被动触发型" in res["error"] and "被动" in res["error"]
    assert r.current_uses == 5 and r in st.relics

    # _use_relic_effect 层同样给出「被动触发型」拒绝文案。
    res2 = eng._use_relic_effect(r, {}, actor=st.player)
    assert res2["success"] is False
    assert "被动触发型" in res2["error"] and "被动" in res2["error"]


def test_exhausted_manual_active_tool_reports_not_found_without_becoming_negative():
    eng = _bare_engine()
    st = eng.state
    # 非37普通主动消耗工具，max_uses=2、current_uses=0（已耗尽）。
    r = Relic("自制残烛棒", "手动获得2点法力", current_uses=0, max_uses=2)
    r.kind = "custom"
    st.relics.append(r)
    assert r.is_depleted
    res = eng._use_held_relic({"name": "自制残烛棒"}, st.player)
    assert res["success"] is False
    assert "找不到可用遗物" in res["error"]
    assert r.current_uses == 0


def test_custom_trigger_relic_is_refused_as_passive_triggered():
    from engine import custom_resources

    name = "测试专用被动触发自制遗物"
    custom_resources.register({
        "name": name, "category": "遗物", "settlement_category": "无",
        "uniqueness": "测试被动触发自制遗物专用",
        "summary": "回始获得1点法力",
        "trigger": {"kind": "phase", "key": "round_start"},
        "effects": [{"verb": "mana", "target": "self", "amount": 1}],
    })
    try:
        eng = _bare_engine()
        spec_res = custom_resources.get_relic(name)
        assert spec_res is not None
        item = Relic(name, "回始获得1点法力")
        eng.state.relics.append(item)
        out = custom_resources.use_active_relic(eng, spec_res, item, eng.state.player, {})
        assert out["success"] is False
        assert "被动触发型" in out["error"] and "被动" in out["error"]
        # 37 纯被动走 held_relics(..., durable=True) 也会被拒绝（durable 视图不含37被动）。
    finally:
        res_obj = custom_resources._REGISTRY.pop(name, None)
        if res_obj is not None and res_obj.mechanism is not None:
            from engine.mechanisms import MECHANISMS
            MECHANISMS.unregister(res_obj.mechanism.name)


def test_37_remain_in_relics_after_exhaustion_and_reload(tmp_path):
    from engine.api import GameEngine

    st = GameState(phase="in_combat", combat_subphase="player_actions")
    p = Entity("玩家", "轮回者", blood_limit=100, current_hp=80)
    st.player = p
    for name in EXPECTED_PASSIVE_DURABILITY:
        r = Relic(name, "被动")
        r.current_uses = 0
        st.relics.append(r)
    assert len(st.consumables) == 0

    eng = GameEngine.__new__(GameEngine)
    d = p.to_dict()
    d["relics"] = [r.to_dict() for r in st.relics]
    back = eng._deserialize_entity_full(d)
    assert len(back.relics) == 37
    assert len(back.consumables) == 0
    assert all(r.name in PASSIVE_DURABILITY for r in back.relics)
    assert all(r.is_depleted and r.current_uses == 0 for r in back.relics)


# ---------------------------------------------------------------------------
# 同魂笔、无所求：走完整 GameEngine 行动/事件链验证消耗与耗尽失效
# ---------------------------------------------------------------------------

def _make_tonghunbi_engine(tmp_path, current_uses, personality=""):
    from engine.api import GameEngine
    from engine.models import DaoWen, DaoWenInstance
    from tests.test_relic_fixes import finish_initial_daowen, begin_round

    eng = GameEngine(db_path=str(tmp_path / f"thb_{current_uses}_{personality}.db"), rng_seed=1)
    eng.execute_action("setup_attributes", {"blood_points": 11, "mana_points": 6})
    finish_initial_daowen(eng)
    eng.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    eng.execute_action("setup_choose_region", {"region": "罪孽都市"})
    eng.state.relics.clear()
    pen = Relic("同魂笔", "", personality=personality)
    if personality == "痴迷":
        pen.current_uses = pen.max_uses = None
    else:
        pen.current_uses = current_uses
    eng.state.relics.append(pen)
    eng.state.resonance["反转"] = 5
    eng.state.player.dao_wen["杀伐"] = DaoWenInstance(DaoWen(
        name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    eng.state.energy = 3
    eng.execute_action("battle_start", {"relic_choices": {}})
    eng.state.enemies.clear()
    foe = Entity("怪甲", "怪物", blood_limit=100, current_hp=100)
    foe.relics[:] = [r for r in foe.relics if r.name != MONSTER_MANA_RELIC]
    foe.dao_wen["脆弱"] = DaoWenInstance(DaoWen(
        name="脆弱", formula="", cost_type="异变", cost_formula="X", effect_formula=""))
    eng.state.enemies.append(foe)
    eng.state.energy = 3
    begin_round(eng)
    return eng, pen, foe


@pytest.mark.parametrize("uses", [3, 0])
def test_tonghunbi_full_and_depleted(tmp_path, uses):
    eng, pen, foe = _make_tonghunbi_engine(tmp_path, uses)
    assert pen in eng.state.relics
    assert all(p.name != "同魂笔" for p in eng.state.consumables)

    r = eng.execute_action("use_resonance", {
        "source_daowen": "杀伐", "resonance_type": "反转", "target_daowen": "再生",
        "second_target_ref": "enemy:0", "second_source_daowen": "脆弱",
    })
    assert r["success"] is True, r
    assert ("破碎" in eng.state.player.dao_wen) is (uses > 0)
    assert pen.current_uses == max(0, uses - 1)
    assert pen in eng.state.relics


@pytest.mark.parametrize("personality", ["恐惧", "痴迷"])
def test_tonghunbi_fear_and_fanaticism_do_not_consume(tmp_path, personality):
    eng, pen, foe = _make_tonghunbi_engine(tmp_path, 3, personality=personality)
    r = eng.execute_action("use_resonance", {
        "source_daowen": "杀伐", "resonance_type": "反转", "target_daowen": "再生",
        "second_target_ref": "enemy:0", "second_source_daowen": "脆弱",
    })
    assert r["success"] is True, r
    assert "破碎" in eng.state.player.dao_wen
    if personality == "恐惧":
        assert pen.current_uses == 3
    else:
        assert pen.current_uses is None
    assert not pen.is_depleted


@pytest.mark.parametrize("uses", [7, 0])
def test_wusuoqiu_full_and_depleted(tmp_path, uses):
    from tests.test_handplay_2026081311_bugs import _engine

    eng = _engine(f"wusuoqiu_dur_{uses}_{tmp_path.name}")
    ws = Relic("无所求", "")
    ws.current_uses = uses
    eng.state.relics.clear()
    eng.state.relics.append(ws)
    pool = eng.state.attribute_points

    eng.event_pool.current = "祭坛"
    r = eng.execute_action("resolve_event", {"event": "祭坛", "option_id": 2})
    assert r["success"] is True, r
    assert eng.state.attribute_points - pool == (1 if uses > 0 else 0)
    assert ws.current_uses == max(0, uses - 1)
    assert ws in eng.state.relics


@pytest.mark.parametrize("personality", ["恐惧", "痴迷"])
def test_wusuoqiu_fear_and_fanaticism_do_not_consume(tmp_path, personality):
    from tests.test_handplay_2026081311_bugs import _engine

    eng = _engine(f"wusuoqiu_per_{personality}_{tmp_path.name}")
    ws = Relic("无所求", "", personality=personality)
    if personality != "痴迷":
        ws.current_uses = 7
    eng.state.relics.clear()
    eng.state.relics.append(ws)
    pool = eng.state.attribute_points

    eng.event_pool.current = "祭坛"
    r = eng.execute_action("resolve_event", {"event": "祭坛", "option_id": 2})
    assert r["success"] is True, r
    assert eng.state.attribute_points - pool == 1
    if personality == "恐惧":
        assert ws.current_uses == 7
    else:
        assert ws.current_uses is None
