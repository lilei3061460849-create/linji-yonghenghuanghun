"""道纹两分法（2026-12-01 用户裁定）：先天／后天，按获取方式分类。

- 先天道纹：聚能／召唤／日灼／月蚀——**任何角色**（含[造物]）出生自带（2026-12-02 用户
  裁定"先天＝任何角色天生就有"）；不进任何获取池；不占死者之页；不计入命零碎片的
  "道纹数×5"。
- 【招架】不是道纹：与【闪避】同为通用规则（规则正文·§七被动行动），人人可用，不登记
  任何道纹计算器（2026-12-02 用户裁定）。
- 后天道纹：经叙事修习／发现／学习／残韵／衍生获得；【太极】出自武学／武术修习，
  是原【攻击】行动条目的道纹化改名，结算仍走攻击行动；不占死者之页。
- 裁定 B（2026-12-02）：没有"普攻"——攻击必须持有【太极】，每次攻击支付 2X 次出手；
  基础出手 1 的角色本回合攻击不了（需【疯狂】/【癫狂之脑】把预算抬到 ≥2）。
  怪物／朋友／员工／造物构造即带【太极】（过渡口径，获取途径待用户裁定）。
- 日灼X／月蚀X：X 是击数不是倍率；每击伤害在结算时读取发动者当前法力／当前速度，
  每击独立走统一敌对伤害入口（格挡按击吸收，目标中途命零即停）。
- 决策层：能攻击（预算≥2）时后天道纹优先、先天不抢；攻击不了时先天伤害项
  （日灼／月蚀）与后天道纹一起按 prepare 顺序取第一个。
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
    assert INNATE_DAOWEN == ("聚能", "召唤", "日灼", "月蚀")
    assert BIRTH_DAOWEN == INNATE_DAOWEN            # 出生自带集合＝先天集合（同义）
    assert MARTIAL_DAOWEN == ("太极",) and MONSTER_DEFAULT_MARTIAL == ("太极",)
    assert set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN) <= set(DaoWenEngine._registry)
    # 【招架】不是道纹（2026-12-02 用户裁定）：不登记、不分类。
    assert "招架" not in DaoWenEngine._registry and "招架" not in INNATE_DAOWEN
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("招架", 1)
    assert {daowen_classification(n) for n in DaoWenEngine._registry} == {"先天", "后天"}
    for n in INNATE_DAOWEN:
        assert daowen_classification(n) == "先天"
        assert daowen_origin(n)["source"] == "出生自带"
        assert "造物" in daowen_origin(n)["acquire"] and "除外" not in daowen_origin(n)["acquire"]
    for n in set(DaoWenEngine._registry) - set(INNATE_DAOWEN):
        assert daowen_classification(n) == "后天"
    assert daowen_origin("太极")["path"] == "武学／武术修习"
    # 来源／修习途径／获取条件分列记录，不构成第三类
    for n in ("杀伐", "太极", "日灼", "连击"):
        assert set(daowen_origin(n)) == {"class", "source", "path", "acquire"}


def test_innate_daowen_are_granted_at_birth_to_every_role_including_creations():
    """先天＝任何角色天生就有（2026-12-02 用户裁定）：[造物]同样持有。"""
    for etype in ("轮回者", "怪物", "朋友", "员工", "造物"):
        e = Entity(f"角色-{etype}", etype, blood_limit=10, current_hp=10)
        assert set(INNATE_DAOWEN) <= set(e.dao_wen), (etype, list(e.dao_wen))
        assert all(e.dao_wen[n].x_free for n in INNATE_DAOWEN)
    # 【太极】（后天·武学）只按过渡口径发给非玩家角色；轮回者不自带（获取途径待裁定）。
    player = Entity("轮回者", "轮回者", blood_limit=10, current_hp=10)
    creation = Entity("胚兽", "造物", blood_limit=6, current_hp=6)
    monster = Entity("怪", "怪物", blood_limit=6, current_hp=6)
    assert "太极" not in player.dao_wen
    assert "太极" in creation.dao_wen and "太极" in monster.dao_wen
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


def test_player_without_taiji_cannot_attack_and_taiji_costs_two_actions():
    """裁定 B：没有普攻——攻击须经【太极】；一次攻击（X=1）占 2 次出手。"""
    e, p, m, _ = _engine()
    e.state.duel_turn = "player_side"
    r = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert not r["success"] and "太极" in r["error"]
    assert p.actions_used_this_round == 0                        # 零副作用
    _give(p, "太极")
    assert p.action_count == 1                                   # 基础出手 1：付不起 2
    r = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert not r["success"] and "出手" in r["error"], r
    from engine.models import StatusEffect
    p.add_status(StatusEffect(name="疯狂", remaining_rounds=-1, value=1, source="测试夹具"))
    assert p.action_count == 2
    r = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert r["success"], r
    assert r["result"]["hit_count"] == p.current_speed
    hits = [{"target_ref": "enemy:0", "damage": p.effective_attack_power(), "dodge": False,
             "blood_shadow": False,
             "spell_choices": {t: {sp["spell_name"]: {"use": False}
                                   for sp in r["result"]["target_options"][0]["spell_options"].get(t, [])}
                               for t in ("before", "after")}}
            for _ in range(r["result"]["hit_count"])]
    done = e.execute_action("resolve_attack", {"token": r["result"]["token"], "hits": hits})
    assert done["success"], done
    assert p.actions_used_this_round == 2                        # 一次攻击＝2 出手
    # 每击按分配的伤害落地（这里每击＝当前法力），共 hit_count 击；怪物血限 60 封底
    assert m.current_hp == max(0, 60 - r["result"]["hit_count"] * p.effective_attack_power())
    assert not m.is_alive                                          # 3 击 × 100 直接命零


def test_innate_and_martial_daowen_are_excluded_from_learning_and_discovery_pools():
    kw = dict(owned=set(), region="罪孽都市", known=DaoWenEngine.list_all())
    for n in INNATE_DAOWEN:
        assert learnability_error(n, **kw) and "先天" in learnability_error(n, **kw)
    assert learnability_error("太极", **kw) and "武学" in learnability_error("太极", **kw)
    # 对照：通用道纹在门禁下可学（不是把所有道纹一刀切拒掉）
    assert learnability_error("全力", **kw) is None
    pool = set(learnable_daowen_pool(owned=set(), region="罪孽都市", known=DaoWenEngine.list_all()))
    assert not (pool & (set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN)))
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
    assert "太极" in monster.dao_wen                                 # 过渡口径：怪物自带
    r = engine.execute_action("battle_end", {})
    assert r["success"], r
    # ⌈100×2%⌉ + 后天道纹数×5 ＝ 2 + 0（先天不计入）
    assert r["result"]["shard_reward"] == 2


# ---------------------------------------------------------------- 太极＝攻击行动
def test_taiji_is_registered_but_resolves_through_the_attack_actions():
    calc = DaoWenEngine.resolve("太极", 2, target=Entity("靶", "怪物", blood_limit=9, current_hp=9))
    assert calc["action_cost"] == 4 and calc["attack_actions"] == 2       # 2X 次出手（裁定 B）
    e, p, m, _ = _engine()
    r = _cast(e, "太极", 1)
    assert not r["success"] and "攻击行动" in r["error"] and "prepare_attack" in r["error"]
    # 真正的发动路径不变：两阶段攻击；指路式拒绝零副作用
    assert p.actions_used_this_round == 0 and p.current_mana == 100
    from tests.attack_support import arm_attacker
    arm_attacker(p)
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    assert prepared["result"]["hit_count"] == p.current_speed


# ---------------------------------------------------------------- 日灼 / 月蚀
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


def test_calc_carries_hit_source_not_a_precomputed_damage():
    """每击伤害在结算时读取：calc 只带来源（法力／速度），不带预算好的伤害值。"""
    target = Entity("靶", "怪物", blood_limit=9, current_hp=9)
    rz = DaoWenEngine.resolve("日灼", 2, target=target)
    ys = DaoWenEngine.resolve("月蚀", 2, target=target)
    assert (rz["hits"], rz["hit_damage_from"], rz["cost_speed"], rz["cost_type"]) == (2, "法力", 2, "速度")
    assert (ys["hits"], ys["hit_damage_from"], ys["cost"], ys["cost_type"]) == (2, "速度", 2, "消耗")
    for calc in (rz, ys):
        assert not any(k in calc for k in ("target_damage", "total_damage", "damage_per_hit"))


def test_rizhuo_pays_speed_and_deals_x_hits_each_equal_to_current_mana():
    e, p, m = _hit_engine()
    r = _cast(e, "日灼", 2)
    assert r["success"], r
    assert p.current_speed == 1 and p.current_mana == 5          # 速度X，不动法力
    dmg = _damage(r)
    assert dmg["hits"] == 2 and dmg["per_hit"] == 5
    assert m.current_hp == 200 - 2 * 5                            # X 击 × 当前法力，不是倍率
    assert dmg["raw_damage"] == 10 and dmg["actual_damage"] == 10


def test_rizhuo_reads_mana_at_resolution():
    e, p, m = _hit_engine()
    r = _cast(e, "日灼", 1)
    assert r["success"] and _damage(r)["per_hit"] == 5
    p.current_mana = 7
    p.current_speed = 3
    r = _cast(e, "日灼", 1)
    assert r["success"] and _damage(r)["per_hit"] == 7           # 按结算时的当前法力


def test_yueshi_pays_mana_and_deals_x_hits_each_equal_to_current_speed():
    e, p, m = _hit_engine()
    r = _cast(e, "月蚀", 2)
    assert r["success"], r
    assert p.current_mana == 3 and p.current_speed == 3           # 法力X，不动速度
    dmg = _damage(r)
    assert dmg["hits"] == 2 and dmg["per_hit"] == 3
    assert m.current_hp == 200 - 2 * 3


def test_each_hit_is_a_separate_damage_and_stops_when_target_dies():
    e, p, m = _hit_engine()
    m.blood_limit = 7
    m.current_hp = 7
    r = _cast(e, "日灼", 3)                                        # 每击 5：第二击已命零
    assert r["success"], r
    dmg = _damage(r)
    assert dmg["died"] is True and m.current_hp == 0 and not m.is_alive
    assert dmg["hits"] == 2                                         # 命中 2 击即停，不出第三击


def test_hit_damage_daowen_respect_block_per_hit():
    e, p, m = _hit_engine()
    m.shield = 4                                                   # 格挡按击吸收：4 全吸在第一击
    r = _cast(e, "日灼", 2)
    assert r["success"], r
    dmg = _damage(r)
    assert dmg["shield_absorbed"] == 4
    assert dmg["actual_damage"] == 10 - 4 and m.current_hp == 200 - 6


def test_hit_damage_daowen_cannot_exceed_affordable_x():
    e, p, m = _hit_engine()
    r = _cast(e, "日灼", 4)                                        # 只有 3 速度
    assert not r["success"], r
    r = _cast(e, "月蚀", 6)                                        # 只有 5 法力
    assert not r["success"], r
    assert p.current_speed == 3 and p.current_mana == 5 and m.current_hp == 200


def test_x_zero_is_a_refusal_for_hit_damage_daowen():
    e, p, m = _hit_engine()
    for name in ("日灼", "月蚀"):
        r = _cast(e, name, 0)
        assert r["success"] and r.get("skipped") is True, (name, r)
    assert p.current_speed == 3 and p.current_mana == 5 and m.current_hp == 200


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
    """裁定 B：基础出手 1 的怪物攻击不了；兜底只取先天伤害项（日灼／月蚀），不选聚能／召唤。"""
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
    mana_before, speed_before = m.current_mana, m.current_speed
    resolve_monster_phase(e.combat)
    # 日灼（付速度 2，每击＝法力 4 → 8）或月蚀（付法力 2，每击＝速度 2 → 4）：两者必居其一
    dealt = hp_before - p.current_hp
    assert dealt in (2 * mana_before, 2 * speed_before), (dealt, m.current_mana, m.current_speed)
    assert dealt > 0 and e.state.temp_friends == []                 # 没有召唤、也没有白白跳过


def test_monster_with_budget_two_attacks_instead_of_innate():
    """预算 ≥2（【疯狂】）时怪物走【太极】攻击（占 2 出手），不选先天。"""
    from tests.monster_phase_support import resolve_monster_phase
    e, p, m = _monster_engine_for_decision()
    _raise_monster_budget(m)
    prepared = e.combat.prepare_monster_phase()
    snapshot = prepared["actors"][0]
    assert snapshot["base_attack_actions"] == 1
    hp_before = p.current_hp
    resolve_monster_phase(e.combat)
    assert p.current_hp == hp_before - 2 * 4                        # 1 次攻击：速度 2 × 法力 4
    assert m.actions_used_this_round == 2                           # 一次攻击＝2 出手


def test_placeholder_backend_prefers_attack_over_innate_daowen_when_it_can_attack():
    # 占位后端端到端：预算 2 的怪物普攻全部出手、不选先天道纹。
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
    assert actor["daowen"] is None                                  # 不选先天道纹
    assert len(actor["attack_actions"]) == snapshot["base_attack_actions"] == 1
    ai = AIPlayer(e, backend=PlaceholderBackend(), auto_validate=False)
    hp_before = p.current_hp
    r = ai.play_turn()
    assert r["action"] == "resolve_monster_phase" and r["result"]["success"], r
    assert p.current_hp == hp_before - snapshot["base_attack_actions"] * snapshot["base_hits_per_attack"] * 4


def test_placeholder_backend_falls_back_to_innate_damage_when_attack_is_unaffordable():
    from engine.ai_player import AIPlayer, PlaceholderBackend
    e, p, m = _monster_engine_for_decision()
    e.state.duel_turn = "opponent_side"
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    assert prepared["result"]["actors"][0]["base_attack_actions"] == 0
    decision = PlaceholderBackend().decide(e.get_state(), e.get_available_actions())
    actor = decision.params["choices"][0]
    assert actor["daowen"] is not None and actor["daowen"]["name"] in {"日灼", "月蚀"}
    assert actor["attack_actions"] == []
    hp_before = p.current_hp
    r = AIPlayer(e, backend=PlaceholderBackend(), auto_validate=False).play_turn()
    assert r["result"]["success"], r
    assert p.current_hp < hp_before


def test_ally_autonomous_action_uses_acquired_first_then_innate_damage_then_attack():
    # 预算 1 的朋友攻击不了：有后天道纹用后天；否则用先天伤害项（日灼／月蚀）。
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
    assert action["kind"] == "daowen" and action["name"] in {"日灼", "月蚀"}
    assert sum(x.current_hp for x in e.state.enemies) < hp_before
    assert e.state.temp_friends == []                              # 没有偷偷召唤


def test_ally_with_budget_two_attacks_through_taiji():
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
    assert action["kind"] == "attack"
    assert sum(x.current_hp for x in e.state.enemies) == hp_before - 2 * 3
    assert friend.actions_used_this_round == 2                      # 太极 2 出手
    assert e.state.temp_friends == []
