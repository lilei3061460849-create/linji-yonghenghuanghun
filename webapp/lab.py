"""自定义角色演武场：先配装，再直接开打。

与 ``webapp/server.py`` 的分工：

* 本模块只负责把用户的选择翻译成**一次合法的引擎开局**——血限/法限、遗物、
  道纹、消耗品、属性点/精力，以及本场对手；
* 界面仍然只是输入器，所有结算仍走 ``GameEngine.execute_action``。

口径（2026-11-09 用户需求：「手动实时控制角色，设定血限/法限、已有道纹/消耗品后
开始战斗」）：

* 属性默认遵守《规则正文》的 25 点预算；自由模式只在演武场里放开，
  **不写回规则、不改任何事实源**，退出本页即与正式对局无关；
* 道纹/遗物/消耗品只能从运行时已登记的名单里挑，避免造出引擎不认识的条目；
* 指定对手时走真实地图遭遇（``world.start_encounter`` + ``battle_start``），
  不另开一套战斗入口；按地区随机则沿用引擎自己的出怪配方。
"""
from __future__ import annotations

import copy
import os
import random
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from engine.api import GameEngine
from engine.consumables import WING_ITEM_SPECS, make_wing_item
from engine.daowen import DaoWenEngine
from engine.daowen_text import daowen_effects
from engine import derivatives as derivative_rules
from engine.events import EVENT_CONSUMABLES, TWISTED_TOOL_LIBRARY
from engine.models import MONSTER_MANA_RELIC, MONSTER_MANA_RELIC_EFFECT
from engine.gamedata import (
    FIRST_EMBRACE_DAOWEN,
    MONSTER_TRANSFORM_DAOWEN,
    ORIGINAL_MONSTER_DAOWEN,
    RACE_EXCLUSIVE_DAOWEN,
    REGION_EXCLUSIVE_DAOWEN,
    REGION_TIERS,
    SHAFA_LOOP_DAOWEN,
    UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN,
)
from engine.models import Consumable, Relic
from engine.monsters import assign_monster_preferences, make_monster_entity
from engine.world import WorldState

# 仓库根目录：演武场要读《全道纹索引》这类文档作为界面文案。
ROOT = Path(__file__).resolve().parents[1]

#: 演武场单场最多几只对手（地图遭遇的实际承载上限由 UI 与引擎共同决定）。
MAX_ENEMIES = 6
#: 属性自由模式的人为护栏：防止浏览器提交天文数字把引擎算崩。
MAX_BLOOD_LIMIT = 999
MAX_TIER_LIMIT = 99
MAX_SHARDS = 999_999
MAX_USES = 99
RETIRED_SHEET_FIELDS = {
    "speed_points", "speed_limit", "current_speed", "attack_count", "attack_power",
}

_OPTIONS: dict[str, Any] | None = None


# ---------------------------------------------------------------- 目录


def _daowen_effects() -> dict[str, str]:
    """道纹 → 效果条文（供界面「点一下就看到效果」）。

    解析逻辑与对局页共用 `engine.daowen_text`（同一份《全道纹索引》），
    不再各写一份：一处改口径，两个界面同时生效。
    """
    return daowen_effects()


def _daowen_groups() -> list[dict[str, Any]]:
    """把运行时道纹按获得方式分组，供界面勾选。

    「运行时」= ``DaoWenEngine.list_all()``。只在文档里出现、尚未注册效果的道纹
    一律不出现在名单里（用户勾到也结算不了）。
    """
    runtime = list(DaoWenEngine.list_all())
    available = set(runtime)
    groups: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(label: str, names: list[str] | tuple[str, ...], note: str = "") -> None:
        picked = [name for name in dict.fromkeys(names) if name in available and name not in seen]
        if not picked:
            return
        seen.update(picked)
        groups.append({"label": label, "names": picked, "note": note})

    # 衍生道纹可以像普通道纹一样直接放进角色卡的道纹栏，
    # 不必非得在局内花【转换】+血限2+属性点3 去发现。这里单独成组，名字与条文
    # 直接从 engine.derivatives 取，避免界面自建一份名单。
    add("普通后天", [spec.name for spec in derivative_rules.DERIVATIVE_SPECS],
        "普通后天 9 牌，按各自原支付与原效果发动、各占 1 张死者之页。")
    add("通用道纹", list(SHAFA_LOOP_DAOWEN),
        "开局【发现】只从这八种里抽；演武场里可任选。")
    add("原始怪物", sorted(ORIGINAL_MONSTER_DAOWEN))
    add("怪物转化", sorted(MONSTER_TRANSFORM_DAOWEN))
    for region, names in REGION_EXCLUSIVE_DAOWEN.items():
        add(f"{region}专属", sorted(names),
            "未接入运行时的地区道纹同样可在此勾选，仅用于演武场对局。")
    for race, names in RACE_EXCLUSIVE_DAOWEN.items():
        add(f"{race}专属", sorted(names))
    add("初拥之夜", sorted(FIRST_EMBRACE_DAOWEN))
    add("永夜庭（地区未接入）", sorted(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN))
    add("其他已实装", runtime)
    return groups


def _consumables() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name, (uses, effect) in TWISTED_TOOL_LIBRARY.items():
        items.append({"name": name, "kind": "工具库", "uses": int(uses), "effect": effect})
    for name, (uses, effect) in EVENT_CONSUMABLES.items():
        items.append({"name": name, "kind": "事件", "uses": int(uses), "effect": effect})
    for name, spec in WING_ITEM_SPECS.items():
        items.append({"name": name, "kind": "翼", "uses": int(spec["max_uses"]),
                      "effect": spec["effect"]})
    return items


def _regions(engine: GameEngine) -> list[dict[str, Any]]:
    regions = []
    for region, pool in engine.monster_pool.items():
        monsters = []
        for monster in pool:
            monsters.append({
                "name": monster["name"],
                "blood_limit": int(monster.get("blood_limit", 0)),
                "mana_limit": int(monster.get("mana_limit", 0) or 0),
                "daowen": sorted((monster.get("dao_wen") or {}).keys()),
            })
        regions.append({"name": region, "tier": int(REGION_TIERS.get(region, 1)),
                        "monsters": monsters})
    return regions


