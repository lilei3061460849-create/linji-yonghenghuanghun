# 层级：规则层
"""死者之页容量回归。

承载＝【死者之页】当前耐久（开局3/3，与血限脱钩）；先天道纹一律不占页，后天道纹每种1页，
遗物（含消耗品／法器）每件1页；怪物不受页数约束（usage恒0）。
标了 roomy_death_pages 的用例以 10/10 起步，测记账与事务口径。
"""
import pickle
import pytest
from engine.models import Entity, Relic, Consumable, DaoWen, DaoWenInstance
from engine.death_pages import bind_resources, can_accept, usage, growth_error
from tests.test_world_consumables import engine, pickup_world


def grant_dw(p, name):
    p.dao_wen[name] = DaoWenInstance(DaoWen(name, "", "", "", ""))


@pytest.mark.parametrize("blood", [0, 1, 29, 30, 300, 3000])
def test_everyone_defaults_to_three_independent_of_blood(blood):
    p = Entity("P", "轮回者", blood_limit=blood)
    assert p.load_capacity == 3
    p.add_death_pages(7)
    p.relics.clear()
    p.dao_wen.clear()  # 清空只为测"空页"口径；先天道纹本就不占页（B8）。
    assert p.daowen_capacity == 10
    grant_dw(p, "杀伐")
    p.relics.append(Relic("叠鳞甲", ""))
    p.consumables.append(Consumable("破障晶", "", 2, 2))
    p.artifacts.append("法器甲")
    # A2：后天道纹1 + 遗物1 + 消耗品1 + 法器1 = 4 页；道纹可用页 = 10 − 非道纹3 = 7。
    assert p.pages_used == 4 and p.daowen_capacity == 7
    p.blood_limit = 1
    assert p.pages_used == 4 and p.load_capacity == 10
    # A2：遗物每件占1页，再持有5件遗物 → 9页。
    p.relics.extend(Relic(f"额外{i}", "") for i in range(5))
    assert p.pages_used == 9
    # B8：怪物灵魂扭曲不受页数约束，usage恒0。
    m = Entity("M", "怪物", blood_limit=blood)
    assert m.load_capacity == 3
    grant_dw(m, "杀伐")
    m.relics.append(Relic("偏爱甲", ""))
    assert m.pages_used == 0 and m.daowen_capacity == 3


@pytest.mark.usefixtures("roomy_death_pages")
def test_four_categories_share_pages_and_duplicates_do_not_charge_twice(tmp_path):
    e = engine(tmp_path); p = e.state.player
    # B8：先天不占页；A2：后天道纹每种1页、遗物/消耗品/法器每件1页（同名第二件另占1页）。
    for i in range(6): grant_dw(p, f"纹{i}")
    e.state.relics = [Relic("甲", "", enabled=False)]
    e.state.consumables = [Consumable("乙", "", 2, 2), Consumable("乙", "", 0, 2)]
    e.state.artifacts_owned = ["丙"]
    bind_resources(e.state)
    # 后天道纹6 + 遗物甲1 + 消耗品乙两件2 + 法器丙1 = 10 页满页；道纹可用页 = 10 − 非道纹4 = 6。
    assert p.pages_used == 10
    assert p.daowen_capacity == 6
    assert not can_accept(p, "消耗品", "丁") and not can_accept(p, "消耗品", "乙")
    del p.dao_wen["纹0"]
    assert p.pages_used == 9 and can_accept(p, "消耗品", "丁")


@pytest.mark.usefixtures("roomy_death_pages")
@pytest.mark.parametrize("kind", ["道纹", "法器", "消耗品"])
def test_transaction_rejects_eleventh_kind_without_charging_or_advancing_rng(tmp_path, monkeypatch, kind):
    e = engine(tmp_path); p = e.state.player
    for i in range(10): grant_dw(p, str(i))  # 先天道纹不占页：10 种后天道纹刚好满页
    e.state.attribute_points = 20
    rng = e.dice._rng.getstate()
    def fake_action(action, params):
        e.state.attribute_points -= 10
        e.dice.auto_roll("page_failure", [1, 2, 3])
        if kind == "道纹": grant_dw(p, "新纹")
        if kind == "遗物": e.state.relics.append(Relic("新遗物", ""))
        if kind == "消耗品": e.state.consumables.append(Consumable("新物", "", 1, 1))
        if kind == "法器": e.state.artifacts_owned.append("新法器")
        return {"success": True}
    monkeypatch.setattr(e, "_dispatch_action", fake_action)
    result = e.execute_action("world_status", {})
    assert not result["success"] and "死者之页" in result["error"]
    assert p.pages_used == 10 and len(p.acquired_daowen) == 10
    assert e.state.attribute_points == 20 and e.dice._rng.getstate() == rng
    assert not e.state.artifacts_owned and not e.state.relics and not e.state.consumables


