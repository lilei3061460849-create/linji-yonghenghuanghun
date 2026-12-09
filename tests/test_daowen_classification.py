"""道纹两分法（2026-12-01 用户裁定）：先天／后天，按获取方式分类。

- 先天道纹：聚能／召唤／阴阳——**任何角色**（含[造物]）出生自带（2026-12-02 用户
  裁定"先天＝任何角色天生就有"）；不进任何获取池；不占死者之页；不计入命零碎片的
  "道纹数×5"。
- 【招架】是【庇护】的衍生道纹（2026-12-06 用户裁定）：适用于任意伤害，支付 X 法力
  不返还，逐击减免结算（2026-12-09 裁定），受【束缚】限制；见
  tests/test_parry_yinyang_2026_12_09.py。
- 后天道纹：经叙事修习／发现／学习／残韵／衍生获得；不占死者之页。
- 2026-12-09 用户裁定：【太极】与独立攻击流程已删除——没有"普攻"，没有攻击行动
  入口；直接伤害只经【阴阳】。怪物／朋友／员工／造物均不带【太极】。
- 阴阳X：支付 X 法力，对[目标]造成 X 次伤害，每击伤害由施法者自选（非负整数、
  总和 ≤ X²，未指定时每击 X）；每击独立走统一敌对伤害入口（格挡按击吸收，
  目标中途命零即停）。
- 决策层：没有攻击可选，先天伤害项（阴阳）与后天道纹一起按 prepare 顺序取第一个。
"""
import pytest

from engine.daowen import DaoWenEngine
from engine.gamedata import (INNATE_DAOWEN, MARTIAL_DAOWEN, BIRTH_DAOWEN, MONSTER_DEFAULT_MARTIAL,
                             non_page_daowen,
                             daowen_classification, daowen_origin, learnability_error,
                             learnable_daowen_pool, SHAFA_LOOP_DAOWEN)
from engine.models import Entity, DaoWen, DaoWenInstance
from tests.test_resource_daowen import _cast, _engine, _give

DaoWenEngine.register_all()


# ---------------------------------------------------------------- 分类
def test_exactly_two_classes_and_the_innate_set():
    # 2026-12-07 用户裁定：【庇护】升为先天；【逃离】也是先天（脱离战斗只能经它发动）。
    assert INNATE_DAOWEN == ("聚能", "召唤", "阴阳", "庇护", "逃离")
    assert BIRTH_DAOWEN == INNATE_DAOWEN            # 出生自带集合＝先天集合（同义）
    # 2026-12-09 裁定：【太极】删除，武学修习集合为空；不存在第三套分类。
    assert MARTIAL_DAOWEN == () and MONSTER_DEFAULT_MARTIAL == ()
    assert "太极" not in DaoWenEngine._registry
    assert set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN) <= set(DaoWenEngine._registry)
    # 【招架】是【庇护】的衍生道纹（2026-12-06 用户裁定）：登记，但不是先天。
    assert "招架" in DaoWenEngine._registry and "招架" not in INNATE_DAOWEN
    assert daowen_classification("招架") == "后天"
    assert {daowen_classification(n) for n in DaoWenEngine._registry} == {"先天", "后天"}
    for n in INNATE_DAOWEN:
        assert daowen_classification(n) == "先天"
        assert daowen_origin(n)["source"] == "出生自带"
        assert "造物" in daowen_origin(n)["acquire"] and "除外" not in daowen_origin(n)["acquire"]
    for n in set(DaoWenEngine._registry) - set(INNATE_DAOWEN):
        assert daowen_classification(n) == "后天"
    # 来源／修习途径／获取条件分列记录，不构成第三类
    for n in ("杀伐", "阴阳", "连击"):
        assert set(daowen_origin(n)) == {"class", "source", "path", "acquire"}


