# 层级：规则层
"""【搏命】删除护栏：扭曲都市旧名与后续同名衍生均不得复活。"""
from __future__ import annotations

import pathlib

import pytest

from engine import derivatives as derivative_rules
from engine.daowen import DaoWenEngine, ResonanceEngine, normalize_daowen_name

ROOT = pathlib.Path(__file__).resolve().parent.parent

# 生产代码与 sim 工具都不许再出现【搏命】的运行态标识。
# 允许出现在“已删除”说明性注释里，故按标识符而非中文名校验。
FORBIDDEN = ("calculate_boming",)
SCAN = [
    "engine/daowen.py", "engine/combat.py", "engine/combat_hooks.py", "engine/api.py",
    "engine/models.py", "engine/battle_report.py", "engine/gamedata.py",
    "engine/combat_parts/daowen_effect.py", "engine/combat_parts/damage_death.py",
    "sim/balance_sim.py", "sim/audit_monsters.py", "sim/monster_targets.py",
]


def test_twisted_tetrahedra_keep_the_deleted_slot_empty():
    edges = ResonanceEngine.edges_of_region("扭曲都市")
    assert ("增殖", "反转", "饥饿") in edges
    assert ("增殖", "转换", "扭曲") in edges
    assert ("增殖", "曲解", "坏死") in edges
    # 删除旧节点后不补位、不重排：两个节点组仍各为4节点、6条既有边。
    for name, tetra in ResonanceEngine.tetrahedra_of_region("扭曲都市").items():
        nodes = {n for src, _r, dst in tetra for n in (src, dst)}
        assert len(nodes) == 4, f"{name} 不是节点组"
        assert len(tetra) == 6, f"{name} 边数不是6"
        counts = {r: [x for _s, x, _d in tetra].count(r) for r in ("反转", "转换", "曲解")}
        assert counts == {"反转": 2, "转换": 2, "曲解": 2}
    DaoWenEngine.register_all()
    assert "增殖" in DaoWenEngine._registry


def test_no_runtime_trace_left_in_production_or_sim():
    """静态：生产代码与 sim 工具不再含【搏命】运行态标识。"""
    for rel in SCAN:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for token in FORBIDDEN:
            assert token not in text, f"{rel} 仍含 {token}"


def test_boming_and_its_old_name_are_not_active():
    DaoWenEngine.register_all()
    assert "搏命" not in DaoWenEngine.list_all()
    assert "搏命" not in derivative_rules.BY_NAME
    assert "搏命" not in derivative_rules.pool_of("聚能")
    assert "疾贷" not in derivative_rules.DERIVATIVE_ALIASES
    # 删除名不再借兼容映射进入任何现役效果；旧存档中的原名保留为不可解析历史数据。
    assert normalize_daowen_name("疾贷") == "疾贷"
    with pytest.raises(ValueError, match="未知道纹"):
        DaoWenEngine.resolve("搏命", 1)
    with pytest.raises(ValueError, match="未知道纹"):
        DaoWenEngine.resolve("疾贷", 1)
    assert "僵化" not in DaoWenEngine.list_all()
    assert not hasattr(DaoWenEngine, "calculate_boming")
