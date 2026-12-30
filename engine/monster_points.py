"""普通地区怪物属性点公式（任务单一：地区化＋怪物公式，2026-12-29）。

本模块是公式与抽取逻辑的**唯一实现**，刻意不依赖引擎内部状态：
迁移到 engine_v2 时整文件原样搬走即可。所有随机一律走 `dice.auto_roll`
（记录种子、可复现），不使用模块级 `random`。

口径（与《规则正文》怪物准则第 7 条一致）：

* Σ：己方存活的轮回者／朋友／员工（含待命员工）每人
  `⌈血限÷6⌉ + 法限×2` 求和；不算怪物（含妖怪）、造物、NPC、流浪轮回者
  及其他敌方单位，不算属性点池存点，不算假属性点（含假点加到面板上的增量）。
* 每只怪点数 `P = ⌈2×Σ ÷ 人数⌉`（人数 0 按 1，Σ 0 按 25）。
* 面板：法限 `m` 在 `1 ～ ⌊(P−1)÷2⌋` 均匀随机（花 2m 点），血限 `(P−2m)×6`；
  `P<3` 时法限 0、血限 `P×6`。每只怪单独掷。
* 道纹 `⌈P÷20⌉`；偏爱与随机遗物各 `⌈P÷50⌉`。
"""
from __future__ import annotations

from fractions import Fraction
from math import ceil
from typing import Any, Iterable

BLOOD_LIMIT_PER_POINT = 6
MANA_LIMIT_POINTS = 2
DEFAULT_SIGMA = 25
DEFAULT_HEADCOUNT = 1

# 非己方身份：怪物、妖怪、造物、NPC、特殊角色（过路商人等）一律不计入 Σ。
_NON_PARTY_ENTITY_TYPES = {"怪物", "NPC", "造物", "妖怪", "特殊角色"}


