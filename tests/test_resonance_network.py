# 层级：规则层
"""
pytest - 残韵自由链完整性（引擎 FREE_EDGES 必须与规则正文自由链边集一致）

背景：现行杀伐闭环为10个节点；原杀伐/切割两轨已合并并持续去重。
规则正文声明的三条副本闭环与怪物原始道纹转化也必须完整登记，
导致对怪物面板道纹发动残韵必然失败。

覆盖：正常路径 / 边界条件 / 错误输入
"""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.daowen import (RESERVED_SLOT, ResonanceEngine as R, is_reserved_slot,
                           display_resonance_node)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rules_text() -> str:
    """规则正文事实源：规则正文.md#第四宇宙规则正文（见 AI_EXPERIENCE.md《文档分工与事实源》）。"""
    with open(os.path.join(ROOT, "规则正文.md"), encoding="utf-8") as f:
        return f.read()


def tetrahedron_spec(text: str | None = None) -> set:
    """从规则正文的节点组串解析出 (节点, 残韵, 节点) 三元组。

    关系表改为节点组，正文写法为
    「反转 A⇄B、C⇄D ｜ 转换 A⇄C、B⇄D ｜ 曲解 A⇄D、B⇄C」。
    """
    txt = text if text is not None else rules_text()
    spec = set()
    for line in txt.splitlines():
        if "⇄" not in line:
            continue
        for seg in re.split(r"[｜|]", line):
            m = re.search(r"(转换|反转|曲解)[：:]?\s*(.*)", seg)
            if not m:
                continue
            rtype = m.group(1)
            for left, right in re.findall(
                    r"([\u4e00-\u9fff·]+?)⇄([\u4e00-\u9fff·]+?)(?=[、，,；;]|\s|$)", m.group(2)):
                spec.add((left, rtype, right))
    return spec


def engine_edges() -> set:
    return {(s, t, d) for edges in R.CLOSED_LOOPS.values() for s, t, d in edges}


def engine_undirected_edges() -> set:
    """双向口径下的无向边：登记 (a,类型,b) 等价于 (b,类型,a)。"""
    return {tuple(sorted([(s, t), (d, t)])) for s, t, d in engine_edges()}


# ---------- 正常路径 ----------

# 2026-12-10 用户裁定删除，但《规则正文.md》按用户要求延后统一修改。
# 在规则正文同步前，这些道纹的旧边允许“引擎已删、正文待同步”。
PENDING_RULEBOOK_SYNC_DELETIONS = {"招架", "太极", "赦免", "贿赂"}


def test_all_readme_monster_transforms_registered():
    """正常路径：规则正文声明的每一条怪物原始道纹转化都必须在引擎中登记。

    转化途径改为双向，正文用 ⇄（历史写法 → 同样接受）。
    """
    txt = rules_text()
    spec = tetrahedron_spec(txt)
    assert spec, "未能从规则正文解析出自由链边集"
    missing = [e for e in spec
               if tuple(sorted([(e[0], e[1]), (e[2], e[1])])) not in engine_undirected_edges()]
    pending = [e for e in missing if e[0] in PENDING_RULEBOOK_SYNC_DELETIONS or e[2] in PENDING_RULEBOOK_SYNC_DELETIONS]
    real_missing = [e for e in missing if e not in pending]
    assert not real_missing, f"引擎缺失规则正文声明的转化：{sorted(real_missing)}"



def test_transform_paths_are_bidirectional():
    """真实道纹路径双向可达；遗物化节点只保留闭环边，不可获得。"""
    for s, t, d in engine_edges():
        assert any(p["target_daowen"] == display_resonance_node(d) and p["resonance_type"] == t
                   for p in R.get_available_resonance(s))
        assert any(p["target_daowen"] == display_resonance_node(s) and p["resonance_type"] == t
                   for p in R.get_available_resonance(d))
        if is_reserved_slot(d):
            assert is_reserved_slot(R.find_transformation(s, t, display_resonance_node(d)))
        else:
            assert R.find_transformation(s, t, d) == d, f"{s}--{t}-->{d} 正向不可达"
        if is_reserved_slot(s):
            assert is_reserved_slot(R.find_transformation(d, t, display_resonance_node(s)))
        else:
            assert R.find_transformation(d, t, s) == s, f"{d}--{t}-->{s} 反向不可达"


