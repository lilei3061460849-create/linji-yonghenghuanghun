"""【招架】是通用规则，不是道纹（2026-12-02 用户裁定，规则正文·§七「被动行动」）。

条文：招架（回合外，不占出手，仅对攻击）：逐击在伤害公开前支付1点当前速度。该击分配
伤害大于0时免疫该击伤害并返还1点速度，等于0时不返还。同一击只能选择一种防御，一次
攻击内同一目标的闪避与招架总数不得超过其当前速度。招架不抵消【代价】与非攻击伤害。

本文件锁定：
- 招架不登记为道纹、不属先天集合、人人可用（无需持有任何东西）；
- 真刀免疫并返还速度、空刀不返还；
- 同一击闪避/招架/血影三选一；一次攻击内闪避+招架总数 ≤ 当时的当前速度；
- 招架不抵消非攻击伤害（道纹伤害）与代价；
- 【必中】封锁回合外行动 → 招架失败（Segment 5）；
- 【庇护】在"被选中"时整笔免疫，先于招架。
"""
from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.gamedata import INNATE_DAOWEN
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect
from tests.attack_support import arm_attacker, decline_spell_choices

DaoWenEngine.register_all()


def _engine():
    engine = GameEngine(autosave=False)
    player = Entity("轮回者", "轮回者", blood_limit=200, current_hp=200,
                    mana_limit=200, current_mana=6, speed_limit=4, current_speed=4)
    monster = Entity("靶怪", "怪物", blood_limit=100, current_hp=100,
                     mana_limit=50, current_mana=3, speed_limit=2, current_speed=2)
    monster.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=0, x_free=True)
    engine.state.player = player
    engine.state.friends = []
    engine.state.employees = []
    engine.state.temp_friends = []
    engine.state.enemies = [monster]
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.current_round = 2
    engine.combat._bind_existing_hp_hooks()
    # 裁定 B 夹具：攻击者持有【太极】且预算 ≥2；双方基础出手 1 都攻击不了。
    arm_attacker(player)
    arm_attacker(monster)
    return engine, player, monster


def _turn(engine, side, actor):
    engine.state.duel_turn = side
    engine.combat._ended_turn_sides.discard(side)
    engine.state.combat_subphase = "player_actions"
    actor.actions_used_this_round = 0


def _fresh(engine, attacker_ref):
    """夹具：清空攻击者本回合已用出手（只验招架结算，不验出手预算）。"""
    attacker = engine.combat._combat_entity_refs()[attacker_ref]
    attacker.actions_used_this_round = 0
    return attacker


def _attack_hits(engine, attacker_ref, target_ref, hits_spec):
    """attacker 对 target 发动一次攻击；hits_spec = [(damage, dodge, parry), ...]。返回逐击结果。"""
    _fresh(engine, attacker_ref)
    prepared = engine.execute_action("prepare_attack", {"actor_ref": attacker_ref})
    assert prepared["success"], prepared
    option = next(o for o in prepared["result"]["target_options"] if o["ref"] == target_ref)
    hits = [{"target_ref": target_ref, "damage": d, "dodge": bool(dg), "parry": bool(pa),
             "blood_shadow": False, "spell_choices": decline_spell_choices(option)}
            for d, dg, pa in hits_spec]
    resolved = engine.execute_action("resolve_attack", {"token": prepared["result"]["token"], "hits": hits})
    assert resolved["success"], resolved
    return resolved["result"]["hits"]


# ---------------- 条文与分类 ----------------
def test_parry_is_a_universal_rule_not_a_daowen():
    assert "招架" not in DaoWenEngine._registry
    assert "招架" not in INNATE_DAOWEN
    for etype in ("轮回者", "怪物", "朋友", "员工", "造物"):
        e = Entity(f"角色-{etype}", etype, blood_limit=10, current_hp=10)
        assert "招架" not in e.dao_wen                       # 人人可用 ≠ 人人持有


def test_prepare_exposes_can_parry_for_every_defender_with_speed():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    assert prepared["result"]["target_options"][0]["can_parry"] is True
    e.state.pending_attack = None
    m.current_speed = 0
    _fresh(e, "player:0")
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    assert prepared["result"]["target_options"][0]["can_parry"] is False


