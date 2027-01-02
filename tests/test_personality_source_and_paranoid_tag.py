# 层级：规则层
"""性格只由 relic.personality 表达；tags=['偏执'] 不是偏执也不是永恒，不锁外部操作。

同时验证恐惧/痴迷/疯狂/偏执/猜疑在被动耐久与持久化上的口径。
"""
import pytest

from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine
from engine.models import (
    PASSIVE_DURABILITY,
    Entity,
    GameState,
    Relic,
    can_operate_relic,
    consume_passive_durability,
    passive_relic_instances,
    relic_can_manual_use,
    relic_passive_works,
    set_relic_personality,
    settle_suspicion_battles,
)


def _state_and_combat():
    st = GameState(phase="in_combat", combat_subphase="player_actions")
    p = Entity("玩家", "轮回者", blood_limit=100, current_hp=80,
               mana_limit=50, current_mana=10)
    st.player = p
    st.enemies = []
    st.consumables = []
    cb = CombatEngine(st, DiceEngine(seed=11))
    st.link_entity(p)
    return st, cb, p


# ---------------------------------------------------------------------------
# 1. tags=['偏执'] 不触发任何偏执或永恒限制
# ---------------------------------------------------------------------------

def test_paranoid_tag_does_not_make_eternal_or_paranoia():
    st, cb, p = _state_and_combat()
    other = Entity("外人", "轮回者", blood_limit=80, current_hp=80)
    item = Relic("孤星徽章", "被动：测试用", tags=["偏执"])
    st.relics.append(item)

    assert item.personality == ""
    assert item.eternal is False
    assert item.is_eternal is False
    assert item.name in [r.name for r in st.relics]
    # 外部操作（operator 非持有人，甚至 operator=None）不受 tags 影响：
    assert can_operate_relic(item, operator=other, holder=p) is True
    assert can_operate_relic(item, operator=None, holder=p) is True
    # 放入 37 被动里的 tags 也不影响其被动判定与扣耐久。
    ly = Relic("叠鳞甲", "你受到的所有伤害-1。", tags=["偏执"])
    assert ly.personality == ""
    assert relic_passive_works(ly)
    assert consume_passive_durability(ly) is True
    assert ly.current_uses == 4


def test_paranoid_tag_relic_can_be_stolen_and_seized():
    st, cb, p = _state_and_combat()
    thief = Entity("豪夺者", "轮回者", blood_limit=100, current_hp=100)
    item = Relic("孤星徽章", "被动：测试用", tags=["偏执"])
    st.relics.append(item)

    candidates = cb._relic_steal_candidates(p)
    assert "孤星徽章" in candidates

    got = cb._steal_one_relic(thief, p, 2, relic_name="孤星徽章")
    assert got == "孤星徽章"
    assert item not in st.relics and item in thief.relics
    assert item.personality == "" and item.tags == ["偏执"]


def test_paranoid_tag_relic_moves_to_thief_relics_when_thief_is_monster():
    st, cb, p = _state_and_combat()
    monster = Entity("怪物豪夺者", "怪物", blood_limit=60, current_hp=60)
    monster.relics[:] = []
    # 对非玩家实体操作（这里验证朋友/同伴遗物池也可被夺取；玩家本人物品池走 st.relics）
    friend = Entity("朋友", "朋友", blood_limit=50, current_hp=50)
    friend_item = Relic("友伴坠饰", "被动：测试用", tags=["偏执"])
    friend.relics.append(friend_item)
    st.friends.append(friend)

    cands = cb._relic_steal_candidates(friend)
    assert "友伴坠饰" in cands
    got = cb._steal_one_relic(monster, friend, 2, relic_name="友伴坠饰")
    assert got == "友伴坠饰"
    assert friend_item not in friend.relics
    assert friend_item in monster.relics
    assert friend_item.tags == ["偏执"] and friend_item.personality == ""


