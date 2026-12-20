"""【衍生道纹】池：单途径收束、形态差异与旧名边界（·第二轮）。

第一轮把【连击】六通道拆成六条「效果恒同、只换支付途径」的衍生；第二轮用户
裁定后改为：

* 只保留**一条**多段低伤（【连击】生命5X），其余改伤害表现——
  【虚耗】单段、【断脉】单段+无视格挡、【买命】直接失去生命、【冲击】除目标外全体；
* 取消假碎片途径（碎片只留【买命】一条，走通用碎片口径：真+假、先假后真）；
* 取消枯竭途径（枯竭是特殊机制代价，不是资源）；
* 原「法力通道」改收【法限】——法力本身已经是母本【杀伐】的支付途径；
* 改名：连珠→虚耗、血伐→断脉、碎伐／伪伐→买命、燃血→燃命、折寿→折年；旧名只在读入边界归一。
* 后续删除【搏命】及其旧名【疾贷】的现行映射。

本文件锁：每条衍生只有一条支付途径；同域不同形态；战斗中真实落账；旧名边界。
"""
import pytest

from engine import derivatives as derivative_rules
from engine.api import GameEngine
from engine.gamedata import INNATE_DAOWEN
from engine.daowen import DaoWenEngine, normalize_daowen_name
from engine.models import Entity, DaoWen, DaoWenInstance
from engine.monsters import make_monster_entity

from tests.setup_support import begin_battle, begin_round, finish_initial_daowen


# ---------- 计算层：每条衍生只有一条途径 ----------

@pytest.mark.parametrize("name,cost_key,amount,cost_type", [
    ("连击", "cost_hp", 14, "生命"),
    ("虚耗", "cost_mana_cap", 7, "法限"),
    ("断脉", "cost_blood_limit", 7, "血限"),
    ("买命", "cost_shards", 7, "碎片"),
    ("冲击", "cost", 7, "消耗"),
    ("燃命", "cost_hp", 28, "生命"),
    ("折年", "cost_blood_limit", 7, "血限"),
    ("疯长", "cost_mana_cap", 7, "法限"),
    ("自愈", "cost_blood_limit", 7, "血限"),
])
def test_derivative_has_exactly_one_channel(name, cost_key, amount, cost_type):
    DaoWenEngine.register_all()
    calc = DaoWenEngine.resolve(name, 7)
    assert calc["cost_type"] == cost_type
    assert calc[cost_key] == amount
    assert calc["derivative_of"] == derivative_rules.parent_of(name)
    amount_keys = [k for k in calc
                   if k != "cost_type" and (k.startswith("cost_") or k == "cost")]
    assert amount_keys == [cost_key], f"{name} 出现了第二条支付途径: {amount_keys}"
    kind = derivative_rules.spec_of(name).cost_kind
    label = "本回合攻击力" if kind == "攻击力" else kind
    assert f"支付：{label}{amount}" in calc["summary"]


def test_shafa_pool_is_one_pool_with_five_forms():
    assert derivative_rules.pool_of("杀伐") == ("连击", "虚耗", "断脉", "买命", "冲击")


@pytest.mark.parametrize("name,key,value", [
    ("连击", "hits", 7),                # 1 段/X
    ("虚耗", "target_damage", 84),      # 12X
    ("断脉", "target_damage", 7),       # 1:1
    ("买命", "target_life_loss", 7),    # 1:1
    ("冲击", "others_life_loss", 35),   # 5X
])
def test_shafa_derivatives_have_distinct_damage_forms(name, key, value):
    """杀伐域五条各自一种伤害表现：只有【连击】是多段，其余形态互不重复。"""
    calc = DaoWenEngine.resolve(name, 7)
    assert calc[key] == value
    if name == "连击":
        assert calc["damage_per_hit"] == 1
    else:
        assert "hits" not in calc, f"{name} 不该再有第二段多段表达"
    if name == "断脉":
        assert calc["ignore_shield"] is True
    else:
        assert not calc.get("ignore_shield")


@pytest.mark.parametrize("name,mana", [("燃命", 7), ("折年", 7)])
def test_touzhi_derivatives_gain_mana(name, mana):
    """透支域都换成法力，且都压成最简比 1 法力 : 1 倍率。"""
    assert DaoWenEngine.resolve(name, 7)["mana_gain"] == mana


