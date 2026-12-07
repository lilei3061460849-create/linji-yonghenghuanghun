"""【招架】是【庇护】的衍生道纹（2026-12-06 用户裁定）。

条文：招架适用于任意伤害（不再只限攻击）；发动时支付当前法力，成功招架后返还本次
支付的法力；作为道纹受【束缚】限制。预先施加的招架状态在敌方回合内受到伤害时正常
生效，不构成目标的回合外行动；若在敌方回合受到伤害后临时主动发动响应，则属于回合外
行动，受【必中】限制。

本文件锁定：
- 招架登记为道纹，但**不是**先天道纹；归属【庇护】的衍生关系，且不进学习/典当池；
- 发动支付 1 点当前法力，真刀免疫本次伤害并返还本次支付的法力，空刀不返还；
- 同一击闪避/招架/血影三选一；闪避总额受当前速度限制（招架不再占用速度额度）；
- 招架适用于任意伤害：道纹伤害（如【阴阳】）与攻击伤害走同一套结算；
- 【束缚】封锁招架；【必中】封锁临时主动招架（回合外行动），但不抹去预挂状态；
- 【庇护】在"被选中"时整笔免疫，先于招架。
"""
from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.derivatives import is_derivative, parent_of, pool_of
from engine.gamedata import INNATE_DAOWEN, learnability_error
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
    # 招架是【庇护】的衍生道纹：双方显式持有后才能发动（不再是人人可用的通用规则）。
    for warded in (player, monster):
        warded.dao_wen["招架"] = DaoWenInstance(
            DaoWen(name="招架", formula="招架X", cost_type="消耗", cost_formula="X",
                   effect_formula=""), x_free=True)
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
def test_parry_is_a_baohu_derivative_daowen():
    assert "招架" in DaoWenEngine._registry
    assert "招架" not in INNATE_DAOWEN
    assert is_derivative("招架") and parent_of("招架") == "庇护"
    assert pool_of("庇护") == ("招架",)
    # 衍生身份不等于可以经学习获得：招架是战斗中的逐次响应，不进学习/典当池。
    assert learnability_error("招架", owned=set(), region="", known=set(DaoWenEngine._registry))
    calc = DaoWenEngine.resolve("招架", 2)
    assert calc["derivative_of"] == "庇护" and calc["cost"] == 2
    assert calc["refund_on_success"] is True


def test_prepare_exposes_can_parry_only_for_holders():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    _fresh(e, "player:0")
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["result"]["target_options"][0]["can_parry"] is True
    # 不持有【招架】的角色不能招架：人人可用不再是现行规则。
    e.state.pending_attack = None
    del m.dao_wen["招架"]
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["result"]["target_options"][0]["can_parry"] is False