def test_paranoid_tag_relic_can_be_sealed():
    st, cb, p = _state_and_combat()
    item = Relic("孤星徽章", "被动：测试用", tags=["偏执"])
    st.relics.append(item)

    sealed_name = cb._seal_one_relic(p, 3)
    assert sealed_name == "孤星徽章"
    assert st.sealed_relics.get("孤星徽章", 0) == 3


def test_paranoid_tag_relic_allowed_in_prepare_mingmie():
    st, cb, p = _state_and_combat()
    stranger = Entity("施法者", "轮回者", blood_limit=100, current_hp=100)
    item = Relic("孤星徽章", "被动：测试用", tags=["偏执"])
    st.relics.append(item)

    x, names = cb.prepare_mingmie(stranger, p, 1, ["孤星徽章"])
    assert (x, names) == (1, ["孤星徽章"])


# ---------------------------------------------------------------------------
# 2. 真偏执 personality='偏执' 正对照：不可被外部豪夺/封印/明灭，非绑定者不可控
# ---------------------------------------------------------------------------

def test_real_paranoia_personality_rejects_non_owner_operations():
    st, cb, p = _state_and_combat()
    stranger = Entity("外人", "轮回者", blood_limit=100, current_hp=100)
    item = Relic("孤星徽章", "被动：测试用", tags=[])  # 初始没有 tags
    st.relics.append(item)
    set_relic_personality(item, "偏执", holder=p, state=st)

    # 偏执只来自 personality，eternal 字段仍为 False（is_eternal 只看 eternal）：
    assert item.personality == "偏执"
    assert item.paranoia_owner_id == p.runtime_id
    assert item.is_eternal is False

    # tags 增减都不改变偏执性质：去掉 tags 仍是偏执。
    item.tags = []
    assert can_operate_relic(item, operator=p, holder=p) is True
    assert can_operate_relic(item, operator=stranger, holder=p) is False
    assert can_operate_relic(item, operator=None, holder=p) is False

    # 不可豪夺（玩家 p 的列表是 st.relics；非玩家朋友列表单独验证）：
    assert cb._relic_steal_candidates(p) == []
    assert cb._steal_one_relic(stranger, p, 2, relic_name="孤星徽章") == ""
    assert item in st.relics

    # 不可封印：
    assert cb._seal_one_relic(p, 3) == ""
    assert "孤星徽章" not in st.sealed_relics

    # 不可明灭（非绑定主人施法被拒绝）：
    with pytest.raises(ValueError) as exc_info:
        cb.prepare_mingmie(stranger, p, 1, ["孤星徽章"])
    assert "偏执" in str(exc_info.value)

    # 绑定主人本人可以明灭：
    assert cb.prepare_mingmie(p, p, 1, ["孤星徽章"]) == (1, ["孤星徽章"])

    # 非绑定主人手动使用（即使 item.enabled=True 且非纯被动）被拒，且报错提偏执：
    # 非绑定主人对朋友持有的偏执遗物发起使用效果，会被 _use_relic_effect 拒绝。
    friend = Entity("朋友", "朋友", blood_limit=50, current_hp=50)
    fitem = Relic("孤星护符", "测试主动效果", current_uses=3, max_uses=3, personality="偏执")
    set_relic_personality(fitem, "偏执", holder=friend, state=st)
    friend.relics.append(fitem)
    st.friends.append(friend)
    from engine.api import GameEngine
    eng = GameEngine.__new__(GameEngine)
    eng.state = st
    eng.combat = cb
    out = eng._use_relic_effect(fitem, {}, actor=stranger)
    assert out["success"] is False and "偏执" in out["error"]
    assert fitem.current_uses == 3


