# 层级：规则层
"""【衍生道纹】池：单途径收束、形态差异与旧名边界（·第二轮）。

第一轮把【连击】六通道拆成六条「效果恒同、只换支付途径」的衍生；第二轮用户
裁定后改为：

* 只保留**一条**多段低伤（【连击】生命2X），其余改伤害表现——
  【断脉】单段+无视格挡、【买命】直接失去生命、【冲击】除目标外全体；
* 属性点途径走通用口径：真+假、先假后真；
* 取消枯竭途径（枯竭是特殊机制代价，不是资源）；
* 第2批§5：删【虚耗】（后天池10→9）；断脉/折年/疯长/自愈改收属性点X，
  效果依次为6X伤害无视格挡、6X法力、4X回复双倍癌变记账、36X自愈；
* 改名：连珠→连击（旧名只在读入边界归一）、血伐→断脉、碎伐／伪伐→买命、燃血→燃命、折寿→折年。
* 后续删除【搏命】及其旧名【疾贷】的现行映射。

本文件锁：每条衍生只有一条支付途径；同域不同形态；战斗中真实落账；旧名边界。
"""
import pytest

from engine import derivatives as derivative_rules
from engine.api import GameEngine
from engine.gamedata import BIRTH_DAOWEN
from engine.daowen import DaoWenEngine, normalize_daowen_name
from engine.models import Entity, DaoWen, DaoWenInstance
from engine.monsters import make_monster_entity

from tests.setup_support import begin_battle, begin_round, finish_initial_daowen


# ---------- 计算层：每条衍生只有一条途径 ----------

@pytest.mark.parametrize("name,cost_key,amount,cost_type", [
    ("连击", "cost_hp", 14, "生命"),
    ("断脉", "cost_attribute_points", 7, "属性点"),
    ("买命", "cost_attribute_points", 7, "属性点"),
    ("冲击", "cost", 7, "消耗"),
    ("燃命", "cost_hp", 28, "生命"),
    ("折年", "cost_attribute_points", 7, "属性点"),
    ("疯长", "cost_attribute_points", 7, "属性点"),
    ("自愈", "cost_attribute_points", 7, "属性点"),
])
def test_derivative_has_exactly_one_channel(name, cost_key, amount, cost_type):
    DaoWenEngine.register_all()
    calc = DaoWenEngine.resolve(name, 7)
    assert calc["cost_type"] == cost_type
    assert calc[cost_key] == amount
    assert not derivative_rules.is_derivative(name), f"{name} 已是普通后天，不是衍生类别"
    amount_keys = [k for k in calc
                   if k != "cost_type" and (k.startswith("cost_") or k == "cost")]
    assert amount_keys == [cost_key], f"{name} 出现了第二条支付途径: {amount_keys}"
    kind = derivative_rules.spec_of(name).cost_kind
    label = "本回合攻击力" if kind == "攻击力" else kind
    assert f"支付：{label}{amount}" in calc["summary"]


def test_shafa_pool_is_one_pool_with_four_forms():
    # 2026-12-21：原衍生池牌全部改为普通后天，不再属于静态衍生发现池（§5 删【虚耗】后为 9 牌）。
    for name in ("连击", "断脉", "买命", "冲击"):
        assert not derivative_rules.is_derivative(name)
        assert name not in derivative_rules.pool_of("杀伐")


