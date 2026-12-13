"""阶段2特征测试：选中/必中/庇护/血影清理（按 2026-12-13 用户裁定）。

裁定基线（覆盖任务消息中的旧默认）：
- 庇护：每次敌方“选中”消耗1次，该次效果失效。必中不能穿透庇护。
- 阴阳：每一击算一次选中。
- 必中：持续X（状态持续），效果为“目标回合外无法发动道纹，持续X”；
  不按选中次数消耗。不中断/不穿透庇护。
- 杀伐等“先选中、再直接失血”的效果，庇护能挡。
- 不经选中的失血等效果，庇护不挡。
- 血影：删除（不再作为反应机制）。
- 不禁宽泛：只禁回合外发动道纹，不禁止其他回合外反制手段（如闪避）。

与当前代码不符的用例标 xfail，并注明原因。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _engine(suffix, region="乱葬岗"):
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    e = GameEngine(
        db_path=f"/tmp/linji_tests/test_selpipe_{suffix}.db",
        rng_seed=7,
        sealed_candidate_path=f"/tmp/linji_tests/test_selpipe_s_{suffix}.json",
    )
    e.execute_action("setup_attributes", {"name": "白某", "blood_points": 11, "speed_points": 8, "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    e.execute_action("setup_choose_region", {"region": region})
    e.state.phase = "in_combat"
    e.state.current_round = 2
    return e


def _give_dw(entity, name, x=1):
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=x,
    )


def _add_target(e, *, name="靶怪", hp=200, speed=0):
    t = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
               speed_limit=max(0, speed), current_speed=max(0, speed))
    e.state.enemies.append(t)
    return t


# ---------------------------------------------------------------------------
# 庇护：挡选中；必中不穿透庇护
# ---------------------------------------------------------------------------

def test_shelter_blocks_hostile_daowen_even_with_bizhong_duration():
    """单次道纹：目标有庇护时效果失效；必中（持续）不穿透庇护。"""
    e = _engine("shelter_blocks_daowen")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    # 必中按新裁定是持续状态（不给穿透庇护）；放一个持续型必中也不应改变庇护结果。
    p.add_status(StatusEffect(name="必中", value=1, remaining_rounds=2, source="test"))
    _give_dw(p, "化力", x=1)

    r = e.execute_action("use_daowen", {"daowen_name": "化力", "target_ref": "enemy:0", "x": 1})
    assert r["success"], r
    assert not any(s.name == "化力" for s in enemy.status_effects), "庇护应挡下选中效果"
    assert not any(s.name == "庇护" for s in enemy.status_effects), "庇护应被本次选中消耗"
    # 必中是持续状态，不因这次选中被消耗。
    assert any(s.name == "必中" and s.remaining_rounds == 2 for s in p.status_effects), (
        "持续型必中不应按选中次数消耗")


def test_shelter_blocks_attack_even_with_bizhong_duration():
    """攻击：庇护挡下该击；必中（持续）不穿透庇护。"""
    e = _engine("shelter_blocks_attack")
    p = e.state.player
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    p.add_status(StatusEffect(name="必中", value=1, remaining_rounds=2, source="test"))
    hp0 = enemy.current_hp

    hit = e.combat.resolve_attack(p, enemy, allocated_damage=7, dodge=False)

    assert enemy.current_hp == hp0, hit
    assert not any(s.name == "庇护" for s in enemy.status_effects)
    assert any(s.name == "必中" and s.remaining_rounds == 2 for s in p.status_effects)


def test_yinyang_each_hit_is_one_selection_shelter_consumed_per_hit():
    """阴阳逐击选中：2层庇护吞掉前2击，第3击落地。"""
    e = _engine("yinyang_shelter_per_hit")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="庇护", value=2, remaining_rounds=-1, source="test"))
    _give_dw(p, "阴阳", x=3)
    before = enemy.current_hp

    r = e.execute_action("use_daowen", {
        "daowen_name": "阴阳", "target_ref": "enemy:0", "x": 3, "hit_damages": [1, 2, 3],
    })

    assert r["success"], r
    assert enemy.current_hp == before - 3
    assert not any(s.name == "庇护" for s in enemy.status_effects)


def test_yinyang_bizhong_duration_does_not_penetrate_shelter():
    """阴阳+持续必中：庇护仍逐击挡下，不被必中穿透。"""
    e = _engine("yinyang_bizhong_shelter")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    p.add_status(StatusEffect(name="必中", value=1, remaining_rounds=2, source="test"))
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    _give_dw(p, "阴阳", x=2)
    before = enemy.current_hp

    r = e.execute_action("use_daowen", {
        "daowen_name": "阴阳", "target_ref": "enemy:0", "x": 2, "hit_damages": [1, 2],
    })

    assert r["success"], r
    # 第1击被庇护挡，第2击落地2点
    assert enemy.current_hp == before - 2
    assert not any(s.name == "庇护" for s in enemy.status_effects)
    # 必中持续状态不被选中消耗
    assert any(s.name == "必中" and s.remaining_rounds == 2 for s in p.status_effects)


# ---------------------------------------------------------------------------
# 杀伐：先选中再直接失血 -> 庇护能挡；化力不挡（化力只挡伤害）
# ---------------------------------------------------------------------------

def test_shafa_selection_is_blocked_by_shelter():
    """杀伐先选中再直接失血：庇护能挡。"""
    e = _engine("shafa_shelter")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    _give_dw(p, "杀伐", x=3)
    before = enemy.current_hp

    r = e.execute_action("use_daowen", {"daowen_name": "杀伐", "target_ref": "enemy:0", "x": 3})

    assert r["success"], r
    assert enemy.current_hp == before, "杀伐是选中后直接失血，庇护应挡下"
    assert not any(s.name == "庇护" for s in enemy.status_effects)


def test_shafa_direct_hp_loss_is_not_blocked_by_huali():
    """杀伐是直接失血（非伤害），化力不挡。"""
    e = _engine("shafa_huali")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="化力", value=2, remaining_rounds=2, source="test"))
    _give_dw(p, "杀伐", x=3)
    before = enemy.current_hp

    r = e.execute_action("use_daowen", {"daowen_name": "杀伐", "target_ref": "enemy:0", "x": 3})

    assert r["success"], r
    assert enemy.current_hp == before - 9, "杀伐直接失血不应被化力抵消"
    assert sum(s.value for s in enemy.status_effects if s.name == "化力") == 2, "化力次数不应被直接失血消耗"


def test_non_selection_hp_loss_does_not_consume_shelter():
    """不经选中的失血（代价/直接失去生命）不消耗庇护。"""
    e = _engine("non_selection_hp_loss")
    p = e.state.player
    p.add_status(StatusEffect(name="庇护", value=2, remaining_rounds=-1, source="test"))
    before = p.current_hp

    e.combat._raw_hp_loss(p, 3, ctx=None)

    assert p.current_hp == before - 3
    assert sum(s.value for s in p.status_effects if s.name == "庇护") == 2


# ---------------------------------------------------------------------------
# 多目标：波及/共罪每目标独立选中结算
# ---------------------------------------------------------------------------

def test_boji_each_target_is_selected_independently_for_shelter():
    """波及X：每个目标各自算一次选中；有庇护的只挡该目标。"""
    e = _engine("boji_per_target")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    t1 = _add_target(e, name="靶A", hp=200)
    t2 = _add_target(e, name="靶B", hp=200)
    t2.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    _give_dw(p, "波及", x=2)

    r = e.execute_action("use_daowen", {
        "daowen_name": "波及", "x": 2,
        "dodge_targets": [
            {"target_ref": "enemy:0", "dodge": False, "blood_shadow": False},
            {"target_ref": "enemy:1", "dodge": False, "blood_shadow": False},
        ],
    })

    assert r["success"], r
    assert any(s.name == "波及" for s in t1.status_effects), "无庇护目标应被选中并受效果"
    assert not any(s.name == "波及" for s in t2.status_effects), "有庇护目标应被本次选中挡下"
    assert not any(s.name == "庇护" for s in t2.status_effects)


@pytest.mark.xfail(strict=False, reason="现码bug：共罪在len(accepted)!=wave_count时把整次标记为fully_dodged并跳过效果；与注释'全体...才算全免'/每目标独立选中不符")
def test_gongzui_each_target_is_selected_independently_for_shelter():
    """共罪X：每个目标各自算一次选中；有庇护的只挡该目标加入。"""
    e = _engine("gongzui_per_target")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    p.current_hp = p.blood_limit = 200
    t1 = _add_target(e, name="靶A", hp=200)
    t2 = _add_target(e, name="靶B", hp=200)
    t2.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    _give_dw(p, "共罪", x=2)

    r = e.execute_action("use_daowen", {
        "daowen_name": "共罪", "x": 2,
        "dodge_targets": [
            {"target_ref": "enemy:0", "dodge": False, "blood_shadow": False},
            {"target_ref": "enemy:1", "dodge": False, "blood_shadow": False},
        ],
    })

    assert r["success"], r
    assert any(s.name == "共罪" for s in t1.status_effects), "无庇护目标应被选中加入共罪"
    assert not any(s.name == "共罪" for s in t2.status_effects), "有庇护目标应被挡下"
    assert not any(s.name == "庇护" for s in t2.status_effects)


# ---------------------------------------------------------------------------
# 必中新语义（持续X，回合外无法发动道纹；不按选中次数消耗）
# 以下按用户裁定写；当前代码若仍是次数型/宽泛封锁，则 xfail。
# ---------------------------------------------------------------------------

@pytest.mark.xfail(strict=False, reason="裁定变更：必中改为持续X状态（回合外无法发动道纹），当前代码仍是次数型选中消耗")
def test_bizhong_is_duration_state_not_selection_count():
    """必中应为持续状态：选中不消耗次数/层数，持续回合按状态递减。"""
    e = _engine("bizhong_duration_not_count")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    _give_dw(p, "化力", x=1)
    # 施加持续型必中（新语义：持续2回合）
    e.combat.grant_bizhong(p, 2)
    bizhong = [s for s in p.status_effects if s.name == "必中"]
    assert bizhong, "应有必中状态"
    # 新语义：持续状态（remaining_rounds>0），不是次数层数。
    assert bizhong[0].remaining_rounds == 2
    assert not hasattr(p, "_bizhong_left") or int(getattr(p, "_bizhong_left", 0) or 0) == 0

    # 发生一次敌对选中（自己对敌方发动道纹）不应消耗必中持续时间。
    r = e.execute_action("use_daowen", {"daowen_name": "化力", "target_ref": "enemy:0", "x": 1})
    assert r["success"], r
    bizhong_after = [s for s in p.status_effects if s.name == "必中"]
    assert bizhong_after and bizhong_after[0].remaining_rounds == 2, "选中不应消耗必中持续时间"


@pytest.mark.xfail(strict=False, reason="裁定变更：必中只禁回合外发动道纹，不禁闪避等其他回合外反制；当前out_of_turn_blocked过宽")
def test_bizhong_duration_does_not_block_out_of_turn_dodge():
    """必中持续期间目标不能回合外发动道纹，但不应禁止闪避（反制手段）。"""
    e = _engine("bizhong_not_block_dodge")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e, speed=3)
    enemy.add_status(StatusEffect(name="必中", value=1, remaining_rounds=2, source="test"))
    _give_dw(p, "杀伐", x=1)
    before = enemy.current_hp

    # 玩家回合外/敌方视角不是重点；这里直接验证：带必中持续的目标仍可闪避一次选中。
    # 使用攻击路径最直接：攻击是选中，闪避是回合外反应，不是发动道纹。
    hit = e.combat.resolve_attack(p, enemy, count=1, power=5, dodge=True)

    assert hit.get("dodge_success") is True, hit
    assert enemy.current_hp == before


@pytest.mark.xfail(strict=False, reason="裁定变更：必中持续X应阻止回合外发动道纹；当前未对道纹发动做该约束（仅有out_of_turn_blocked用于反应）")
def test_bizhong_duration_blocks_out_of_turn_daowen_cast():
    """必中持续期间：目标回合外无法发动道纹（窄约束，不禁其他反制）。"""
    e = _engine("bizhong_blocks_oot_daowen")
    p = e.state.player
    enemy = _add_target(e)
    # 给敌人一个可发动的道纹和资源
    enemy.current_mana = enemy.mana_limit = 99
    _give_dw(enemy, "杀伐", x=1)
    # 敌人处于必中持续状态
    enemy.add_status(StatusEffect(name="必中", value=1, remaining_rounds=2, source="test"))
    # 模拟：在非自己回合窗口尝试发动道纹（回合外）。
    # 具体接入点以阶段3实现为准；此测试先表达语义。
    # 若引擎提供 out_of_turn_daowen_blocked / can_cast_daowen_out_of_turn，则断言它。
    blocked = e.combat.out_of_turn_daowen_blocked(enemy) if hasattr(e.combat, "out_of_turn_daowen_blocked") else None
    assert blocked is True