def test_obsession_relic_cannot_be_disabled_by_mingmie():
    """【痴迷】强制启用（C6）：连持有者本人也不能用【明灭】把它关掉。"""
    st, cb, p = _state_and_combat()
    item = Relic("痴迷遗物", "效果", personality="痴迷")
    st.relics.append(item)
    set_relic_personality(item, "痴迷", holder=p, state=st)
    assert item.enabled is True
    with pytest.raises(ValueError) as exc_info:
        cb.prepare_mingmie(p, p, 1, ["痴迷遗物"])
    assert "痴迷" in str(exc_info.value)
    # 非痴迷遗物照常可切换
    ordinary = Relic("普通遗物", "效果")
    st.relics.append(ordinary)
    assert cb.prepare_mingmie(p, p, 1, ["普通遗物"]) == (1, ["普通遗物"])


def test_real_paranoia_binding_survives_handover():
    st, cb, owner = _state_and_combat()
    second_holder = Entity("第二任", "轮回者", blood_limit=80, current_hp=80)
    item = Relic("孤星徽章", "测试")
    st.relics.append(item)
    set_relic_personality(item, "偏执", holder=owner, state=st)

    # 转手只改存放位置，不改 paranoia_owner_id。
    st.relics.remove(item)
    second_holder.relics.append(item)
    assert can_operate_relic(item, operator=owner, holder=second_holder) is True
    assert can_operate_relic(item, operator=second_holder, holder=second_holder) is False

    # 朋友侧偏执遗物同样不在豪夺候选中：
    assert cb._relic_steal_candidates(second_holder) == []


def test_eternal_field_true_is_also_excluded_from_steal_and_seal():
    st, cb, p = _state_and_combat()
    item = Relic("永恒孤星", "测试", tags=["偏执"], eternal=True)
    st.relics.append(item)
    assert item.is_eternal is True
    assert item.personality == ""  # tags 仍不写 personality
    # eternal=True 的遗物同样不可被外部豪夺/封印，这是 eternal 字段语义。
    assert cb._relic_steal_candidates(p) == []
    assert cb._seal_one_relic(p, 2) == ""


# ---------------------------------------------------------------------------
# 3. 性格在耐久与手动/被动上的表现
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["叠鳞甲", "蚀命刻尺", "回锋刀", "守夜灯"])
def test_crazy_personality_blocks_passive_and_consumption(name):
    st, cb, p = _state_and_combat()
    DaoWenEngine.register_all()
    r = Relic(name, "被动效果")
    st.relics.append(r)
    set_relic_personality(r, "疯狂", holder=p, state=st)
    assert r.personality == "疯狂"
    assert not relic_passive_works(r)
    assert passive_relic_instances(p, name, st) == []
    assert not st._relic_active(p, name)
    # 37 遗物『狂热』这个名字本身与性格『疯狂』不同（遗物已改名狂热，Q20）：
    crazy_item = Relic("狂热", "遗物本身的名字")
    assert crazy_item.name == "狂热" and crazy_item.personality == ""
    assert relic_passive_works(crazy_item)

    before = r.current_uses
    if name == "叠鳞甲":
        hp0 = p.current_hp
        cb._apply_hostile_damage(p, 5, source=None)
        # 无叠鳞甲被动时 5 点伤害全额落地（未减 1），且不动耐久。
        assert hp0 - p.current_hp == 5
        assert r.current_uses == before


def test_crazy_personality_keeps_pure_passive_blocked_from_manual_use():
    r = Relic("叠鳞甲", "被动", personality="疯狂")
    assert relic_can_manual_use(r) is False


def test_fear_personality_blocks_manual_but_keeps_passive_without_durability():
    st, cb, p = _state_and_combat()
    # 非37可手动次数遗物 + 恐惧性格：手动被拒绝。
    manual = Relic("恐惧试炼护符", "使用后测试", current_uses=5, max_uses=5,
                   personality="恐惧")
    st.relics.append(manual)
    assert manual.personality == "恐惧"
    assert manual.current_uses == 5
    assert relic_can_manual_use(manual) is False
    assert relic_passive_works(Relic("叠鳞甲", "被动", personality="恐惧")) is True

    from engine.api import GameEngine
    eng = GameEngine.__new__(GameEngine)
    eng.state = st
    eng.combat = cb
    out = eng._use_held_relic({"name": "恐惧试炼护符"}, p)
    assert out["success"] is False and "恐惧" in out["error"]
    out2 = eng._use_relic_effect(manual, {}, actor=p)
    assert out2["success"] is False and "恐惧" in out2["error"]
    assert manual.current_uses == 5

    # 直接调底层扣被动次数函数：恐惧不扣。
    passive = Relic("叠鳞甲", "被动", personality="恐惧")
    assert relic_passive_works(passive)
    assert consume_passive_durability(passive) is False
    assert passive.current_uses == 5 and not passive.is_depleted