def options(refresh: bool = False) -> dict[str, Any]:
    """演武场可选项（进程内缓存；引擎数据不变时无需重算）。"""
    global _OPTIONS
    if _OPTIONS is not None and not refresh:
        return _OPTIONS
    engine = GameEngine(autosave=False, rng_seed=1)
    _OPTIONS = {
        "attributes": {
            "total_points": 25,
            "blood_per_point": 6,
            "points_per_mana": 2,
            "limits": {"blood": MAX_BLOOD_LIMIT, "mana": MAX_TIER_LIMIT,
                       "attribute_points": MAX_SHARDS, "uses": MAX_USES},
            "note": "规则模式：1 点=6 血限，2 点=1 法限，总和不超过 25；"
                    "自由模式直接填血限与法限，仅用于演武场。",
        },
        "regions": _regions(engine),
        "resonance": ["转换", "反转", "曲解"],
        "relics": [{"name": name, "effect": effect} for name, effect in GameEngine.RELIC_DEFS],
        "daowen_groups": _daowen_groups(),
        "daowen_effects": _daowen_effects(),
        "consumables": _consumables(),
        "terminal_artifacts": sorted(
            {name for pool in GameEngine.TERMINAL_ARTIFACTS.values() for name, _effect in pool}),
        "max_enemies": MAX_ENEMIES,
        "notes": [
            "演武场只写本进程的临时对局，不修改《规则正文》与任何数据源。",
            "指定对手时，角色会被直接放到地图遭遇里开打；战斗结算与正式对局完全一致。",
        ],
    }
    return _OPTIONS


# ---------------------------------------------------------------- 校验


def _as_int(value: Any, label: str, minimum: int = 0, maximum: int | None = None) -> int:
    if value in (None, ""):
        return minimum
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是整数") from None
    if number < minimum:
        raise ValueError(f"{label}不能小于{minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label}不能大于{maximum}")
    return number


def _as_name_list(value: Any, label: str) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        raise ValueError(f"{label}必须是名字列表")
    names = []
    for entry in value:
        if isinstance(entry, dict):
            entry = entry.get("name")
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(f"{label}含有空名字")
        names.append(entry.strip())
    return names


# ---------------------------------------------------------------- 开局


def _new_engine(payload: dict[str, Any]) -> GameEngine:
    workdir = tempfile.mkdtemp(prefix="linji-lab-")
    seed = payload.get("seed")
    engine = GameEngine(
        db_path=os.path.join(workdir, "rulings.db"),
        save_dir=os.path.join(workdir, "saves"),
        sealed_candidate_path=os.path.join(workdir, "sealed.json"),
        death_book_path=os.path.join(workdir, "death_book.md"),
        rng_seed=int(seed) if seed not in (None, "") else None,
        autosave=False,
    )
    # 演武场复制体不产页、不写档案。
    engine.combat.produce_death_pages = False
    return engine


def _set_limits(player: Any, blood: int, mana: int) -> None:
    """自由模式：直接改血限与法限，并把当前值回满。

    先写上限、再写当前值——实体绑定战斗引擎后 ``__setattr__`` 会把当前值压到
    上限以内，顺序反过来会白写一次。
    """
    player.blood_limit = max(1, blood)
    player.current_hp = player.blood_limit
    player.mana_limit = max(0, mana)
    player.current_mana = player.mana_limit


def _battle_slots(world: WorldState, origin: tuple[int, int], count: int) -> list[tuple[int, int]]:
    """找 ``count`` 个离玩家最近的空可通行格，供指定对手入场。"""
    occupied = {actor.position for actor in world.actors.values()}
    candidates: list[tuple[int, int]] = []
    width, height = world.map.width, world.map.height
    for y in range(height):
        for x in range(width):
            cell = (x, y)
            if cell == origin or cell in occupied or not world.map.is_passable(cell):
                continue
            candidates.append(cell)
    candidates.sort(key=lambda cell: (abs(cell[0] - origin[0]) + abs(cell[1] - origin[1]),
                                      cell[1], cell[0]))
    if len(candidates) < count:
        raise ValueError(f"地图太小，放不下{count}个对手；请换个更大的地图尺寸")
    return candidates[:count]


# ---------------------------------------------------------------- 角色卡

try:  # 包导入（from webapp import lab）与脚本导入（server.py 的 sys.path 口径）都支持
    from . import characters as roster
except ImportError:  # pragma: no cover - 只在直接跑脚本时走到
    import characters as roster


def _sheet_limits(sheet: dict[str, Any]) -> tuple[int, int]:
    """角色卡的血限与法限。"""
    if sheet["mode"] == "rule":
        return int(sheet["blood_points"]) * 6, int(sheet["mana_points"]) // 2
    return int(sheet["blood_limit"]), int(sheet["mana_limit"])


def _clean_roll(raw: Any) -> dict[str, list[int]]:
    """保存角色卡时保留血限/法限的随机区间（只做展示/再掷，不参与结算）。"""
    if not isinstance(raw, dict):
        return {}
    unknown = sorted(set(raw) - set(ROLL_FIELDS))
    if unknown:
        raise ValueError(f"随机区间包含不支持的字段：{', '.join(unknown)}")
    cleaned: dict[str, list[int]] = {}
    for key, (label, hard_min, hard_max) in ROLL_FIELDS.items():
        pair = raw.get(key)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        low = _as_int(pair[0], f"{label}下限", hard_min, hard_max)
        high = _as_int(pair[1], f"{label}上限", hard_min, hard_max)
        if low <= high:
            cleaned[key] = [low, high]
    return cleaned


def _check_daowen(names: list[str]) -> list[str]:
    runtime = set(DaoWenEngine.list_all())
    unknown = [name for name in names if name not in runtime]
    if unknown:
        raise ValueError(f"未实装的道纹：{'、'.join(unknown)}")
    return list(dict.fromkeys(names))


def _check_relics(names: list[str]) -> list[str]:
    defs = dict(GameEngine.RELIC_DEFS)
    unknown = [name for name in names if name not in defs]
    if unknown:
        raise ValueError(f"未知道的遗物：{'、'.join(unknown)}")
    return list(dict.fromkeys(names))


def _resolve_consumables(entries: list[Any]) -> list[dict[str, Any]]:
    """把「名字」或 ``{name, uses}`` 统一成 ``{name, uses}``（缺省取登记耐久）。"""
    catalog = {item["name"]: item for item in _consumables()}
    resolved = []
    for entry in entries:
        if isinstance(entry, str):
            name, uses = entry, None
        elif isinstance(entry, dict):
            name, uses = entry.get("name"), entry.get("uses")
        else:
            raise ValueError("消耗品必须是名字或 {name, uses}")
        if name not in catalog:
            raise ValueError(f"未登记的消耗品：{name}")
        if uses in (None, ""):
            uses = catalog[name]["uses"]
        resolved.append({"name": name, "uses": _as_int(uses, f"{name}的耐久", 1, MAX_USES)})
    return resolved


ROLL_FIELDS = {
    # 字段: (界面名, 下限, 上限)
    "blood": ("血限", 1, MAX_BLOOD_LIMIT),
    "mana": ("法限", 0, MAX_TIER_LIMIT),
}


