"""
pytest - 副本专属道纹门禁（用户裁定）

规则：最初的副本专属道纹仅能通过残韵从**对应副本的怪物**身上转化获得；
获得之后才能学习该副本的其他专属道纹。其他副本的专属道纹一律不可获得。

覆盖：正常路径 / 边界条件 / 错误输入
"""
import os
import sys

import pytest

from tests.setup_support import finish_initial_daowen
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance
from engine.gamedata import REGION_EXCLUSIVE_DAOWEN, BLOODLINE_EXCLUSIVE_DAOWEN


def _engine(region="龙心谷"):
    e = GameEngine(db_path="/tmp/linji_tests/gate.db", rng_seed=1)
    e.execute_action("setup_attributes",
                     {"name": "贾凡", "blood_points": 11,  "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    # 2026-10-12 新增【承载上限】：30X[血限]=X 种道纹。本文件测的是「副本专属道纹门禁」，
    # 不是承载额度（额度由 tests/test_load_capacity.py 专测）。夹具的 11/8/6 分配只有
    # [血限]66 → 额度 2，会把门禁断言淹没在额度报错里，故抬高血限让额度不构成瓶颈。
    e.state.player.blood_limit = 150
    setup = e.execute_action("setup_choose_region", {"region": region})
    e.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    return e


def _learn(e, name):
    return e.execute_action("pre_battle_action",
                            {"sub_action": "学习", "sub": "daowen", "name": name})


# ---------- 正常路径 ----------

def test_common_daowen_always_learnable():
    """【典当】发现池保持原15项通用后天（封印→穿梭），不受副本门禁限制，但不进局外学习。

    2026-12-21：【学习】仅限尚未持有的先天道纹；破碎/再生/脆弱等普通后天在典当池里，
    却不能经局外 pre_battle_action【学习】直接习得。
    """
    from engine.daowen import DaoWenEngine
    from engine.gamedata import learnable_daowen_pool
    known = set(DaoWenEngine.list_all())
    pool = learnable_daowen_pool(owned=set(), region="龙心谷", known=known)
    assert {"破碎", "再生", "脆弱"} <= set(pool)
    assert set(pool) == {"全力", "再生", "压迫", "弱化", "强化", "必中", "操纵", "杀伐",
                         "束缚", "破碎", "穿梭", "篡改", "脆弱", "迟滞", "飞行"}
    assert "封印" not in pool and "逃离" not in pool
    e = _engine("龙心谷")
    for dw in ("破碎", "再生", "脆弱"):
        r = _learn(e, dw)
        assert not r["success"]
        assert "局外学习仅限尚未持有的先天道纹" in r["error"]


def test_race_exclusive_daowen_are_not_learnable_from_generic_pool():
    from engine.gamedata import learnability_error

    known = {"唤潮", "蜃景"}
    assert "鲛族专属道纹" in learnability_error("唤潮", owned=set(), region="沉沦海", known=known)
    assert "鲛族专属道纹" in learnability_error("蜃景", owned=set(), region="龙心谷", known=known)


def test_disaster_ward_is_retired_and_replaced_by_consumable():
    from engine.daowen import DaoWenEngine
    from engine.gamedata import learnability_error
    from pathlib import Path

    DaoWenEngine.register_all()
    assert "消灾" not in DaoWenEngine._registry
    assert "消灾" not in BLOODLINE_EXCLUSIVE_DAOWEN
    assert all("消灾" not in pool for pool in REGION_EXCLUSIVE_DAOWEN.values())
    root = Path(__file__).resolve().parents[1]
    crime_text = (root / "副本" / "罪孽都市.md").read_text(encoding="utf-8")
    loop = next(line for line in crime_text.splitlines() if "⇄" in line)
    assert "消灾" not in loop
    assert "通缉犯（66/4，假钞）" in crime_text
    item_index = (root / "物品索引.md").read_text(encoding="utf-8")
    assert "### 逆命筹" in item_index
    error = learnability_error("消灾", owned=set(), region="罪孽都市", known=set(DaoWenEngine._registry))
    assert "未知道纹" in error


def test_wave_is_sunken_sea_exclusive():
    """【波及】归属门禁可独立验证；沉沦海尚未接入完整副本运行时。"""
    from engine.gamedata import learnability_error

    known = {"波及"}
    rejected = learnability_error("波及", owned=set(), region="龙心谷", known=known)
    assert "沉沦海专属道纹" in rejected
    allowed = learnability_error("波及", owned={"大梦"}, region="沉沦海", known=known)
    assert allowed is None





def test_all_seven_common_daowen_are_learnable_outside_battle():
    """2026-12-21：局外【学习】只开放玩家尚未持有的 5 个非出生先天道纹。

    出生只有【阴阳】（免页）；聚能/召唤/传送/明灭/看破 经学习各占 1 张死者之页。
    原 7 种通用后天（全力/必中/飞行/破碎/强化/弱化/压迫）不能经局外【学习】习得。
    """
    for dw in ("聚能", "召唤", "传送", "明灭", "看破"):
        e = _engine("龙心谷")
        r = _learn(e, dw)
        assert r["success"], f"先天道纹{dw}应可通过局外【学习】习得：{r.get('error')}"
        assert dw in e.state.player.dao_wen
        assert dw in e.state.player.acquired_daowen
        # 再学同一个已持有先天会被判重拒绝。
        r_dup = _learn(e, dw)
        assert not r_dup["success"] and "已经掌握" in r_dup["error"]
    for dw in ("全力", "必中", "飞行", "破碎", "强化", "弱化", "压迫"):
        e = _engine("龙心谷")
        r = _learn(e, dw)
        assert not r["success"] and "局外学习仅限尚未持有的先天道纹" in r["error"]


def test_rejected_monster_daowen_does_not_mutate_player_state():
    """边界：被拒绝的学习不得改动属性点或已持有道纹。"""
    e = _engine("龙心谷")
    before = (e.state.attribute_points, set(e.state.player.dao_wen))
    r = _learn(e, "蒙蔽")
    assert not r["success"]
    assert (e.state.attribute_points, set(e.state.player.dao_wen)) == before


# ---------- 边界条件 ----------

def test_first_exclusive_cannot_be_learned_directly():
    """边界：未持有任何本副本专属道纹时，不能直接学习第一个"""
    from engine.daowen import DaoWenEngine
    from engine.gamedata import learnability_error
    e = _engine("扭曲都市")
    # 局外【学习】只对先天开放，副本专属后天一律走局内【学习】门禁报【学习】非先天：
    r = _learn(e, "变形")
    assert not r["success"]
    assert "局外学习仅限尚未持有的先天道纹" in r["error"]
    # 副本专属资格本身（残韵门禁）仍保留：未持有本副本专属时须先经残韵获得。
    known = set(DaoWenEngine.list_all())
    error = learnability_error("变形", owned=set(), region="扭曲都市", known=known)
    assert error and "残韵" in error
    assert learnability_error("变形", owned={"增殖"}, region="扭曲都市", known=known) is None


def test_rejected_learning_does_not_consume_or_change_state():
    """边界：被门禁拒绝时不得改变属性点或玩家道纹。"""
    e = _engine("龙心谷")
    before = (e.state.attribute_points, set(e.state.player.dao_wen))
    e.execute_action("pre_battle_action",
                     {"sub_action": "学习", "sub": "daowen", "name": "退化"})
    assert (e.state.attribute_points, set(e.state.player.dao_wen)) == before


def test_gate_applies_to_every_region():
    """边界：所有登记副本的专属池都必须拒绝跨副本学习；不要求副本已接入运行时。"""
    from engine.gamedata import learnability_error

    for region in REGION_EXCLUSIVE_DAOWEN:
        other = next(rg for rg in REGION_EXCLUSIVE_DAOWEN if rg != region)
        foreign = sorted(REGION_EXCLUSIVE_DAOWEN[other])[0]
        error = learnability_error(foreign, owned=set(), region=region, known={foreign})
        assert error is not None, f"{region}不应能学{other}的{foreign}"


# ---------- 错误输入 ----------




def test_unknown_daowen_still_rejected():
    """错误输入：不存在的道纹仍应被拒绝"""
    e = _engine("龙心谷")
    from engine.gamedata import learnability_error
    r = _learn(e, "根本不存在的道纹")
    assert not r["success"]
    assert "局外学习仅限尚未持有的先天道纹" in r["error"]
    # 【典当】发现池校验对未知注册名仍明确报「未知道纹」。
    error = learnability_error("根本不存在的道纹", owned=set(), region="龙心谷",
                               known={"杀伐"})
    assert "未知道纹" in error


def test_pools_are_disjoint():
    """非法配置：三个副本的专属道纹池不得有交集，否则归属判定有歧义"""
    regions = list(REGION_EXCLUSIVE_DAOWEN)
    for i in range(len(regions)):
        for j in range(i + 1, len(regions)):
            a, b = REGION_EXCLUSIVE_DAOWEN[regions[i]], REGION_EXCLUSIVE_DAOWEN[regions[j]]
            assert not (a & b), f"{regions[i]}与{regions[j]}专属道纹重叠：{a & b}"


def test_retired_dragon_and_monster_nodes_are_not_reintroduced():
    from engine.daowen import DaoWenEngine
    from engine.gamedata import learnability_error
    DaoWenEngine.register_all()
    known = set(DaoWenEngine._registry)
    for name in ("裂变", "龙鳞", "背负", "蒙蔽"):
        assert name not in known
        assert "未知道纹" in learnability_error(
            name, owned=set(), region="龙心谷", known=known)