def panel_cost(blood_limit: int, mana_limit: int) -> int:
    """属性点成本公式：`⌈血限÷6⌉ + 法限×2`。

    模拟与审计脚本一律引用本函数（sim/ 不再另设口径），真实面板合成见
    `entity_attribute_cost`。
    """
    for name, value in (("blood_limit", blood_limit), ("mana_limit", mana_limit)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    return (-(-int(blood_limit) // BLOOD_LIMIT_PER_POINT)
            + int(mana_limit) * MANA_LIMIT_POINTS)


def scale_panel_points(points: int, ratio: float) -> int:
    """按规则倍率放大面板折算值，向上取整，不经二进制浮点乘法。"""
    return ceil(points * Fraction(str(ratio)))


def entity_attribute_cost(entity: Any) -> int:
    """单个角色的属性点成本：`⌈血限÷6⌉ + 法限×2`，剔除假属性点加到面板上的增量。"""
    blood = max(0, int(getattr(entity, "blood_limit", 0) or 0)
                - int(getattr(entity, "_fake_panel_blood", 0) or 0))
    mana = max(0, int(getattr(entity, "mana_limit", 0) or 0)
               - int(getattr(entity, "_fake_panel_mana", 0) or 0))
    return panel_cost(blood, mana)


def is_party_member(entity: Any) -> bool:
    """3.2 口径：该实体是否计入己方人数与 Σ。

    只排身份，不排阵营： caller 只从己方容器（player/friends/employees/
    temp_friends）取实体，因此敌方容器里的流浪轮回者不会被计入。
    """
    if entity is None or not getattr(entity, "is_alive", False):
        return False
    # 造物与妖怪都是 is_created_being；无论如何都不算己方「人」。
    if getattr(entity, "is_created_being", False):
        return False
    return getattr(entity, "entity_type", "") not in _NON_PARTY_ENTITY_TYPES


def party_members(state: Any) -> list[Any]:
    """己方计数口径的成员列表：轮回者、朋友、员工（含待命）、临时朋友。"""
    members: list[Any] = []
    if getattr(state, "player", None) is not None:
        members.append(state.player)
    for group_name in ("friends", "employees", "temp_friends"):
        members.extend(getattr(state, group_name, []) or [])
    return [entity for entity in members if is_party_member(entity)]


def party_sigma(state: Any) -> int:
    """Σ：己方存活成员每人 `⌈血限÷6⌉ + 法限×2` 之和。"""
    return sum(entity_attribute_cost(entity) for entity in party_members(state))


def party_headcount(state: Any) -> int:
    """己方人数（含待命员工；兜底由调用方处理）。"""
    return len(party_members(state))


def monster_points(sigma: int, headcount: int) -> int:
    """每只怪的点数 `P = ⌈2×Σ ÷ 人数⌉`；人数 0 按 1，Σ 0 按 25。"""
    s = int(sigma)
    n = int(headcount)
    if n <= 0:
        n = DEFAULT_HEADCOUNT
    if s <= 0:
        s = DEFAULT_SIGMA
    return -(-(2 * s) // n)


def roll_mana_limit(points: int, dice: Any, roll_key: str) -> int:
    """法限 `m`：`1 ～ ⌊(P−1)÷2⌋` 均匀随机；`P<3` 时为 0。"""
    p = int(points)
    if p < 3:
        return 0
    upper = (p - 1) // 2
    roll = dice.auto_roll(roll_key, list(range(1, upper + 1)),
                          context=f"怪物法限随机（点数{p}）")
    return int(roll["selected"])


def allocate_panel(points: int, dice: Any, roll_key: str) -> tuple[int, int]:
    """按点数分配面板，返回 `(血限, 法限)`。"""
    p = int(points)
    mana = roll_mana_limit(p, dice, roll_key)
    blood = (p - 2 * mana) * BLOOD_LIMIT_PER_POINT if p >= 3 else p * BLOOD_LIMIT_PER_POINT
    return blood, mana


def daowen_count(points: int) -> int:
    """道纹数量 `⌈P÷20⌉`（出生自带【阴阳】不计）。"""
    return -(-int(points) // 20)


def preference_count(points: int) -> int:
    """偏爱数量 `⌈P÷50⌉`。"""
    return -(-int(points) // 50)


def relic_count(points: int) -> int:
    """随机遗物数量 `⌈P÷50⌉`。"""
    return -(-int(points) // 50)


def endless_points(sigma: int, evacuated_count: int) -> int:
    """无尽每只怪点数 `P = Σ × 已撤离地区数`（不除以人数）；Σ 为 0 按 25。"""
    s = int(sigma)
    if s <= 0:
        s = DEFAULT_SIGMA
    return s * max(1, int(evacuated_count))


def build_snapshot(state: Any, *, region: str, endless: bool,
                   evacuated_count: int) -> dict:
    """进入地区时的怪物快照。

    普通地区：`P = ⌈2×Σ ÷ 人数⌉`；无尽：`P = Σ × 已撤离地区数`。
    快照一旦落盘就不再随局内赚点／减员／加入／变形重算。
    """
    sigma = party_sigma(state)
    headcount = party_headcount(state)
    points = (endless_points(sigma, evacuated_count) if endless
              else monster_points(sigma, headcount))
    return {
        "sigma": int(sigma),
        "headcount": int(headcount),
        "points": int(points),
        "region": region,
        "endless": bool(endless),
        "evacuated_count": int(evacuated_count),
    }


def snapshot_monster_count(snapshot: dict) -> int:
    """本次投放的怪物只数 N：快照时的己方人数，兜底 1。"""
    if not snapshot:
        return 1
    if snapshot.get("endless"):
        # 无尽同样按快照人数投放（普通口径）。
        return max(1, int(snapshot.get("headcount", 0) or 0))
    return max(1, int(snapshot.get("headcount", 0) or 0))


def snapshot_points(snapshot: dict) -> int:
    """快照里每只怪的点数 P。"""
    return int((snapshot or {}).get("points", 0) or 0)