def test_monster_transform_branch_is_reversible():
    """自由链口径：强化/弱化/全力三纹的边按 100 边表双向可达；

    反转 强化⇄弱化、转换 强化⇄全力、曲解 弱化⇄全力；
    全力没有反转边、弱化没有转换边（自由链无此边 → 不可获得）。
    """
    assert R.find_transformation("弱化", "反转") == "强化"
    assert R.find_transformation("全力", "反转") is None
    assert R.find_transformation("强化", "转换") == "全力"
    assert R.find_transformation("弱化", "转换") is None
    assert R.find_transformation("弱化", "曲解") == "全力"
    assert R.find_transformation("寄生", "曲解") is None
    assert R.get_available_resonance("全力") == [
        {"resonance_type": "转换", "target_daowen": "强化", "direction": "反向", "loop": "自由链"},
        {"resonance_type": "曲解", "target_daowen": "弱化", "direction": "反向", "loop": "自由链"},
    ]
    # 无边不可获得：发动时直接拒绝，不消耗残韵、不改牌面。
    assert R.apply_resonance("全力", "反转", True, True)["success"] is False


def test_sunken_sea_former_draft_nodes_can_be_acquired_by_resonance():
    from engine.gamedata import UNIMPLEMENTED_DAOWEN
    for source, rtype, target in (
        ("回响", "转换", "波及"),
        ("波及", "反转", "流动"),
        ("大梦", "曲解", "冰冻"),
    ):
        assert target not in UNIMPLEMENTED_DAOWEN
        result = R.apply_resonance(source, rtype, caster_has_daowen=True,
                                   target_has_daowen=True, target_daowen=target)
        assert result["success"] is True and result["target"] == target


def test_race_exclusive_sunken_sea_nodes_cannot_be_acquired_by_resonance():
    for source, rtype, target in (
        ("遗忘", "曲解", "唤潮"),
        ("大梦", "曲解", "蜃景"),
    ):
        result = R.apply_resonance(source, rtype, caster_has_daowen=True,
                                   target_has_daowen=True, target_daowen=target)
        assert not result["success"]
        assert "不通向" in result["error"]


def test_region_tetrahedra_present():
    """自由链派生视图：各副本区域视图非空且边集是自由链 100 边的子集。"""
    free = {(s_, t_, d_) for s_, t_, d_ in R.FREE_EDGES}
    free_undir = {tuple(sorted([(s_, t_), (d_, t_)])) for s_, t_, d_ in free}
    for region in ("扭曲都市", "罪孽都市", "龙心谷", "乱葬岗", "沉沦海", "荒疫古城"):
        tetras = R.tetrahedra_of_region(region)
        assert tetras, f"{region} 应有自由链派生视图"
        for name, edges in tetras.items():
            assert edges, f"{name} 边集不应为空"
            for s_, t_, d_ in edges:
                assert tuple(sorted([(s_, t_), (d_, t_)])) in free_undir, \
                    f"{name} 边 {(s_, t_, d_)} 不在自由链中"
    # 永夜庭当前无派生节点登记（专属池未接入），其道纹仍在自由链中可达：
    assert R.find_transformation("不死", "反转") == "永生"


def test_monster_daowen_now_transformable():
    """正常路径：仍在册的原始怪物道纹必须有可用残韵路径。

    【疯狂】【减速】遗物化退出道纹体系，不再有残韵路径；
    【狂暴】2026-10-03 删除、【飞行】是状态。现存原始道纹只剩【全力】【必中】。
    """
    for dw in ("必中", "全力"):
        paths = R.get_available_resonance(dw)
        assert paths, f"{dw} 仍无残韵路径"