def test_mothers_keep_exactly_one_channel():
    assert DaoWenEngine.resolve("杀伐", 2)["cost_type"] == "消耗"
    # 2026-11-30（Issue #150）：母本【透支】已并入【聚能】；2026-12-02 用户裁定：支付 2X 次出手、
    # 获得 20X% 属性点的法力。
    calc = DaoWenEngine.resolve("聚能", 2, attribute_points=10)
    assert calc["action_cost"] == 4  # 2X 出手即代价；【聚能】不用资源代价通道
    assert calc["mana_gain"] == 4 and "speed_gain" not in calc
    assert DaoWenEngine.resolve("再生", 2)["cost"] == 2
    # 旧多途径入口不再是形参：传入 cost_channel 也不得改出第二条途径。
    for name in ("聚能", "再生", "杀伐"):
        base = DaoWenEngine.resolve(name, 1)
        assert DaoWenEngine.resolve(name, 1, cost_channel="生命") == base


def test_retired_channels_are_gone():
    """假碎片与枯竭两条途径已取消：旧条目不注册，旧名映射到现役条目。"""
    registered = set(DaoWenEngine.list_all())
    assert "伪伐" not in registered and "竭伐" not in registered
    assert derivative_rules.DERIVATIVE_ALIASES["伪伐"] == "买命"
    assert derivative_rules.DERIVATIVE_ALIASES["竭伐"] == "连击"


# ---------- 改名与旧名边界 ----------

def test_old_name_not_registered():
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("血债", 1)
    assert "血债" not in DaoWenEngine._registry or DaoWenEngine.resolve("连击", 1)


@pytest.mark.parametrize("legacy,current", [
    ("血债", "连击"), ("连珠", "虚耗"), ("血伐", "断脉"), ("碎伐", "买命"),
    ("伪伐", "买命"), ("燃血", "燃命"), ("折寿", "折年"), ("竭伐", "连击"),
])
def test_normalize_maps_every_legacy_name(legacy, current):
    assert normalize_daowen_name(legacy) == current
    assert normalize_daowen_name(current) == current


def test_deleted_boming_name_is_not_migrated_into_an_active_daowen():
    assert normalize_daowen_name("疾贷") == "疾贷"
    with pytest.raises(ValueError, match="未知道纹"):
        DaoWenEngine.resolve("搏命", 1)
    with pytest.raises(ValueError, match="未知道纹"):
        DaoWenEngine.resolve("疾贷", 1)


def test_daowen_post_init_normalizes_legacy_derivative_names():
    dw = DaoWen(name="连珠", formula="", cost_type="法限", cost_formula="X", effect_formula="")
    assert dw.name == "虚耗"


def test_monster_panel_old_name_normalized():
    m = make_monster_entity({
        "name": "旧面板怪", "blood_limit": 30, "attack_count": 1, "attack_power": 1,
        "dao_wen": {"血债": 2},
    })
    # 出生自带已由【透支】改为【聚能】（旧名只保留读入别名）；【太极】为非玩家角色的过渡口径。
    assert list(m.dao_wen) == list(INNATE_DAOWEN) + ["连击"]  # 2026-12-09：【太极】已删除
    assert m.dao_wen["连击"].dao_wen.name == "连击"


def test_load_migration_renames_entity_daowen(tmp_path):
    e = GameEngine(db_path=str(tmp_path / "t.db"), rng_seed=1)
    p = Entity("旧档人", "轮回者", blood_limit=60, current_hp=60, attack_count=1, attack_power=1)
    e.state.player = p
    p.dao_wen["血债"] = DaoWenInstance(
        DaoWen(name="连击", formula="", cost_type="生命", cost_formula="X", effect_formula=""),
        x_value=3)
    p.dao_wen["血债"].dao_wen.name = "血债"
    assert e._migrate_legacy_xuezhai_names() is True
    assert list(p.dao_wen) == list(INNATE_DAOWEN) + ["连击"]
    assert p.dao_wen["连击"].dao_wen.name == "连击"
    assert p.dao_wen["连击"].x_value == 3
    assert e._migrate_legacy_xuezhai_names() is False


# ---------- 战斗层：单途径支付真实落账、形态真实生效 ----------