def test_innate_daowen_are_granted_at_birth_to_every_role_including_creations():
    """先天＝任何角色天生就有（2026-12-02 用户裁定）：[造物]同样持有。"""
    for etype in ("轮回者", "怪物", "朋友", "员工", "造物"):
        e = Entity(f"角色-{etype}", etype, blood_limit=10, current_hp=10)
        assert set(INNATE_DAOWEN) <= set(e.dao_wen), (etype, list(e.dao_wen))
        assert all(e.dao_wen[n].x_free for n in INNATE_DAOWEN)
    # 【太极】已删除（2026-12-09 裁定）：任何角色都不再自带，造物集合＝先天集合。
    player = Entity("轮回者", "轮回者", blood_limit=10, current_hp=10)
    creation = Entity("胚兽", "造物", blood_limit=6, current_hp=6)
    monster = Entity("怪", "怪物", blood_limit=6, current_hp=6)
    for e in (player, creation, monster):
        assert "太极" not in e.dao_wen
    assert set(creation.dao_wen) == set(INNATE_DAOWEN) | set(MONSTER_DEFAULT_MARTIAL)


def test_innate_and_martial_daowen_do_not_occupy_death_pages():
    """先天与【太极】都不占死者之页、不计入碎片公式的"道纹数×5"。"""
    assert non_page_daowen() == frozenset(INNATE_DAOWEN) | frozenset(MARTIAL_DAOWEN)
    monster = Entity("怪", "怪物", blood_limit=10, current_hp=10)
    assert set(monster.dao_wen) <= non_page_daowen()
    assert monster.pages_used == 0 and monster.acquired_daowen == {}
    monster.dao_wen["杀伐"] = DaoWenInstance(DaoWen(name="杀伐", formula="", cost_type="",
                                                 cost_formula="", effect_formula=""))
    assert monster.pages_used == 1 and set(monster.acquired_daowen) == {"杀伐"}


def test_attack_entry_is_fully_removed_and_has_zero_side_effects():
    """2026-12-09 裁定：独立攻击流程与【太极】已删除——不存在攻击行动入口。"""
    e, p, m, _ = _engine()
    e.state.duel_turn = "player_side"
    r = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert not r["success"] and "未知行动类型" in r["error"]
    assert p.actions_used_this_round == 0                        # 零副作用
    r = e.execute_action("resolve_attack", {"token": "gone"})
    assert not r["success"] and "未知行动类型" in r["error"]
    assert p.current_mana == 100 and p.current_hp == p.blood_limit
    # 直接伤害唯一入口是【阴阳】（见 tests/test_yinyang_direct_damage_2026_12_09.py）。


def test_innate_and_martial_daowen_are_excluded_from_learning_and_discovery_pools():
    kw = dict(owned=set(), region="罪孽都市", known=DaoWenEngine.list_all())
    for n in INNATE_DAOWEN:
        assert learnability_error(n, **kw) and "先天" in learnability_error(n, **kw)
    # 【太极】已删除（2026-12-09 裁定）：不在注册表，学习门禁直接报未知道纹。
    assert "太极" not in DaoWenEngine._registry
    assert learnability_error("太极", **kw) and "未知道纹" in learnability_error("太极", **kw)
    # 对照：通用道纹在门禁下可学（不是把所有道纹一刀切拒掉）
    assert learnability_error("全力", **kw) is None
    pool = set(learnable_daowen_pool(owned=set(), region="罪孽都市", known=DaoWenEngine.list_all()))
    assert not (pool & (set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN)))
    assert "太极" not in pool
    assert not (set(SHAFA_LOOP_DAOWEN) & (set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN)))


# ---------------------------------------------------------------- 先天不占页 / 碎片公式只计后天
def test_shard_formula_counts_only_acquired_daowen(tmp_path):
    from tests.test_relic_fixes import _new_engine
    engine = _new_engine("innate_shard")
    engine.execute_action("battle_start", {})
    engine.state.enemies.clear()
    engine.state.monster_reinforcements.clear()
    monster = Entity(name="待宰怪", entity_type="怪物", blood_limit=100, current_hp=100)
    monster.current_hp = 0
    monster.is_alive = False
    engine.state.enemies.append(monster)
    assert set(INNATE_DAOWEN) <= set(monster.dao_wen) and len(monster.acquired_daowen) == 0
    assert "太极" not in monster.dao_wen                            # 2026-12-09：太极已删除
    r = engine.execute_action("battle_end", {})
    assert r["success"], r
    # ⌈100×2%⌉ + 后天道纹数×5 ＝ 2 + 0（先天不计入）
    assert r["result"]["shard_reward"] == 2