def test_legacy_defaults_and_snapshot_preserve_pages(tmp_path):
    e = engine(tmp_path); p = e.state.player
    del p.death_page_count
    assert p.load_capacity == 3
    p.death_page_count = 12
    assert pickle.loads(pickle.dumps(p)).load_capacity == 12
    assert e._deserialize_entity_full(e._serialize_entity_full(p)).load_capacity == 12


@pytest.mark.usefixtures("roomy_death_pages")
def test_full_pages_leave_map_item_and_allow_same_type_pickup(tmp_path):
    from engine.world_consumables import collect_consumables
    e = engine(tmp_path)
    world, npc = pickup_world(e)
    for i in range(10): grant_dw(npc, str(i))  # 先天道纹不占页：10 种后天道纹刚好满页
    world.actors[npc.runtime_id].x = 3
    assert collect_consumables(world, e.state) == []
    assert world.map.locations["consumable_1"]["active"]
    del npc.dao_wen["0"]
    assert len(collect_consumables(world, e.state)) == 1
    assert npc.pages_used == 10


def test_relics_never_occupy_death_pages(tmp_path):
    """A2（覆盖2026-11-01旧口径）：遗物每件占1页；启用/停用只改状态、不改页数。"""
    e = engine(tmp_path); p = e.state.player
    p.blood_limit = 1
    e.state.relics = [Relic(str(i), "", enabled=True) for i in range(12)]
    bind_resources(e.state)
    pages_before = p.pages_used
    # 页数 = 后天道纹（先天不占，B8）+ 遗物每件1页。
    assert pages_before == len(p.acquired_daowen) + 12
    assert all(r.enabled for r in e.state.relics)
    # 启用/停用状态变化不影响死者之页（状态由明灭负责）
    e.state.relics[0].enabled = False
    assert p.pages_used == pages_before
    e.state.relics[0].enabled = True
    assert p.pages_used == pages_before


def test_legacy_overload_is_not_confiscated_but_cannot_grow(tmp_path):
    e = engine(tmp_path); p = e.state.player
    for i in range(12): grant_dw(p, str(i))
    before = usage(e.state)
    assert growth_error(e.state, before) is None
    grant_dw(p, "13")
    assert growth_error(e.state, before)


def test_player_map_full_pages_does_not_roll_back_movement(tmp_path):
    e = engine(tmp_path)
    world, npc = pickup_world(e)
    p = e.state.player
    for i in range(10): grant_dw(p, str(i))  # 先天道纹不占页：10 种后天道纹刚好满页
    world.actors[npc.runtime_id].x, world.actors[npc.runtime_id].y = 6, 6
    world.actors[p.runtime_id].x = 2
    e.state.world_state = world.to_dict()
    result = e.execute_action("world_move", {"x": 3, "y": 1})
    assert result["success"], result
    assert not e.state.consumables
    assert e.state.world_state["clock"]["turn"] == 1
    assert e.state.world_state["map"]["locations"]["consumable_1"]["active"]


def test_full_player_consumables_are_not_lost_in_character_snapshot(tmp_path):
    e = engine(tmp_path)
    e.state.consumables = [Consumable("破障晶", "", 1, 2)]
    p = e._deserialize_entity_full(e._serialize_entity_full(e.state.player))
    assert p.consumables[0].name == "破障晶" and p.consumables[0].current_uses == 1
    assert p.pages_used == 1  # 只有消耗品占1页；先天道纹不占页（2026-12-01）