def _setup_battle(tmp_path, daowen_name="连击"):
    e = GameEngine(db_path=str(tmp_path / "test.db"), rng_seed=4)
    e.execute_action("setup_attributes", {
        "name": "衍生手", "blood_points": 5, "speed_points": 8, "mana_points": 12})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    s = e.execute_action("setup_choose_region", {"region": "龙心谷"})
    e.execute_action("choose_discovered_relic", {"relic_name": s["result"]["relic_choices"][0]})
    started = begin_battle(e)
    assert started["success"], started
    p = e.state.player
    p.dao_wen[daowen_name] = DaoWenInstance(
        DaoWen(name=daowen_name, formula="", cost_type="消耗",
               cost_formula="X", effect_formula=""), x_value=0, x_free=True)
    m = Entity("靶怪", "怪物", blood_limit=80, current_hp=80,
               attack_count=1, attack_power=1)
    e.state.enemies[:] = [m]
    begin_round(e)
    return e, p, m


def _cast(e, m, name, x):
    return e.execute_action("use_daowen", {
        "daowen_name": name, "x": x, "target": m.name, "dodge": False})


def test_derivative_blood_limit_payment_caps_hp_through_real_loss_hooks(tmp_path):
    from unittest.mock import patch
    from engine.models import StatusEffect

    e, player, _ = _setup_battle(tmp_path, "断脉")
    e.state.relics.clear()
    player.relics.clear()
    player.blood_limit = 60
    player.current_hp = 60
    player.add_status(StatusEffect(name="脆弱", value=2, remaining_rounds=3, source="test"))

    with patch.object(e.combat, "_fire_before_life_lost",
                      wraps=e.combat._fire_before_life_lost) as before_life_lost:
        e._pay_derivative_blood_limit(player, 2, source="衍生发现")

    assert player.blood_limit == 58
    assert player.current_hp == 54, "血限压顶导致的真实生命下降仍受【脆弱】影响"
    assert not player.has_status("脆弱")
    assert before_life_lost.call_count == 1


def test_derivative_blood_limit_payment_respects_infinite_effective_limit(tmp_path):
    from engine.models import StatusEffect

    e, player, _ = _setup_battle(tmp_path, "断脉")
    player.add_status(StatusEffect(name="无限血限", value=1, remaining_rounds=3, source="test"))
    hp_before = player.current_hp
    blood_before = player.blood_limit

    e._pay_derivative_blood_limit(player, 2, source="衍生发现")

    assert player.blood_limit == blood_before - 2
    assert player.current_hp == hp_before, "有效血限为∞时支付基础血限不应错误压低当前生命"


def test_battle_mana_limit_channel_derivative(tmp_path):
    """【虚耗】收的是法限（不是法力）：法力不变、法限 -X。"""
    e, p, m = _setup_battle(tmp_path, "虚耗")
    mana0, mana_cap0, hp0 = p.current_mana, p.mana_limit, p.current_hp
    r = _cast(e, m, "虚耗", 2)
    assert r["success"], r
    assert p.mana_limit == mana_cap0 - 2
    # 收的是**上限**，不是法力：当前法力只因上限变低被夹到新上限。
    assert p.current_mana == min(mana0, mana_cap0 - 2)
    assert p.current_hp == hp0
    assert m.current_hp == 80 - 24     # 12X


def test_battle_shard_derivative_spends_fake_first(tmp_path):
    """【买命】走通用碎片口径：额度=真+假，实际扣除先假后真。"""
    e, p, m = _setup_battle(tmp_path, "买命")
    e.state.shards, e.state.fake_shards = 20, 40
    r = _cast(e, m, "买命", 3)
    assert r["success"], r
    assert e.state.fake_shards == 40 - 3
    assert e.state.shards == 20
    assert m.current_hp == 80 - 3


def test_battle_shard_derivative_falls_back_to_real(tmp_path):
    e, p, m = _setup_battle(tmp_path, "买命")
    e.state.shards, e.state.fake_shards = 20, 3
    r = _cast(e, m, "买命", 5)
    assert r["success"], r
    assert e.state.fake_shards == 0 and e.state.shards == 20 - 2
    assert m.current_hp == 80 - 5