# ---------------------------------------------------------------- 太极：已删除
def test_taiji_is_fully_removed_from_registry_and_attack_entry():
    """2026-12-09 用户裁定：【太极】与独立攻击流程删除——不再注册、不可结算、无攻击入口。"""
    assert "太极" not in DaoWenEngine._registry
    with pytest.raises(ValueError, match="未知道纹"):
        DaoWenEngine.resolve("太极", 2, target=Entity("靶", "怪物", blood_limit=9, current_hp=9))
    e, p, m, _ = _engine()
    r = _cast(e, "太极", 1)
    assert not r["success"] and "太极" in r["error"]
    # 拒绝零副作用
    assert p.actions_used_this_round == 0 and p.current_mana == 100
    r = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert not r["success"] and "未知行动类型" in r["error"]


# ---------------------------------------------------------------- 阴阳（取代日灼／月蚀）
def _hit_engine():
    e, p, m, _ = _engine()
    p.current_mana, p.mana_limit = 5, 100
    p.current_speed, p.speed_limit = 3, 10
    m.blood_limit = 200
    m.current_hp = 200          # 链式赋值会被 current_hp 的血限封顶先吃掉，分开写
    m.shield = 0
    m.mutation_count = 99       # 压住低血低异变的【救赎】离场，本文件测的是伤害结算本身
    return e, p, m


def _damage(r):
    return next(x for x in r["execution"]["effects"] if x["type"] == "damage")


def test_calc_carries_per_hit_allocation_not_a_precomputed_total():
    """2026-12-09 裁定：calc 携带逐击分配（hit_damages），不携带预算好的总伤害。"""
    target = Entity("靶", "怪物", blood_limit=9, current_hp=9)
    calc = DaoWenEngine.resolve("阴阳", 2, target=target)
    assert (calc["hits"], calc["hit_damages"], calc["cost"], calc["cost_type"]) == (2, [2, 2], 2, "消耗")
    assert not any(k in calc for k in ("target_damage", "total_damage", "damage_per_hit"))


def test_yinyang_pays_mana_and_defaults_to_x_damage_per_hit():
    e, p, m = _hit_engine()
    r = _cast(e, "阴阳", 2)
    assert r["success"], r
    assert p.current_mana == 3 and p.current_speed == 3           # 支付法力2，不动速度
    dmg = _damage(r)
    assert dmg["hits"] == 2 and dmg["per_hit"] == [2, 2]          # 未指定时每击 X
    assert m.current_hp == 200 - 4                                  # 总和恰为 X²＝4
    assert dmg["raw_damage"] == 4 and dmg["actual_damage"] == 4


def test_yinyang_caster_allocates_each_hit_within_x_squared():
    """每击伤害由施法者自选：总和 ≤ X²，未指定时每击 X。"""
    e, p, m = _hit_engine()
    r = _cast(e, "阴阳", 2, hit_damages=[1, 3])                    # 总和 4＝X²
    assert r["success"], r
    dmg = _damage(r)
    assert dmg["per_hit"] == [1, 3] and dmg["raw_damage"] == 4
    assert m.current_hp == 200 - 4
    hp_before = m.current_hp
    mana_before = p.current_mana
    r = _cast(e, "阴阳", 2, hit_damages=[5, 0])                    # 总和 5>4：支付前拒绝
    assert not r["success"], r
    assert p.current_mana == mana_before and m.current_hp == hp_before  # 非法分配零副作用


def test_each_hit_is_a_separate_damage_and_stops_when_target_dies():
    e, p, m = _hit_engine()
    p.current_mana = 5
    r = _cast(e, "阴阳", 5)                                        # 支付后法力 0：每击 0 点
    assert r["success"], r
    m.blood_limit = 5
    m.current_hp = 5
    p.current_mana = 7
    r = _cast(e, "阴阳", 3)                                        # 支付后 4：每击 3 点
    assert r["success"], r
    dmg = _damage(r)
    assert dmg["died"] is True and m.current_hp == 0 and not m.is_alive
    assert dmg["hits"] == 2                                        # 命中 2 击即停，不出第三击