def test_true_hit_is_immune_and_refunds_the_mana_paid():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    hp, mana = m.current_hp, m.current_mana
    hits = _attack_hits(e, "player:0", "enemy:0", [(3, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h["parry_attempted"] and h["parry_success"] and h["damage_dealt"] == 0
    assert m.current_hp == hp                       # 免疫该击
    assert m.current_mana == mana                   # 付1再返还1


def test_empty_hit_pays_mana_without_refund():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    mana = m.current_mana
    hits = _attack_hits(e, "player:0", "enemy:0", [(0, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h["parry_attempted"] and not h["parry_success"] and h["damage_dealt"] == 0
    assert m.current_mana == mana - 1               # 空刀不返还
    assert "空刀" in h["note"]


def test_parry_needs_one_mana():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.current_mana = 0
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    option = prepared["result"]["target_options"][0]
    assert option["can_parry"] is False                       # prepare 如实回报
    declared = e.execute_action("attack_declare_hit", {"token": prepared["result"]["token"],
                                                       "target_ref": "enemy:0", "damage": 3})
    assert declared["success"], declared
    r = e.execute_action("attack_respond_hit", {"token": prepared["result"]["token"], "choice": "parry"})
    assert not r["success"] and "招架" in r["error"], r        # 法力 0 不能招架
    r = e.execute_action("attack_respond_hit", {"token": prepared["result"]["token"], "choice": "tank"})
    assert r["success"], r
    assert m.current_hp == 100 - 3 and m.current_mana == 0


def test_one_hit_only_one_defence_and_dodge_capped_by_speed():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    assert p.current_speed >= 4                               # 速度 4 的攻击者：击数 ≥4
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
    assert not r["success"] and "之一" in r["error"], r        # 同一击只能选一种防御
    e.state.pending_attack = None
    # 速度 2 的目标：闪避 3 次 > 当前速度 2 → 拒绝（招架不再占速度额度，见下一用例）
    m.current_speed = 2
    _fresh(e, "player:0")
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"], prepared
    option = prepared["result"]["target_options"][0]
    too_many = [{"target_ref": "enemy:0", "damage": 0, "dodge": True, "parry": False,
                 "blood_shadow": False, "spell_choices": decline_spell_choices(option)} for _ in range(n)]
    r = e.execute_action("resolve_attack", {"token": prepared["result"]["token"], "hits": too_many})
    assert not r["success"] and "速度不足" in r["error"], r


def test_parry_does_not_spend_speed_so_it_is_not_capped_by_speed():
    """招架改付法力：速度 1 的目标也能连续招架两次（旧版会被当前速度卡住）。"""
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.current_speed = 1
    m.current_mana = 9
    hits = _attack_hits(e, "player:0", "enemy:0",
                        [(1, False, True), (1, False, True)] + [(0, False, False)] * (p.current_speed - 2))
    assert hits[0]["parry_success"] and hits[1]["parry_success"]
    assert m.current_speed == 1                        # 速度一分未动
    assert m.current_mana == 9                         # 两次都真刀：付1返还1
    assert m.current_hp == 100


# ---------------- 适用于任意伤害 ----------------
def test_parry_applies_to_daowen_damage_too():
    """【阴阳】是道纹伤害，同样可以被预挂的【招架】状态抵消（旧版"只对攻击生效"已废止）。"""
    from tests.test_resource_daowen import _cast
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.current_mana = 0                                  # 预挂状态自带付款额度，不需目标付法力
    m.add_status(StatusEffect(name="招架", remaining_rounds=-1, value=1, source="测试"))
    hp = m.current_hp
    r = _cast(e, "阴阳", 2)
    assert r["success"], r
    # 第一次选中被招架整笔免疫；第二次照常结算。
    assert m.current_hp == hp - max(0, p.current_mana)
    assert m.has_status("招架") is False


def test_parry_state_is_consumed_per_damage_instance():
    e, p, m = _engine()
    m.current_mana = 0
    m.add_status(StatusEffect(name="招架", remaining_rounds=-1, value=2, source="测试"))
    hp = m.current_hp
    first = e.combat._apply_hostile_damage(m, 7, source=p)
    second = e.combat._apply_hostile_damage(m, 7, source=p)
    third = e.combat._apply_hostile_damage(m, 7, source=p)
    assert first["actual_damage"] == 0 and second["actual_damage"] == 0
    assert third["actual_damage"] == 7                  # 两次额度用尽后照常受伤
    assert m.current_hp == hp - 7


# ---------------- 束缚 / 必中 ----------------
def test_shufu_blocks_parry_as_a_daowen():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.add_status(StatusEffect(name="束缚", remaining_rounds=2, value=1, source="测试"))
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["result"]["target_options"][0]["can_parry"] is False
    e.state.pending_attack = None
    assert "束缚" in (e.combat.parry_block_reason(m) or "")


def test_bizhong_lock_blocks_parry_as_an_out_of_turn_action():
    """【必中】封锁临时主动招架：提交阶段就直接拒绝，且零副作用（不扣法力、不扣出手）。"""
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.add_status(StatusEffect(name="必中", remaining_rounds=2, value=1, source="测试"))
    assert e.combat.out_of_turn_blocked(m)
    assert "必中" in (e.combat.parry_block_reason(m) or "")
    _fresh(e, "player:0")
    prepared = e.execute_action("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["result"]["target_options"][0]["can_parry"] is False
    option = prepared["result"]["target_options"][0]
    hp, mana, used = m.current_hp, m.current_mana, p.actions_used_this_round
    hits = [{"target_ref": "enemy:0", "damage": (3 if i == 0 else 0), "dodge": False,
             "parry": (i == 0), "blood_shadow": False,
             "spell_choices": decline_spell_choices(option)}
            for i in range(prepared["result"]["hit_count"])]
    r = e.execute_action("resolve_attack", {"token": prepared["result"]["token"], "hits": hits})
    assert not r["success"] and "必中" in r["error"]
    assert m.current_hp == hp and m.current_mana == mana and p.actions_used_this_round == used
    # 结算层同样给出真实失败原因（不是静默通过）
    detail = e.combat._apply_hostile_damage(m, 3, source=p, parry=True)
    assert detail["actual_damage"] == 3 and "必中" in detail["parry"]["parry_fail_reason"]


def test_bizhong_does_not_erase_a_pre_applied_parry_state():
    """预挂状态在敌方回合生效不构成回合外行动：必中不抹去它。"""
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.add_status(StatusEffect(name="必中", remaining_rounds=2, value=1, source="测试"))
    m.add_status(StatusEffect(name="招架", remaining_rounds=-1, value=1, source="测试"))
    hp = m.current_hp
    detail = e.combat._apply_hostile_damage(m, 5, source=p)
    assert detail["actual_damage"] == 0 and m.current_hp == hp


# ---------------- 庇护先于招架 ----------------
def test_shelter_immunises_the_selection_before_parry_is_consulted():
    e, p, m = _engine()
    _turn(e, "player_side", p)
    m.add_status(StatusEffect(name="庇护", remaining_rounds=-1, value=1, source="测试"))
    mana = m.current_mana
    hits = _attack_hits(e, "player:0", "enemy:0", [(3, False, True)] + [(0, False, False)] * (p.current_speed - 1))
    h = hits[0]
    assert h.get("shelter") and "庇护" in h["note"]
    assert m.current_mana == mana                            # 没有走到招架支付
    assert m.current_hp == 100