def roll_limits(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """分别在血限和法限的 [min, max] 区间里等概率取一个整数。

    用途是 NPC / 造物这类「懒得想数值」的角色卡（）。
    - `payload["ranges"]` 形如 `{"blood": [30, 120], "mana": [1, 8]}`；
      省略的项用缺省区间。
    - 端点包含在内；min > max、越界都直接报错，不悄悄改成合法值。
    - `seed` 可选：给了就按它复现（测试/回放用），没给就真随机。
    """
    payload = payload or {}
    ranges = payload.get("ranges") or {}
    if not isinstance(ranges, dict):
        raise ValueError("ranges 必须是对象")
    unknown = sorted(set(ranges) - set(ROLL_FIELDS))
    if unknown:
        raise ValueError(f"随机区间仅支持血限/法限，不接受：{', '.join(unknown)}")
    seed = payload.get("seed")
    rng = random.Random(seed) if seed not in (None, "") else random.Random()
    defaults = {"blood": (30, 120), "mana": (1, 8)}
    picked: dict[str, int] = {}
    used: dict[str, list[int]] = {}
    for key, (label, hard_min, hard_max) in ROLL_FIELDS.items():
        raw = ranges.get(key, defaults[key])
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            raw = [raw, raw]
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise ValueError(f"{label}的区间必须是 [下限, 上限]")
        low = _as_int(raw[0], f"{label}下限", hard_min, hard_max)
        high = _as_int(raw[1], f"{label}上限", hard_min, hard_max)
        if low > high:
            raise ValueError(f"{label}下限不能高于上限（{low} > {high}）")
        picked[key] = rng.randint(low, high)
        used[key] = [low, high]
    return {
        "blood_limit": picked["blood"],
        "mana_limit": picked["mana"],
        "roll": used,
    }


# 角色卡可选阵营（）：轮回者＝玩家侧逻辑；怪物＝怪物侧逻辑。
FACTIONS = ("轮回者", "怪物")


def sheet_faction(sheet: dict[str, Any]) -> str:
    """旧卡没有 faction 字段，一律按轮回者读。"""
    return "怪物" if sheet.get("faction") == "怪物" else "轮回者"


def normalize_sheet(payload: dict[str, Any]) -> dict[str, Any]:
    """把请求体/旧存档规范成一张角色卡配方（只校验，不碰引擎）。"""
    if not isinstance(payload, dict):
        raise ValueError("角色卡必须是对象")
    # 旧卡可能还带 speed_points/speed_limit/attack_count 等已退役字段：
    # 读卡一律忽略（2026-12-30 任务清单 A），不报错、不进配方。
    payload = {k: v for k, v in payload.items()
               if k not in RETIRED_SHEET_FIELDS}
    name = str(payload.get("name") or "轮回者").strip()[:12] or "轮回者"
    # 角色卡自选阵营（轮回者/怪物）。选了什么阵营，开战就按
    # 那个阵营的逻辑运行——摆位与规则分支都跟阵营走，不按 A/B 槽位硬编码。
    faction = str(payload.get("faction") or "轮回者").strip()
    if faction not in FACTIONS:
        raise ValueError(f"阵营必须从 {list(FACTIONS)} 中选择")
    mode = "free" if str(payload.get("mode") or "rule") == "free" else "rule"
    resonance = str(payload.get("resonance") or "转换")
    if resonance not in options()["resonance"]:
        raise ValueError(f"残韵必须从 {options()['resonance']} 中选择")

    if mode == "rule":
        blood_points = _as_int(payload.get("blood_points", 11), "血限点", 0, 25)
        mana_points = _as_int(payload.get("mana_points", 6), "法限点", 0, 25)
        if blood_points + mana_points > 25:
            raise ValueError("规则模式下血限点与法限点之和不能超过 25")
        if mana_points % 2:
            raise ValueError("法限按 2 点一档计价，点数必须是偶数")
        sheet = {
            "mode": "rule",
            "blood_points": blood_points,
            "mana_points": mana_points,
            "attribute_points": 25 - blood_points - mana_points,
        }
    else:
        sheet = {
            "mode": "free",
            "blood_points": 0, "mana_points": 0,
            "blood_limit": _as_int(payload.get("blood_limit", 90), "血限", 1, MAX_BLOOD_LIMIT),
            "mana_limit": _as_int(payload.get("mana_limit", 5), "法限", 0, MAX_TIER_LIMIT),
            "attribute_points": _as_int(payload.get("attribute_points", 0), "属性点池", 0, 999),
        }
    blood, mana = _sheet_limits({**sheet, "name": name})
    sheet.update({
        "id": str(payload.get("id") or "").strip(),
        "name": name,
        "faction": faction,
        "resonance": resonance,
        # 规则模式的两个上限是派生值；存下来只为列表/对战展示，不当作独立事实源。
        "blood_limit": blood, "mana_limit": mana,
        "daowen": _check_daowen(_as_name_list(payload.get("daowen"), "道纹")) or ["杀伐"],
        "relics": _check_relics(_as_name_list(payload.get("relics"), "遗物")),
        "consumables": _resolve_consumables(payload.get("consumables") or []),
        "attribute_points": _as_int(payload.get("attribute_points", 20), "属性点", 0, MAX_SHARDS),
        "roll": _clean_roll(payload.get("roll")),
        # 精力是局外资源，不再作为角色卡属性出现在界面上；旧卡缺省按 0。
        "energy": _as_int(payload.get("energy", 0), "精力", 0, MAX_TIER_LIMIT),
    })
    return sheet


def save_sheet(payload: dict[str, Any]) -> dict[str, Any]:
    """保存 / 修改一张角色卡。"""
    sheet = normalize_sheet(payload)
    if not sheet["daowen"]:
        sheet["daowen"] = ["杀伐"]
    return roster.save_character(sheet)


def _seal_snapshot_from_archive(archive_id: str) -> dict[str, Any] | None:
    """按统一档案 id 取封存母板快照深拷贝（只读，调用方造复制体，永不回写）。"""
    for entry in roster.read_archive_entries():
        if entry.get("source") == "seal" and str(entry.get("id") or "") == str(archive_id or ""):
            snap = entry.get("snapshot")
            return copy.deepcopy(snap) if isinstance(snap, dict) else None
    return None


def seal_sheet_summaries() -> list[dict[str, Any]]:
    """统一档案中封存母板的列表摘要（演武场显示全部档案，E1）。

    字段与角色卡对齐供前端渲染，并带 source="seal"/tier 标记；母板调用走
    duel 的 kind="seal" 只读复制体路径，编辑入口见 E3。
    """
    out: list[dict[str, Any]] = []
    for entry in roster.read_archive_entries():
        if entry.get("source") != "seal":
            continue
        snap = entry.get("snapshot") if isinstance(entry.get("snapshot"), dict) else {}
        player = snap.get("player") if isinstance(snap.get("player"), dict) else {}
        dao_wen = player.get("dao_wen") if isinstance(player.get("dao_wen"), dict) else {}
        out.append({
            "id": entry.get("id") or "",
            "source": "seal",
            "tier": int(entry.get("tier") or 1),
            "name": player.get("name") or "封存母板",
            "faction": "轮回者",
            "blood_limit": player.get("blood_limit", 0),
            "mana_limit": player.get("mana_limit", 0),
            "daowen": sorted(dao_wen.keys()),
            "relics": [r["name"] for r in (snap.get("relics") or [])
                       if isinstance(r, dict) and r.get("name")],
            "readonly": True,
        })
    return out


def list_sheets() -> list[dict[str, Any]]:
    """演武场档案列表：手动角色卡 + 封存母板（统一档案全部条目）。"""
    sheets = roster.list_characters()
    for sheet in sheets:
        sheet.setdefault("source", "manual")
    sheets.extend(seal_sheet_summaries())
    return sheets


def delete_sheet(character_id: str) -> bool:
    return roster.delete_character(str(character_id or ""))


# ---------------------------------------------------------------- 封存母板编辑（E3）

_SEAL_NUM_MAX = 100000


def _registered_daowen_names() -> set[str]:
    return set(DaoWenEngine.list_all())


def _registered_relic_names() -> set[str]:
    # RELIC_DEFS 是 (名字, 效果) 元组列表；另加引擎内建的残韵核心与怪物偏爱遗物。
    from engine.models import MONSTER_MANA_RELIC, RESONANCE_CORE_NAME
    names = {name for name, _effect in GameEngine.RELIC_DEFS}
    return names | {MONSTER_MANA_RELIC, RESONANCE_CORE_NAME}


def _registered_artifact_names() -> set[str]:
    return {name for pool in GameEngine.TERMINAL_ARTIFACTS.values() for name, _ in pool}


def _seal_entities(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    player = snapshot.get("player") if isinstance(snapshot.get("player"), dict) else {}
    friends = [f for f in (snapshot.get("friends") or []) if isinstance(f, dict)]
    employees = [e for e in (snapshot.get("employees") or []) if isinstance(e, dict)]
    return [player] + friends + employees


def _check_added_names(label: str, stored: set[str], new: set[str],
                       registered: set[str], kind: str) -> None:
    added = new - stored
    bogus = sorted(added - registered)
    if bogus:
        raise ValueError(f"{label}新增{kind}未登记：{'、'.join(bogus)}"
                         f"（增删必须是引擎已登记条目）")


def _validate_seal_relics(label: str, stored_list: Any, new_list: Any,
                          registered: set[str]) -> list[dict[str, Any]]:
    if not isinstance(new_list, list):
        raise ValueError(f"{label}遗物必须是列表")
    stored_names = {r.get("name") for r in (stored_list or [])
                    if isinstance(r, dict) and r.get("name")}
    out: list[dict[str, Any]] = []
    new_names: set[str] = set()
    for relic in new_list:
        if not isinstance(relic, dict) or not str(relic.get("name") or "").strip():
            raise ValueError(f"{label}遗物条目缺少名字")
        entry = dict(relic)
        entry["name"] = str(entry["name"]).strip()
        new_names.add(entry["name"])
        for field in ("current_uses", "max_uses"):
            if entry.get(field) is not None:
                entry[field] = _as_int(entry[field], f"{label}遗物{entry['name']}{field}", 0, _SEAL_NUM_MAX)
        cur, mx = entry.get("current_uses"), entry.get("max_uses")
        if cur is not None and mx is not None and cur > mx:
            raise ValueError(f"{label}遗物{entry['name']}耐久当前值({cur})不能超过上限({mx})")
        out.append(entry)
    _check_added_names(label, stored_names, new_names, registered, "遗物")
    return out


def _validate_seal_entity(label: str, stored: dict[str, Any], ent: dict[str, Any],
                          daowen_registered: set[str], relic_registered: set[str]) -> None:
    """就地清洗单个实体字典（上限/当前值/属性点/道纹/遗物耐久）。"""
    ent["blood_limit"] = _as_int(ent.get("blood_limit", 1), f"{label}血限", 1, _SEAL_NUM_MAX)
    ent["current_hp"] = min(
        _as_int(ent.get("current_hp", ent["blood_limit"]), f"{label}当前生命", 0, _SEAL_NUM_MAX),
        ent["blood_limit"])
    ent["mana_limit"] = _as_int(ent.get("mana_limit", 0), f"{label}法限", 0, _SEAL_NUM_MAX)
    ent["current_mana"] = min(
        _as_int(ent.get("current_mana", ent["mana_limit"]), f"{label}当前法力", 0, _SEAL_NUM_MAX),
        ent["mana_limit"])
    if "speed_limit" in ent:
        ent["speed_limit"] = _as_int(ent["speed_limit"], f"{label}速限", 0, _SEAL_NUM_MAX)
    if "current_speed" in ent:
        ent["current_speed"] = _as_int(ent["current_speed"], f"{label}当前速度", 0, _SEAL_NUM_MAX)
    if "attribute_points" in ent:
        ent["attribute_points"] = _as_int(ent["attribute_points"], f"{label}属性点",
                                          -MAX_SHARDS, MAX_SHARDS)
    dao_wen = ent.get("dao_wen")
    if dao_wen is None:
        dao_wen = {}
    if not isinstance(dao_wen, dict):
        raise ValueError(f"{label}道纹必须是对象")
    stored_dao = stored.get("dao_wen") if isinstance(stored.get("dao_wen"), dict) else {}
    cleaned: dict[str, int] = {}
    for name, x_value in dao_wen.items():
        cname = str(name).strip()
        if not cname:
            raise ValueError(f"{label}道纹名不能为空")
        cleaned[cname] = _as_int(x_value, f"{label}道纹{cname}的X值", 0, _SEAL_NUM_MAX)
    _check_added_names(label, set(stored_dao.keys()), set(cleaned.keys()),
                       daowen_registered, "道纹")
    ent["dao_wen"] = cleaned
    if "relics" in ent:
        ent["relics"] = _validate_seal_relics(label, stored.get("relics"), ent.get("relics"),
                                              relic_registered)


def _validate_seal_snapshot_edit(stored: dict[str, Any], new: Any) -> dict[str, Any]:
    """校验并清洗封存母板编辑后的快照（E3）。

    法限/血限/当前值/属性点走整数口径（当前值钳制到上限内）；道纹、遗物、
    终音法器的**新增**名必须是引擎已登记条目，删除任意；快照里已存在但
    现已下架的名字按差集放行（存量兼容），不清空存量。
    """
    if not isinstance(new, dict):
        raise ValueError("封存快照必须是对象")
    out = copy.deepcopy(new)
    player = out.get("player")
    if not isinstance(player, dict) or not str(player.get("name") or "").strip():
        raise ValueError("封存快照缺少玩家实体（player.name 不能为空）")
    player["name"] = str(player["name"]).strip()
    daowen_registered = _registered_daowen_names()
    relic_registered = _registered_relic_names()
    stored_entities = _seal_entities(stored if isinstance(stored, dict) else {})
    for index, ent in enumerate(_seal_entities(out)):
        label = str(ent.get("name") or (f"单位{index + 1}"))
        stored_ent = stored_entities[index] if index < len(stored_entities) else {}
        _validate_seal_entity(label, stored_ent, ent, daowen_registered, relic_registered)
    if "relics" in out:
        out["relics"] = _validate_seal_relics("快照顶层", stored.get("relics") if isinstance(stored, dict) else None,
                                              out.get("relics"), relic_registered)
    if "attribute_points" in out:
        out["attribute_points"] = _as_int(out["attribute_points"], "快照属性点",
                                          -MAX_SHARDS, MAX_SHARDS)
    if "artifacts_owned" in out:
        artifacts = out["artifacts_owned"]
        if not isinstance(artifacts, list) or not all(isinstance(a, str) for a in artifacts):
            raise ValueError("终音法器必须是名字列表")
        stored_art = set(stored.get("artifacts_owned") or []) if isinstance(stored, dict) else set()
        _check_added_names("快照", stored_art, set(artifacts),
                           _registered_artifact_names(), "终音法器")
    return out


def get_seal_motherboard(archive_id: str) -> dict[str, Any]:
    """读取封存母板编辑视图（深拷贝，调用方改动不直接污染存档）。"""
    entry = roster.get_seal_entry(str(archive_id or ""))
    if entry is None:
        raise ValueError(f"封存母板不存在：统一档案中没有 id={archive_id}")
    return {"id": entry.get("id") or "", "tier": int(entry.get("tier") or 1),
            "snapshot": copy.deepcopy(entry.get("snapshot") or {})}


def save_seal_motherboard(archive_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """保存封存母板编辑（校验通过后写回统一档案同一条目；手动卡条目不动）。"""
    entry = roster.get_seal_entry(str(archive_id or ""))
    if entry is None:
        raise ValueError(f"封存母板不存在：统一档案中没有 id={archive_id}")
    cleaned = _validate_seal_snapshot_edit(entry.get("snapshot") or {}, snapshot)
    updated = roster.update_seal_snapshot(entry["id"], cleaned)
    return {"id": updated.get("id") or "", "tier": int(updated.get("tier") or 1),
            "snapshot": cleaned}


def delete_seal_motherboard(archive_id: str) -> bool:
    """删除封存母板（手动卡与跨轮回进度不动）。"""
    return roster.delete_seal(str(archive_id or ""))


# ---------------------------------------------------------------- 开局装配


def _regions_by_name() -> dict[str, dict[str, Any]]:
    return {region["name"]: region for region in options()["regions"]}


def _replace_relics(engine: GameEngine, names: list[str]) -> list[str]:
    """把开局随机发现的遗物换成用户勾选的名单。

    2026-12-10：启用槽上限已删除，默认启用。
    """
    defs = dict(GameEngine.RELIC_DEFS)
    engine.state.pending_relic_choices = []
    engine.state.pending_relic_source = ""
    engine.state.relics = [
        Relic(name=name, effect=defs[name], enabled=True)
        for name in names
    ]
    taken = {relic.name for relic in engine.state.relics}
    pool = list(getattr(engine.state, "relics_pool", []) or [])
    engine.state.relics_pool = [relic for relic in pool if relic.name not in taken]
    return [relic.name for relic in engine.state.relics]


def _grant_consumables(engine: GameEngine, resolved: list[dict[str, Any]]) -> list[dict[str, Any]]:
    catalog = {item["name"]: item for item in _consumables()}
    granted = []
    for entry in resolved:
        name, uses = entry["name"], int(entry["uses"])
        spec = catalog[name]
        if name in WING_ITEM_SPECS:
            item = make_wing_item(name)
            item.current_uses = uses
            item.max_uses = max(uses, int(WING_ITEM_SPECS[name]["max_uses"]))
        else:
            item = Consumable(name=name, effect=spec["effect"],
                              current_uses=uses, max_uses=uses)
        engine.state.consumables.append(item)
        granted.append({"name": name, "uses": item.current_uses, "max_uses": item.max_uses})
    return granted


def _apply_loadout(engine: GameEngine, sheet: dict[str, Any], region: str,
                   notes: list[str]) -> list[dict[str, Any]]:
    """按角色卡把引擎配置成开局状态（属性→遗物→道纹→残韵→地区→资源）。"""
    name = sheet["name"]
    if sheet["mode"] == "rule":
        setup = engine.execute_action("setup_attributes", {
            "name": name, "blood_points": sheet["blood_points"],
            "mana_points": sheet["mana_points"],
        })
    else:
        # 先用一组合法点数过开局流程，再把两个上限直接写成用户要的值。
        setup = engine.execute_action("setup_attributes", {
            "name": name, "blood_points": 25, "mana_points": 0,
        })
        if setup.get("success"):
            blood, mana = _sheet_limits(sheet)
            _set_limits(engine.state.player, blood, mana)
            engine.state.attribute_points = int(sheet["attribute_points"])
            notes.append(f"自由模式：血限/法限 {blood}/{mana} 已直接写入，"
                         f"不经过 25 点预算。")
    if not setup.get("success"):
        raise ValueError(f"属性分配失败：{setup.get('error')}")

    # 演武场不入地区（）：没选遗物就一件都没有——
    # 「进地区须持有一件遗物」是地区规则，不适用于演武场；开局随机发现
    # 只是候选（pending_relic_choices），不显式挑选就放弃掉，不落到角色身上。
    relics = list(sheet["relics"])
    if relics:
        _replace_relics(engine, relics)
    else:
        engine.state.pending_relic_choices = []
        engine.state.pending_relic_source = ""
        notes.append("未选遗物：演武场不给随机遗物（开局随机发现已放弃）")

    for daowen_name in sheet["daowen"]:
        engine._grant_named_daowen(engine.state.player, daowen_name)

    chosen = engine.execute_action("setup_choose_resonance",
                                   {"resonance_type": sheet["resonance"]})
    if not chosen.get("success"):
        raise ValueError(f"残韵选择失败：{chosen.get('error')}")

    # 演武场是特殊场景，不视为进地区（）：跳过 setup_choose_region
    # 的进地区门禁（须持遗物/先选残韵等都是地区规则），直接把引擎摆到局外开战相位。
    # region 在这里只决定「怪物池」口径（指定对手/按地区随机时从这里抽怪），
    # 不触发地区流程，也不做过路商人初始化。
    engine.state.unlocked_tier = max(int(REGION_TIERS.get(key, 1)) for key in _regions_by_name())
    engine.state.current_region = region
    engine.state.phase = "pre_battle"
    notes.append(f"演武场开战（不入地区）：怪物池口径＝{region}")

    granted = _grant_consumables(engine, sheet["consumables"])
    engine.state.attribute_points = int(sheet["attribute_points"])
    engine.state.energy = int(sheet["energy"])

    # 阵营自选：A 方卡是怪物阵营时，你操作的这只实体就按
    # 怪物逻辑运行——转换实体类型并补齐怪物出厂不变量（痛苦的偏爱、当前值给满），
    # 与 Entity.__post_init__ 的怪物分支同口径。
    if (sheet_faction(sheet) == "怪物"
            and engine.state.player.entity_type != "怪物"):
        player = engine.state.player
        player.entity_type = "怪物"
        if not any(r.name == MONSTER_MANA_RELIC for r in player.relics):
            player.relics.append(Relic(
                name=MONSTER_MANA_RELIC, effect=MONSTER_MANA_RELIC_EFFECT,
                tags=["怪物自带"]))
        if player.current_mana == 0 and player.mana_limit > 0:
            player.current_mana = player.mana_limit
        engine.combat.init_monster_attribute_points(player)
        notes.append(f"阵营：A方卡【{name}】是怪物阵营——轮回者侧由你操作的这只"
                     "单位按怪物逻辑运行（痛苦的偏爱、怪物道纹判定等同口径）")
    return granted


def _monster_entities(engine: GameEngine, names: list[str]) -> list[Any]:
    pool = {monster["name"]: monster for monster in engine._monster_pool_for_battle()}
    unknown = [name for name in names if name not in pool]
    if unknown:
        raise ValueError(f"当前地区没有这些怪物：{'、'.join(unknown)}")
    # 任务单一（2026-12-29）：演武场 B 方池怪与正式对局同一套生成入口
    # （面板按进地区快照点数公式，道纹/偏爱/遗物按点数抽取）。
    # 手填假人（_entity_from_sheet/_make_rival）不走这里，照旧手填。
    from engine.monster_points import snapshot_points
    from engine.monsters import generate_monster
    points = snapshot_points(engine._region_monster_snapshot())
    entities = []
    for name in names:
        monster = generate_monster(dict(pool[name]), points=points,
                                   region=engine.state.current_region or "",
                                   dice=engine.dice, roll_key=f"lab_monster:{name}")
        engine.combat.init_monster_attribute_points(monster)
        entities.append(monster)
    return entities


def _entity_from_sheet(engine: GameEngine, sheet: dict[str, Any],
                       *, name_taken: str = "") -> Any:
    """把一张角色卡造成参战实体，阵营按卡走（）。

    与轮回者侧共用同一套口径：血限与法限直接写上限，道纹/残韵/消耗品挂在该实体上。
    阵营＝怪物时，实体就是 ``entity_type="怪物"``——引擎的怪物分支（痛苦的偏爱、
    回始回满法力与异变、怪物道纹判定等）全部按实体类型自动生效；属性点按当前
    怪物池口径初始化，与地区怪物同规矩。遗物只挂在实体自己身上（启用槽位
    ``ceil(血限/30)``）；**敌方轮回者**的遗物要另外汇总进
    ``state.opponent_relics`` 通道才生效，由调用方（``duel``）统一收集。
    """
    from engine.models import RESONANCE_CORE_MAX_USES, Entity

    faction = sheet_faction(sheet)
    blood, mana = _sheet_limits(sheet)
    name = sheet["name"]
    if name_taken and name == name_taken:
        name = f"{name}·B"
    entity = Entity(
        name=name, entity_type=faction,
        blood_limit=blood, current_hp=blood,
        mana_limit=mana, current_mana=mana,
    )
    for daowen_name in sheet["daowen"]:
        engine._grant_named_daowen(entity, daowen_name)
    if sheet["relics"]:
        defs = dict(GameEngine.RELIC_DEFS)
        # 2026-12-10：启用槽上限已删除，默认启用。
        entity.relics.extend(
            Relic(name=relic_name, effect=defs.get(relic_name, ""), enabled=True)
            for relic_name in dict.fromkeys(sheet["relics"]))
    if faction == "怪物":
        # 怪物阵营逻辑：属性点与地区怪物同口径初始化（按进地区快照点数公式）。
        engine.combat.init_monster_attribute_points(entity)
    catalog = {item["name"]: item for item in _consumables()}
    for entry in sheet["consumables"]:
        spec = catalog[entry["name"]]
        entity.consumables.append(Consumable(
            name=entry["name"], effect=spec["effect"],
            current_uses=int(entry["uses"]), max_uses=int(entry["uses"])))
    if sheet["resonance"]:
        # 残韵核心开局即满耐久（3/3，引擎标准物件 RESONANCE_CORE_MAX_USES）；
        # 角色卡里的「残韵方向」只决定首次【使用残韵】的变化方向，不给额外耐久。
        entity.resonance_core = RESONANCE_CORE_MAX_USES
    return entity


def _make_rival(engine: GameEngine, sheet: dict[str, Any], other_name: str) -> Any:
    """把一张角色卡造成对手实体（通用构造 + 与主控卡重名时加后缀）。"""
    return _entity_from_sheet(engine, sheet, name_taken=other_name)


# ---------------------------------------------------------------- 开战


def _start_custom_battle(engine: GameEngine, entities: list[Any],
                         width: int, height: int) -> dict[str, Any]:
    """按指定对手开场：先建地图，再把对手摆到玩家身边并登记遭遇。"""
    if not entities:
        raise ValueError("没有对手，无法开战")
    engine.state.enemies = list(entities)

    initialized = engine.execute_action("world_initialize", {"width": width, "height": height})
    if not initialized.get("success"):
        raise ValueError(f"地图初始化失败：{initialized.get('error')}")

    world = WorldState.from_dict(engine.state.world_state)
    player = engine.state.player
    player_actor = world.actors.get(player.runtime_id)
    if player_actor is None:
        raise ValueError("玩家没有登记到地图上，无法开战")
    origin = player_actor.position
    for entity, cell in zip(engine.state.enemies,
                            _battle_slots(world, origin, len(engine.state.enemies))):
        actor = world.actors.get(entity.runtime_id)
        if actor is None:
            continue
        actor.x, actor.y = cell
        actor.mode = "manual"
        entity.world_x, entity.world_y = cell
    encounter = world.start_encounter(
        [player.runtime_id] + [entity.runtime_id for entity in engine.state.enemies],
        origin)
    engine.state.world_state = world.to_dict()

    started = engine.execute_action("battle_start", {
        "world_encounter_id": encounter.encounter_id,
        "relic_choices": {},
    })
    if not started.get("success"):
        raise ValueError(f"开战失败：{started.get('error')}")
    return {
        "mode": "指定对手",
        "encounter_id": encounter.encounter_id,
        "enemies": [entity.name for entity in engine.state.enemies],
    }


def _start_direct_battle(engine: GameEngine, entities: list[Any]) -> dict[str, Any]:
    """直接开战：不建地图、不登记遭遇，对手直接摆上擂台（杀戮尖塔式）。

    演武场是测试工具，走地图那套只是为了「像正式对局」；用户明确表示不需要
    地区当地图，所以这里只调 `battle_start`，战斗结算与正式对局完全一致。
    """
    if not entities:
        raise ValueError("没有对手，无法开战")
    engine.state.event_modifiers["lab_direct"] = True
    engine.state.enemies = list(entities)
    engine.state.energy = 0
    started = engine.execute_action("battle_start", {
        "relic_choices": {},
        "inject_enemies": list(entities),
    })
    if not started.get("success"):
        raise ValueError(f"开战失败：{started.get('error')}")
    return {
        "mode": "直接对战（无地图）",
        "encounter_id": "",
        "enemies": [entity.name for entity in engine.state.enemies],
    }


def _start_random_battle(engine: GameEngine) -> dict[str, Any]:
    """按地区随机：沿用引擎出怪配方，不需要地图。"""
    engine.state.energy = 0
    started = engine.execute_action("battle_start", {"relic_choices": {}})
    if not started.get("success"):
        raise ValueError(f"开战失败：{started.get('error')}")
    return {
        "mode": "按地区随机",
        "encounter_id": "",
        "enemies": [monster.name for monster in engine.state.enemies],
    }


def _resolve_side(side: Any, label: str) -> dict[str, Any]:
    """解析 A/B 方：``{id}`` 取存档卡，或直接内联一张卡。"""
    if not isinstance(side, dict):
        raise ValueError(f"{label}没有选择角色")
    inner = side.get("character") if isinstance(side.get("character"), dict) else side
    if side.get("id") and not any(key in inner for key in ("mode", "blood_points", "blood_limit")):
        record = roster.get_character(str(side["id"]))
        if record is None:
            raise ValueError(f"{label}的角色卡不存在（可能已被删除）")
        inner = record
    if not inner.get("name"):
        raise ValueError(f"{label}还没选角色")
    return normalize_sheet(inner)


def start(payload: dict[str, Any], *, on_engine: Callable[[GameEngine], None] | None = None) -> dict[str, Any]:
    """按一份配装开一局单人演武场，返回 ``{"engine": ..., "notes": [...]}``。

    抛 ``ValueError`` 表示是用户输入问题（界面直接显示）；其它异常按 500 处理。
    """
    sheet = normalize_sheet(payload)
    regions = _regions_by_name()
    region = str(payload.get("region") or "")
    if region not in regions:
        raise ValueError(f"地区必须从 {list(regions)} 中选择")

    engine = _new_engine(payload)
    if on_engine is not None:
        on_engine(engine)
    notes: list[str] = []
    granted = _apply_loadout(engine, sheet, region, notes)

    width = _as_int(payload.get("width", 9), "地图宽", 5, 41)
    height = _as_int(payload.get("height", width), "地图高", 5, 41)

    if payload.get("start_battle"):
        enemies = _as_name_list(payload.get("enemies"), "对手")
        if len(enemies) > MAX_ENEMIES:
            raise ValueError(f"指定对手最多 {MAX_ENEMIES} 只")
        battle = (_start_custom_battle(engine, _monster_entities(engine, enemies),
                                       width, height) if enemies
                  else _start_random_battle(engine))
        notes.append(f"{battle['mode']}：{'、'.join(battle['enemies']) or '（无）'}")

    player = engine.state.player
    notes.append(
        f"{player.name} · 血限{player.blood_limit} 法限{player.mana_limit} "
        f"· 道纹{len(player.dao_wen)} 种 · "
        f"遗物{len(engine.state.relics)} 件 · 消耗品{len(granted)} 件")
    return {"engine": engine, "notes": notes}


def duel(payload: dict[str, Any], *, on_engine: Callable[[GameEngine], None] | None = None) -> dict[str, Any]:
    """A 方 vs B 方：两边都填角色卡（B 方也可以填地区怪物）。"""
    regions = _regions_by_name()
    # 直接对战没有地图，地区只在「B 方用地区怪物」时决定怪物池；没传就给个默认，
    # 别为了开一场测试架还逼用户选地区。
    region = str(payload.get("region") or "")
    if not region:
        region = "罪孽都市" if "罪孽都市" in regions else next(iter(regions))
    if region not in regions:
        raise ValueError(f"怪物池必须从 {list(regions)} 中选择")

    direct = bool(payload.get("direct", True))
    a_sheet = _resolve_side(payload.get("a"), "A方")
    b_side = payload.get("b") if isinstance(payload.get("b"), dict) else {}
    b_is_monster = str(b_side.get("kind") or "") == "monster"
    b_is_seal = str(b_side.get("kind") or "") == "seal"
    b_names: list[str] = []
    b_sheet: dict[str, Any] | None = None
    b_archive_id = ""
    b_seal_snapshot: dict[str, Any] | None = None
    if b_is_monster:
        b_names = _as_name_list(b_side.get("monsters"), "B方怪物")
        if not b_names:
            raise ValueError("B方还没有选怪物")
        if len(b_names) > MAX_ENEMIES:
            raise ValueError(f"B方最多 {MAX_ENEMIES} 只怪物")
    elif b_is_seal:
        # 封存母板（E1）：按统一档案 id 指定任意一张；只读深拷贝，永不消耗母板。
        b_archive_id = str(b_side.get("archive_id") or b_side.get("id") or "")
        if not b_archive_id:
            raise ValueError("B方封存母板缺少 archive_id")
        b_seal_snapshot = _seal_snapshot_from_archive(b_archive_id)
        if b_seal_snapshot is None:
            raise ValueError(f"B方封存母板不存在：统一档案中没有 id={b_archive_id}")
    else:
        b_sheet = _resolve_side(b_side, "B方")

    # 阵营自选：侧位就是 A/B 槽位（A=你操作的轮回者侧，
    # B=对面侧），阵营只是**单位类型**，决定该单位按哪套规则逻辑运行——
    # 轮回者打轮回者、怪物打怪物、轮回者+怪物队友打轮回者，任何组合都照摆。
    # 引擎的两侧判定本来就是结构性的（on_player_side），与阵营无关，不做任何换位。
    a_raw = payload.get("a") if isinstance(payload.get("a"), dict) else {}
    a_teammates = _as_name_list(a_raw.get("teammates"), "A方怪物队友")
    # 队友不限于怪物：companions 是**角色卡**（id 或内联卡），同样进该侧
    #（A 侧 → friends，B 侧 → 额外对手）。这样「轮+轮队友 vs 怪」等任意组合都行。
    a_companions = [_resolve_side(entry, f"A方队友{index + 1}")
                    for index, entry in enumerate(a_raw.get("companions") or [])]
    b_teammates: list[str] = []
    b_companions = [_resolve_side(entry, f"B方队友{index + 1}")
                    for index, entry in enumerate(
                        (b_side if isinstance(b_side, dict) else {})
                        .get("companions") or [])]
    if b_sheet is not None:
        b_teammates = _as_name_list(
            (b_side if isinstance(b_side, dict) else {}).get("teammates"),
            "B方怪物队友")
    # 每侧「主控之外的单位」总数封顶（怪物队友＋卡队友合计）。
    if len(a_teammates) + len(a_companions) > MAX_ENEMIES:
        raise ValueError(f"A方队友单位合计最多 {MAX_ENEMIES} 名")
    if len(b_teammates) + len(b_companions) + (1 if b_sheet is not None else 0) > MAX_ENEMIES + 1:
        raise ValueError(f"B方单位合计最多 {MAX_ENEMIES + 1} 名")

    engine = _new_engine(payload)
    if on_engine is not None:
        on_engine(engine)
    notes: list[str] = []
    # 推演模式（）：演武场是给自己推演/测试用的，AI 自动打会
    # 干扰测试，所以允许「双方都手动」——出手权由引擎的单人排队决定，
    # 敌方回合由用户在下方面板里点选，服务端不再调用 AI 启发式。
    manual_both = bool(payload.get("manual_both"))
    engine.state.event_modifiers["lab_manual_both"] = manual_both
    # 先手已是引擎的通用规则（法限→血限→当前生命，见规则正文·战斗行动），
    # 演武场不再需要任何开关：A 方不会白拿先手，也不需要给 B 方开特权。
    if manual_both:
        notes.append("推演模式：双方都由你操作，B 方回合不使用 AI。")
    _apply_loadout(engine, a_sheet, region, notes)

    # A 方队友：怪物队友进 state.friends，与 [朋友] 同机制——可作为合法目标；
    # 卡队友同样造成实体进 friends。
    if a_teammates:
        engine.state.friends.extend(_monster_entities(engine, a_teammates))
        notes.append(f"A方怪物队友：{'、'.join(a_teammates)}")
    for index, companion in enumerate(a_companions):
        engine.state.friends.append(
            _entity_from_sheet(engine, companion, name_taken=a_sheet["name"]))
        notes.append(f"A方卡队友{index + 1}：{companion['name']}"
                     f"（{sheet_faction(companion)}）")

    entities: list[Any] = []
    enemy_raizhe_sheets: list[dict[str, Any]] = []
    seal_leader_name = ""
    if b_is_monster:
        entities = _monster_entities(engine, b_names)
    elif b_is_seal:
        assert b_seal_snapshot is not None
        entities = engine._restore_side_from_snapshot(copy.deepcopy(b_seal_snapshot))
        if len(entities) > MAX_ENEMIES + 1:
            raise ValueError(f"B方封存母板队伍共 {len(entities)} 名，超过演武场上限 {MAX_ENEMIES + 1} 名")
        seal_leader = next((x for x in entities if x.entity_type == "轮回者"), None)
        if seal_leader is not None:
            seal_leader_name = seal_leader.name
            sec_core = b_seal_snapshot.get("resonance_core")
            if sec_core is None:
                legacy_core = b_seal_snapshot.get("resonance") or {}
                try:
                    sec_core = sum(int(v) for v in dict(legacy_core).values())
                except (TypeError, ValueError):
                    sec_core = 0
            seal_leader.resonance_core = sec_core or 0
        engine.state.opponent_relics = [
            Relic(**r) for r in (b_seal_snapshot.get("relics") or [])
            if isinstance(r, dict) and r.get("name")
        ]
        engine.state.opponent_artifacts_owned = list(b_seal_snapshot.get("artifacts_owned") or [])
        notes.append(f"B方封存母板（{b_archive_id}）：深拷贝复制体 {len(entities)} 名参战，母板不变；"
                     "队伍/遗物/终音法器按快照还原生效。")
    else:
        assert b_sheet is not None
        entities.append(_make_rival(engine, b_sheet, a_sheet["name"]))
        if sheet_faction(b_sheet) == "轮回者":
            enemy_raizhe_sheets.append(b_sheet)
    for index, companion in enumerate(b_companions):
        entities.append(_entity_from_sheet(engine, companion,
                                           name_taken=a_sheet["name"]))
        notes.append(f"B方卡队友{index + 1}：{companion['name']}"
                     f"（{sheet_faction(companion)}）")
        if sheet_faction(companion) == "轮回者":
            enemy_raizhe_sheets.append(companion)
    if b_teammates:
        entities.extend(_monster_entities(engine, b_teammates))
        notes.append(f"B方怪物队友：{'、'.join(b_teammates)}")
    # 敌方轮回者的遗物走 opponent_relics 阵营通道（死斗同款）：多张卡就汇总，
    # 各自按 ceil(血限/30) 的启用槽位带 enabled 标记。
    if enemy_raizhe_sheets:
        squad: list[Relic] = []
        for card in enemy_raizhe_sheets:
            blood, _mana = _sheet_limits(card)
            limit = max(0, (blood + 29) // 30)
            defs = dict(GameEngine.RELIC_DEFS)
            squad.extend(
                Relic(name=relic_name, effect=defs.get(relic_name, ""),
                      enabled=index < limit)
                for index, relic_name in enumerate(dict.fromkeys(card["relics"])))
        engine.state.opponent_relics = squad

    if direct:
        # 不需要地区当地图，直接开打。
        battle = _start_direct_battle(engine, entities)
    else:
        width = _as_int(payload.get("width", 11), "地图宽", 5, 41)
        height = _as_int(payload.get("height", width), "地图高", 5, 41)
        battle = _start_custom_battle(engine, entities, width, height)

    notes.append("先手按通用规则判定（法限→血限→当前生命，大者先手）；"
                 "不分敌我单人排队，三项全同首回合随机、之后轮换。")
    a_blood, a_mana = _sheet_limits(a_sheet)
    notes.append(f"A方 {a_sheet['name']}（{sheet_faction(a_sheet)}）："
                 f"{a_blood}/{a_mana}（血限/法限）")
    if b_sheet is not None:
        b_blood, b_mana = _sheet_limits(b_sheet)
        notes.append(f"B方 {b_sheet['name']}（{sheet_faction(b_sheet)}）："
                     f"{b_blood}/{b_mana}（血限/法限）")
        if b_sheet["relics"] and sheet_faction(b_sheet) == "轮回者":
            enabled = min(len(b_sheet["relics"]), max(0, (b_blood + 29) // 30))
            notes.append(
                f"B方遗物按敌方轮回者通道（opponent_relics）生效："
                f"启用 {enabled}/{len(b_sheet['relics'])} 件；"
                "遗物按持有者阵营结算（回锋刀[回始]、减速、忘忧香、同魂笔已与 A 方对称）；"
                "仅「无所求」事件选项依赖玩家交互，B 方无对应动作。")
    elif b_is_seal:
        notes.append(f"B方封存母板（{b_archive_id}）：{seal_leader_name} 率队 {len(entities)} 名，"
                     "遗物与终音法器已写入对手通道（opponent_relics / opponent_artifacts_owned）。")
    else:
        notes.append(f"B方怪物：{'、'.join(b_names)}")
    notes.append(f"开战：{'、'.join(battle['enemies'])}")
    return {"engine": engine, "notes": notes}