def test_hit_damage_daowen_respect_block_per_hit():
    e, p, m = _hit_engine()
    m.shield = 2                                                   # 格挡按击吸收
    r = _cast(e, "阴阳", 2)                                        # 未指定：每击 X＝2
    assert r["success"], r
    dmg = _damage(r)
    assert dmg["per_hit"] == [2, 2]
    assert dmg["shield_absorbed"] == 2                             # 第 1 击 2 点被格挡全吸
    assert dmg["actual_damage"] == 2 and m.current_hp == 200 - 2   # 第 2 击 2 点直落


def test_hit_damage_daowen_cannot_exceed_affordable_x():
    e, p, m = _hit_engine()
    r = _cast(e, "阴阳", 6)                                        # 只有 5 法力
    assert not r["success"], r
    assert p.current_mana == 5 and p.current_speed == 3 and m.current_hp == 200


def test_x_zero_is_a_refusal_for_hit_damage_daowen():
    e, p, m = _hit_engine()
    r = _cast(e, "阴阳", 0)
    assert r["success"] and r.get("skipped") is True, r
    assert p.current_mana == 5 and p.current_speed == 3 and m.current_hp == 200


def test_rizhuo_and_yueshi_are_only_legacy_read_aliases():
    """日灼／月蚀不再是现行道纹，只在读入边界映射到【阴阳】。"""
    from engine.daowen import normalize_daowen_name
    for legacy in ("日灼", "月蚀"):
        assert legacy not in DaoWenEngine._registry
        assert normalize_daowen_name(legacy) == "阴阳"


# ---------------------------------------------------------------- 决策层：先天是兜底不是首选
def _monster_engine_for_decision():
    e, p, m, _ = _engine()
    e.state.enemies = [m]                                         # 交替出手：一次只提交一个角色
    m.speed_limit = m.current_speed = 2                           # 击数＝当前速度
    m.mana_limit = m.current_mana = 4                             # 攻力＝当前法力
    return e, p, m


def _raise_monster_budget(m, attacks=1):
    from engine.models import StatusEffect
    need = 2 * attacks - m.action_count
    if need > 0:
        m.add_status(StatusEffect(name="疯狂", remaining_rounds=-1, value=need, source="测试夹具"))
    return m


def test_monster_with_budget_one_falls_back_to_innate_damage_not_summon():
    """裁定 B：基础出手 1 的怪物攻击不了；兜底只取先天伤害项（阴阳），不选聚能／召唤。"""
    from tests.monster_phase_support import resolve_monster_phase
    from engine.gamedata import MONSTER_DEFAULT_MARTIAL
    e, p, m = _monster_engine_for_decision()
    assert set(m.dao_wen) == set(INNATE_DAOWEN) | set(MONSTER_DEFAULT_MARTIAL)
    assert m.action_count == 1
    prepared = e.combat.prepare_monster_phase()
    snapshot = prepared["actors"][0]
    names = [o["name"] for o in snapshot["daowen_options"]]
    assert "太极" not in names                                       # 只经攻击行动，不是道纹选项
    assert set(names) & set(INNATE_DAOWEN)                           # 先天仍是合法选项，不隐藏
    assert snapshot["base_attack_actions"] == 0                      # 预算 1 付不起太极 2 出手
    hp_before = p.current_hp
    resolve_monster_phase(e.combat)
    # 阴阳（付法力 X，每击＝支付后法力）：X 与击数由兜底逻辑自选，只要求真实造成伤害。
    dealt = hp_before - p.current_hp
    assert dealt > 0, (dealt, m.current_mana, m.current_speed)
    assert e.state.temp_friends == []                               # 没有召唤、也没有白白跳过


def test_monster_budget_increase_never_creates_an_attack():
    """2026-12-09 裁定：攻击入口已删除——抬高出手预算也不会出现攻击，伤害只经阴阳。"""
    from tests.monster_phase_support import resolve_monster_phase
    e, p, m = _monster_engine_for_decision()
    _raise_monster_budget(m)
    prepared = e.combat.prepare_monster_phase()
    snapshot = prepared["actors"][0]
    assert snapshot["base_attack_actions"] == 0                    # 恒为 0，与预算无关
    hp_before = p.current_hp
    resolve_monster_phase(e.combat)
    assert p.current_hp < hp_before                                 # 兜底阴阳造成伤害
    assert e.state.temp_friends == []