# ---------- 边界条件 ----------

def test_disaster_ward_is_removed_from_sin_city_loop():
    """自由链口径：【消灾】已删除，不在任何边上、无可用路径。"""
    assert not any(src == "消灾" or dst == "消灾" for src, _, dst in R.FREE_EDGES)
    assert R.get_available_resonance("消灾") == []
    assert R.find_transformation("假钞", "曲解") == "点金"
    # 交易只有反转边（⇄豪夺）；转换方向自由链无此边。
    assert R.find_transformation("交易", "转换") is None
    assert R.find_transformation("交易", "反转") == "豪夺"


def test_region_tetrahedra_are_complete_graphs():
    """自由链口径：每条无向边（节点对+类型）只登记一次，不重复声明。"""
    seen = {}
    for region in ("扭曲都市", "罪孽都市", "龙心谷", "乱葬岗",
                   "沉沦海", "荒疫古城"):
        for name, edges in R.tetrahedra_of_region(region).items():
            for s_, t_, d_ in edges:
                key = (tuple(sorted((s_, d_))), t_)
                assert key not in seen, f"{name} 边 {(s_, t_, d_)} 重复声明"
                seen[key] = name


def test_no_duplicate_declared_edge():
    """同源同残韵可保留多个显式分叉，但不得由引擎静默任选其一。"""
    outgoing = {}
    for source, resonance_type, target in engine_edges():
        outgoing.setdefault((source, resonance_type), set()).add(target)
    for (source, resonance_type), targets in outgoing.items():
        if len(targets) < 2:
            continue
        assert R.find_transformation(source, resonance_type) is None
        for target in targets:
            assert R.find_transformation(
                source, resonance_type, target_daowen=target) == target



def test_tetrahedra_have_no_ambiguous_single_outlet():
    """自由链口径：同一（源, 残韵）可有多个出口（显式分叉），须显式指定目标；

    无歧义边可直接查达，歧义边未指定目标时拒绝并列出候选。
    """
    assert R.is_ambiguous_path("杀伐", "转换") is True
    assert R.find_transformation("杀伐", "转换") is None
    assert R.find_transformation("杀伐", "转换", target_daowen="连击") == "连击"
    res = R.apply_resonance("杀伐", "反转", True, True, resonance_stock={"反转": 1})
    assert res["success"] is True and res["target"] == "再生"
    amb = R.apply_resonance("杀伐", "转换", True, True, resonance_stock=1)
    assert amb["success"] is False and amb.get("ambiguous") is True
    bad = R.apply_resonance("杀伐", "反转", True, True, resonance_stock={"反转": 1},
                            target_daowen="不存在的道纹")
    assert bad["success"] is False


def test_find_transformation_roundtrip():
    """真实道纹可双向查找；遗物化占位符不作为可获得结果。"""
    for s, t, d in engine_edges():
        if is_reserved_slot(d):
            assert is_reserved_slot(R.find_transformation(s, t, display_resonance_node(d)))
        else:
            assert R.find_transformation(s, t, d) == d
        if is_reserved_slot(s):
            assert is_reserved_slot(R.find_transformation(d, t, display_resonance_node(s)))
        else:
            assert R.find_transformation(d, t, s) == s


def test_unknown_daowen_has_no_path():
    """错误输入：不存在的道纹不得返回任何路径"""
    assert R.get_available_resonance("不存在的道纹") == []
    assert R.find_transformation("不存在的道纹", "反转") is None


def test_invalid_resonance_type_returns_none():
    """错误输入：非法残韵类型必须返回 None，不得静默命中"""
    assert R.find_transformation("杀伐", "乱写") is None
    assert R.find_transformation("杀伐", "") is None