def test_fanaticism_personality_has_no_durability_and_never_depletes():
    st, cb, p = _state_and_combat()
    r = Relic("叠鳞甲", "被动", personality="痴迷")
    assert r.personality == "痴迷"
    assert r.current_uses is None and r.max_uses is None
    assert r.is_depleted is False
    assert relic_passive_works(r)
    assert consume_passive_durability(r) is False
    assert r.current_uses is None

    # 非37主动次数遗物转为痴迷后也无耐久消耗：
    m = Relic("痴迷试炼护符", "使用", current_uses=4, max_uses=4)
    set_relic_personality(m, "痴迷", holder=p, state=st)
    assert m.is_depleted is False and m.current_uses is None
    assert m.use() == -1 and m.current_uses is None


def test_paranoid_tag_does_not_trigger_personality_limits_even_on_37():
    # 37 件之一的叠鳞甲 tags 里有偏执，不影响它被动扣耐久，也不会写入 paranoia_owner_id。
    st, cb, p = _state_and_combat()
    r = Relic("叠鳞甲", "被动", tags=["偏执"])
    st.relics.append(r)
    assert r.personality == "" and r.paranoia_owner_id is None
    assert st._relic_active(p, "叠鳞甲")
    assert consume_passive_durability(r) is True
    assert r.current_uses == 4 and r.paranoia_owner_id is None


def test_same_name_passive_relics_merge_durability():
    a = Relic("叠鳞甲", "被动")
    b = Relic("叠鳞甲", "被动")
    a.current_uses = 2
    assert a.merge(b) is True
    assert (a.current_uses, a.max_uses) == (7, 10)
    assert len(PASSIVE_DURABILITY) == 35 and "叠鳞甲" in PASSIVE_DURABILITY  # 2026-12-27 删两件遗物后 37→35


# ---------------------------------------------------------------------------
# 4. 猜疑与性格字段持久化
# ---------------------------------------------------------------------------

def test_suspicion_personality_awakens_after_five_battles_via_personality_field():
    st, cb, p = _state_and_combat()
    r = Relic("待磨砺之物", "效果")
    st.note_relic_gained(r, initial=False, holder=p)
    st.relics.append(r)
    assert r.personality == "猜疑" and r.personality_battles == 0
    # 猜疑性格本身也是由 personality 字段驱动：
    logs_total = []
    for _ in range(5):
        logs_total.extend(settle_suspicion_battles(
            st, lambda relic, holder: "恐惧"))
    assert r.personality == "恐惧"
    assert r.personality_battles == 0
    assert len(logs_total) == 1
    assert relic_passive_works(r)  # 恐惧性格被动照常生效


@pytest.mark.parametrize("personality", ["偏执", "恐惧", "痴迷", "疯狂", "猜疑"])
def test_personality_fields_survive_to_dict_roundtrip(personality):
    st, cb, p = _state_and_combat()
    r = Relic("耐久性格测试件", "效果", tags=["偏执"])
    set_relic_personality(r, personality, holder=p, state=st)
    before_p = r.personality
    before_bound = r.paranoia_owner_id
    before_cur = r.current_uses
    before_max = r.max_uses

    d = r.to_dict()
    back = Relic(**d)
    assert back.personality == before_p
    assert back.paranoia_owner_id == before_bound
    assert back.current_uses == before_cur
    assert back.max_uses == before_max
    assert back.tags == ["偏执"]  # tags 被如实保留，但性格只看 personality