def test_placeholder_backend_never_attacks_and_picks_innate_damage():
    """2026-12-09 裁定：占位后端没有攻击可选——出手预算再高也只提交道纹（兜底阴阳）。"""
    from engine.ai_player import AIPlayer, PlaceholderBackend
    e, p, m = _monster_engine_for_decision()
    _raise_monster_budget(m)
    e.state.duel_turn = "opponent_side"
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    snapshot = prepared["result"]["actors"][0]
    assert any(o["name"] in INNATE_DAOWEN for o in snapshot["daowen_options"])
    actions = e.get_available_actions()
    assert actions.get("action_type") == "resolve_monster_phase" and actions.get("token")
    decision = PlaceholderBackend().decide(e.get_state(), actions)
    assert decision.action_type == "resolve_monster_phase", decision
    actor = decision.params["choices"][0]
    assert actor["daowen"] is not None and actor["daowen"]["name"] == "阴阳"
    assert actor["attack_actions"] == [] and snapshot["base_attack_actions"] == 0
    ai = AIPlayer(e, backend=PlaceholderBackend(), auto_validate=False)
    hp_before = p.current_hp
    r = ai.play_turn()
    assert r["action"] == "resolve_monster_phase" and r["result"]["success"], r
    assert p.current_hp < hp_before                                 # 阴阳兜底造成伤害


def test_placeholder_backend_falls_back_to_innate_damage_when_attack_is_unaffordable():
    from engine.ai_player import AIPlayer, PlaceholderBackend
    e, p, m = _monster_engine_for_decision()
    e.state.duel_turn = "opponent_side"
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    assert prepared["result"]["actors"][0]["base_attack_actions"] == 0
    decision = PlaceholderBackend().decide(e.get_state(), e.get_available_actions())
    actor = decision.params["choices"][0]
    assert actor["daowen"] is not None and actor["daowen"]["name"] == "阴阳"
    assert actor["attack_actions"] == []
    hp_before = p.current_hp
    r = AIPlayer(e, backend=PlaceholderBackend(), auto_validate=False).play_turn()
    assert r["result"]["success"], r
    assert p.current_hp < hp_before


def test_ally_autonomous_action_uses_acquired_first_then_innate_damage_then_attack():
    # 预算 1 的朋友攻击不了：有后天道纹用后天；否则用先天伤害项（阴阳）。
    e, p, m, _ = _engine()
    friend = Entity("岩行者", "朋友", blood_limit=40, current_hp=40,
                    attack_count=2, attack_power=3)
    e.state.friends.append(friend)
    e.state.duel_turn = "player_side"
    hp_before = sum(x.current_hp for x in e.state.enemies)
    r = e.execute_action("resolve_ally_phases", {})
    assert r["success"], r
    assert r["result"]["acted_count"] == 1
    action = r["result"]["allies"][0]["actions"][0]
    assert action["kind"] == "daowen" and action["name"] == "阴阳"
    assert sum(x.current_hp for x in e.state.enemies) < hp_before
    assert e.state.temp_friends == []                              # 没有偷偷召唤


def test_ally_attack_budget_does_not_create_an_attack_action():
    """2026-12-09 裁定：攻击入口已删除——出手预算再高，盟友自主行动也只走道纹。"""
    e, p, m, _ = _engine()
    friend = Entity("岩行者", "朋友", blood_limit=40, current_hp=40,
                    attack_count=2, attack_power=3)
    from tests.attack_support import grant_attack_budget
    grant_attack_budget(friend)
    e.state.friends.append(friend)
    e.state.duel_turn = "player_side"
    hp_before = sum(x.current_hp for x in e.state.enemies)
    r = e.execute_action("resolve_ally_phases", {})
    assert r["success"], r
    action = r["result"]["allies"][0]["actions"][0]
    assert action["kind"] == "daowen" and action["name"] == "阴阳"
    assert sum(x.current_hp for x in e.state.enemies) < hp_before
    assert e.state.temp_friends == []