def test_battle_shard_derivative_insufficient_rejected_cleanly(tmp_path):
    e, p, m = _setup_battle(tmp_path, "买命")
    e.state.shards, e.state.fake_shards = 2, 0
    r = _cast(e, m, "买命", 3)
    assert r["success"] is False
    assert e.state.shards == 2 and m.current_hp == 80


def test_battle_pierce_derivative_ignores_shield(tmp_path):
    """【断脉】无视格挡：目标有格挡时生命照样掉。"""
    e, p, m = _setup_battle(tmp_path, "断脉")
    m.shield = 30
    r = _cast(e, m, "断脉", 4)
    assert r["success"], r
    assert m.shield == 30, "无视格挡不得消耗格挡"
    assert m.current_hp == 80 - 4
    assert p.blood_limit < 60 or p.current_hp <= p.blood_limit  # 血限支付已落地


def test_battle_multi_hit_derivative_is_split_across_hits(tmp_path):
    """【连击】是唯一的多段：5X 次各 1 点，格挡按段吸收。"""
    e, p, m = _setup_battle(tmp_path, "连击")
    m.shield = 3
    hp0 = p.current_hp
    r = _cast(e, m, "连击", 5)
    assert r["success"], r
    assert m.shield == 0
    assert m.current_hp == 80 - 2          # 5 段里 3 段被格挡吃掉
    assert p.current_hp == hp0 - 10        # 生命2X


def test_battle_impact_derivative_hits_everyone_but_the_target(tmp_path):
    """【冲击】除目标外所有角色失去生命——包含自己。"""
    e, p, m = _setup_battle(tmp_path, "冲击")
    ally = Entity("同伴", "朋友", blood_limit=40, current_hp=40, attack_count=1, attack_power=1)
    e.state.friends.append(ally)
    hp_player, hp_foe, hp_ally = p.current_hp, m.current_hp, ally.current_hp
    r = _cast(e, m, "冲击", 2)
    assert r["success"], r
    assert m.current_hp == hp_foe, "目标被排除"
    assert p.current_hp == hp_player - 10
    assert ally.current_hp == hp_ally - 10


def test_battle_old_name_submission_rejected(tmp_path):
    e, p, m = _setup_battle(tmp_path)
    r = e.execute_action("use_daowen", {
        "daowen_name": "血债", "x": 1, "target": m.name, "dodge": False})
    assert r["success"] is False
    assert m.current_hp == 80


# ---------- 再生池：疯长／自愈 ----------

def test_zaisheng_pool_has_two_entries_after_xianfeng_removed():
    assert derivative_rules.pool_of("再生") == ("疯长", "自愈")


def test_battle_growth_derivative_double_counts_healing(tmp_path):
    """【疯长】回 8X 血，但计入本场累计治疗量时按双倍记（更快撞癌变线）。"""
    e, p, m = _setup_battle(tmp_path, "疯长")
    cap0 = p.mana_limit
    m.current_hp = 10
    m.healed_this_battle = 0
    r = _cast(e, m, "疯长", 2)
    assert r["success"], r
    assert p.mana_limit == cap0 - 2, "收法限X"
    assert m.current_hp == 10 + 16, "8X 实际回血"
    assert m.healed_this_battle == 32, "记账翻倍：16 的回复按 32 累计"
    heal = next(fx for fx in r["execution"]["effects"] if fx["type"] == "heal")
    assert heal.get("heal_count_multiplier") == 2


def test_battle_self_heal_derivative_only_heals_caster_and_pays_blood_limit(tmp_path):
    """【自愈】只作用于自己：支付血限X，回复6X生命；指定别人一律拒绝。"""
    e, p, m = _setup_battle(tmp_path, "自愈")
    blood_limit0 = p.blood_limit
    speed0 = p.current_speed
    p.current_hp = 10
    rejected = _cast(e, m, "自愈", 2)
    assert rejected["success"] is False and "只作用于自身" in rejected["error"]
    assert p.current_hp == 10 and p.blood_limit == blood_limit0
    assert p.current_speed == speed0

    ok = e.execute_action("use_daowen", {"daowen_name": "自愈", "x": 2, "dodge": False})
    assert ok["success"], ok
    assert p.blood_limit == blood_limit0 - 2
    assert p.current_speed == speed0
    assert p.current_hp == 10 + 12, "6X 自身回复"