# ---------------- 逐击结算 ----------------
def test_true_hit_is_immune_and_refunds_the_speed():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    hp, speed = m.current_hp, m.current_speed
    hits = _attack_hits(e, "player:0", "enemy:0", [(3, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h["parry_attempted"] and h["parry_success"] and h["damage_dealt"] == 0
    assert m.current_hp == hp                                  # 免疫该击
    assert m.current_speed == speed                            # 付1再返还1
    assert "真刀" in h["note"]


def test_empty_hit_pays_speed_without_refund():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    speed = m.current_speed
    hits = _attack_hits(e, "player:0", "enemy:0", [(0, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h["parry_attempted"] and not h["parry_success"] and h["damage_dealt"] == 0
    assert m.current_speed == speed - 1                        # 空刀不返还
    assert "空刀" in h["note"]


def test_parry_needs_one_speed():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.current_speed = 0
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    option = prepared["result"]["target_options"][0]
    assert option["can_parry"] is False                          # prepare 如实回报
    # 逐击路径：攻击方声明一击，受击方仍选招架 → 结算侧拒绝（不退/不付速度），伤害照常落地
    declared = e.execute_action("attack_declare_hit", {"token": prepared["result"]["token"],
                                                       "target_ref": "enemy:0", "damage": 3})
    assert declared["success"], declared
    r = e.execute_action("attack_respond_hit", {"token": prepared["result"]["token"], "choice": "parry"})
    assert not r["success"] and "招架" in r["error"], r           # 速度 0 不能招架
    r = e.execute_action("attack_respond_hit", {"token": prepared["result"]["token"], "choice": "tank"})
    assert r["success"], r
    assert m.current_hp == 100 - 3 and m.current_speed == 0


def test_one_hit_only_one_defence_and_total_defence_capped_by_speed():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    assert p.current_speed >= 4                                   # 速度 4 的攻击者：击数 ≥4
    _fresh(e, "player:0")
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    option = prepared["result"]["target_options"][0]
    n = prepared["result"]["hit_count"]
    bad = [{"target_ref": "enemy:0", "damage": 1, "dodge": True, "parry": True,
            "blood_shadow": False, "spell_choices": decline_spell_choices(option)}] + \
          [{"target_ref": "enemy:0", "damage": 0, "dodge": False, "parry": False,
            "blood_shadow": False, "spell_choices": decline_spell_choices(option)} for _ in range(n - 1)]
    r = e.execute_action("resolve_attack", {"token": prepared["result"]["token"], "hits": bad})
    assert not r["success"] and "之一" in r["error"], r          # 同一击只能选一种防御
    e.state.pending_attack = None
    # 速度 2 的目标：闪避+招架合计 3 > 当前速度 2 → 拒绝（整手预校验）
    m.current_speed = 2
    _fresh(e, "player:0")
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    option = prepared["result"]["target_options"][0]
    too_many = [{"target_ref": "enemy:0", "damage": 0, "dodge": (i % 2 == 0), "parry": (i % 2 == 1),
                 "blood_shadow": False, "spell_choices": decline_spell_choices(option)} for i in range(n)]
    r = e.execute_action("resolve_attack", {"token": prepared["result"]["token"], "hits": too_many})
    assert not r["success"] and "速度不足" in r["error"], r


# ---------------- 只对攻击生效 ----------------
def test_parry_does_not_apply_to_daowen_damage_or_cost():
    e, p, m = _engine()
    # 受击方没有"招架"道纹可发动：非攻击伤害（如日灼）没有任何招架减免通道
    from tests.test_resource_daowen import _cast
    e2, p2, m2 = _engine()
    _turn(e2, "player_side", p2)
    hp = m2.current_hp
    r = _cast(e2, "日灼", 2)                                   # 非攻击伤害
    assert r["success"], r
    assert m2.current_hp == hp - 2 * p2.current_mana           # 没有招架减免
    assert all("parry" not in hit for hit in r["execution"]["effects"] if isinstance(hit, dict))


# ---------------- 必中封锁回合外行动（Segment 5） ----------------
def test_bizhong_lock_blocks_parry_as_an_out_of_turn_action():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.add_status(StatusEffect(name="必中", remaining_rounds=2, value=1, source="测试"))
    assert e.combat.out_of_turn_blocked(m)
    hits = _attack_hits(e, "player:0", "enemy:0", [(3, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h["parry_attempted"] and not h["parry_success"]
    assert "必中" in h["parry_fail_reason"]
    assert m.current_hp == 100 - 3


# ---------------- 庇护先于招架 ----------------
def test_shelter_immunises_the_selection_before_parry_is_consulted():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.add_status(StatusEffect(name="庇护", remaining_rounds=-1, value=1, source="测试"))
    speed = m.current_speed
    hits = _attack_hits(e, "player:0", "enemy:0", [(3, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h.get("shelter") and "庇护" in h["note"]
    assert m.current_speed == speed                            # 没有走到招架支付
    assert m.current_hp == 100