@pytest.mark.parametrize("name,key,value", [
    ("连击", "hits", 7),                # 1 段/X
    ("断脉", "target_damage", 42),      # 6X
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


@pytest.mark.parametrize("name,mana", [("燃命", 7), ("折年", 42)])
def test_touzhi_derivatives_gain_mana(name, mana):
    """聚能域都换成法力：燃命X换X、折年属性点X换6X（§5）。"""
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
    """假属性点与枯竭两条途径已取消：旧条目不注册，旧名映射到现役条目。"""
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
    ("血债", "连击"), ("连珠", "连击"), ("血伐", "断脉"), ("碎伐", "买命"),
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
    dw = DaoWen(name="连珠", formula="", cost_type="生命", cost_formula="X", effect_formula="")
    assert dw.name == "连击"


def test_monster_panel_old_name_normalized():
    m = make_monster_entity({
        "name": "旧面板怪", "blood_limit": 30,  
        "dao_wen": {"血债": 2},
    })
    # 2026-12-21：出生只自带【阴阳】（唯一免页牌），怪物不再出生自带全部先天。
    assert list(m.dao_wen) == list(BIRTH_DAOWEN) + ["连击"]
    assert m.dao_wen["连击"].dao_wen.name == "连击"


def test_load_migration_renames_entity_daowen(tmp_path):
    e = GameEngine(db_path=str(tmp_path / "t.db"), rng_seed=1)
    p = Entity("旧档人", "轮回者", blood_limit=60, current_hp=60, )
    e.state.player = p
    p.dao_wen["血债"] = DaoWenInstance(
        DaoWen(name="连击", formula="", cost_type="生命", cost_formula="X", effect_formula=""),
        x_value=3)
    p.dao_wen["血债"].dao_wen.name = "血债"
    assert e._migrate_legacy_xuezhai_names() is True
    assert list(p.dao_wen) == list(BIRTH_DAOWEN) + ["连击"]
    assert p.dao_wen["连击"].dao_wen.name == "连击"
    assert p.dao_wen["连击"].x_value == 3
    assert e._migrate_legacy_xuezhai_names() is False


# ---------- 战斗层：单途径支付真实落账、形态真实生效 ----------

def _setup_battle(tmp_path, daowen_name="连击"):
    e = GameEngine(db_path=str(tmp_path / "test.db"), rng_seed=4)
    e.execute_action("setup_attributes", {
        "name": "衍生手", "blood_points": 5,  "mana_points": 12})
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
               )
    e.state.enemies[:] = [m]
    begin_round(e)
    return e, p, m


def _cast(e, m, name, x):
    return e.execute_action("use_daowen", {
        "daowen_name": name, "x": x, "target": m.name, })


def test_battle_attribute_point_channel_derivative(tmp_path):
    """§5：【断脉】改收属性点X——真属性点减少、法力/血限不变，单段6X无视格挡。"""
    e, p, m = _setup_battle(tmp_path, "断脉")
    ap0 = e.state.attribute_points
    blood0 = p.blood_limit
    r = _cast(e, m, "断脉", 2)
    assert r["success"], r
    assert e.state.attribute_points == ap0 - 2
    assert p.blood_limit == blood0
    assert m.current_hp == 80 - 12     # 6X


def test_battle_shard_derivative_spends_fake_first(tmp_path):
    """【买命】走通用属性点口径：额度=真+假，实际扣除先假后真。"""
    e, p, m = _setup_battle(tmp_path, "买命")
    e.state.attribute_points, e.state.fake_attribute_points = 20, 40
    r = _cast(e, m, "买命", 3)
    assert r["success"], r
    assert e.state.fake_attribute_points == 40 - 3
    assert e.state.attribute_points == 20
    assert m.current_hp == 80 - 3


def test_battle_shard_derivative_falls_back_to_real(tmp_path):
    e, p, m = _setup_battle(tmp_path, "买命")
    e.state.attribute_points, e.state.fake_attribute_points = 20, 3
    r = _cast(e, m, "买命", 5)
    assert r["success"], r
    assert e.state.fake_attribute_points == 0 and e.state.attribute_points == 20 - 2
    assert m.current_hp == 80 - 5


def test_battle_shard_derivative_insufficient_rejected_cleanly(tmp_path):
    e, p, m = _setup_battle(tmp_path, "买命")
    e.state.attribute_points, e.state.fake_attribute_points = 2, 0
    r = _cast(e, m, "买命", 3)
    assert r["success"] is False
    assert e.state.attribute_points == 2 and m.current_hp == 80


def test_battle_pierce_derivative_ignores_shield(tmp_path):
    """【断脉】无视格挡：目标有格挡时生命照样掉6X，支付属性点4。"""
    e, p, m = _setup_battle(tmp_path, "断脉")
    m.shield = 30
    ap0 = e.state.attribute_points
    r = _cast(e, m, "断脉", 4)
    assert r["success"], r
    assert m.shield == 30, "无视格挡不得消耗格挡"
    assert m.current_hp == 80 - 24     # 6X 无视格挡
    assert e.state.attribute_points == ap0 - 4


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
    ally = Entity("同伴", "朋友", blood_limit=40, current_hp=40, )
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
        "daowen_name": "血债", "x": 1, "target": m.name, })
    assert r["success"] is False
    assert m.current_hp == 80


# ---------- 再生池：疯长／自愈 ----------

def test_zaisheng_pool_has_two_entries_after_xianfeng_removed():
    # 2026-12-21：疯长／自愈改为普通后天，不再属于【再生】的静态衍生池。
    assert "疯长" not in derivative_rules.pool_of("再生")
    assert "自愈" not in derivative_rules.pool_of("再生")
    assert not derivative_rules.is_derivative("疯长")
    assert not derivative_rules.is_derivative("自愈")


def test_battle_growth_derivative_double_counts_healing(tmp_path):
    """【疯长】回 4X 血（§5），但计入本场累计治疗量时按双倍记（更快撞癌变线）。"""
    e, p, m = _setup_battle(tmp_path, "疯长")
    ap0 = e.state.attribute_points
    m.current_hp = 10
    m.healed_this_battle = 0
    r = _cast(e, m, "疯长", 2)
    assert r["success"], r
    assert e.state.attribute_points == ap0 - 2, "改收属性点X"
    assert m.current_hp == 10 + 8, "4X 实际回血"
    assert m.healed_this_battle == 16, "记账翻倍：8 的回复按 16 累计"
    heal = next(fx for fx in r["execution"]["effects"] if fx["type"] == "heal")
    assert heal.get("heal_count_multiplier") == 2


def test_battle_self_heal_derivative_only_heals_caster_and_pays_blood_limit(tmp_path):
    """【自愈】只作用于自己：支付属性点X，回复36X生命（§5）；指定别人一律拒绝。"""
    e, p, m = _setup_battle(tmp_path, "自愈")
    blood_limit0 = p.blood_limit
    p.current_hp = 10
    rejected = _cast(e, m, "自愈", 2)
    assert rejected["success"] is False and "只作用于自身" in rejected["error"]
    assert p.current_hp == 10 and p.blood_limit == blood_limit0

    ap0 = e.state.attribute_points
    ok = e.execute_action("use_daowen", {"daowen_name": "自愈", "x": 2, })
    assert ok["success"], ok
    assert p.blood_limit == blood_limit0, "不再收血限"
    assert e.state.attribute_points == ap0 - 2
    assert p.current_hp == min(blood_limit0, 10 + 72), "36X 自身回复（受血限封顶）"
