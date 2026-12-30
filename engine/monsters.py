"""
怪物池解析与出怪(战始抽怪)系统
从全副本索引指向的独立副本文档中解析每副本12只怪物的固定面板，供[战始]随机抽取。
"""
from __future__ import annotations
import re
from pathlib import Path
from typing import Optional

from .dungeons import load_dungeon_documents
# 每只怪物出厂自带的遗物【痛苦的偏爱】——常量与授予都在 engine/models.py
# （授予点在 Entity.__post_init__，覆盖所有构造路径），此处仅再导出便于就近引用。
from .models import MONSTER_MANA_RELIC


# 单个道纹词条：名字 2~4 个汉字 + **可选**的数字 X。
# 「再生4」→ 固定 X=4；「再生」→ X 待发动时自选（x=None）。
_DAOWEN_TOKEN = re.compile(r'^([一-鿿]{2,4})(\d+)?$')


def _parse_daowen_field(dw_str: str) -> dict[str, int | None]:
    """解析面板的道纹段，**同时兼容带 X 与不带 X 两种写法**。

    道纹 X 不再写死在面板上，改由怪物 AI 在发动时自选，
    上限只受[法限]或代价限制。

    返回值 None 表示该道纹面板没写 X、需由发动方自选；整数表示面板写死的固定 X。
    保留固定 X 分支是为了让面板迁移可以**逐本进行**——改到一半时新旧写法混用
    也不会读不出道纹（旧写法直接解析成空字典会让怪物变白板，属于改坏）。
    """
    out: dict[str, int | None] = {}
    for token in re.split(r'[，,、]', dw_str or ""):
        token = token.strip()
        if not token:
            continue
        mt = _DAOWEN_TOKEN.match(token)
        if not mt:
            continue
        name, digits = mt.group(1), mt.group(2)
        out[name] = int(digits) if digits else None
    return out


def parse_monster_pool(index_path: str | Path) -> dict:
    """从索引登记的副本文档解析怪物池。
    返回 {region: [{"name","blood_limit","mana_limit","dao_wen","region","relics"}, ...]}"""
    documents = load_dungeon_documents(index_path)
    # 当前怪物池面板写作「名字（[血限]/[法限]，道纹…）」；旧副本草案可能带第三个速限值。
    # 解析时只兼容语法并丢弃该值，不会把它映射到怪物定义字段；Issue #150 P3 已删除
    # 速度/速限与攻击字段（读档边界丢弃，无字段迁移）。
    pat = re.compile(
        r'^([\u4e00-\u9fff\w·]+)[（(](\d+)/(\d+)(?:/\d+)?'
        r'(?:[，,]([^)）\n]*))?[）)]')
    pools: dict[str, list[dict]] = {}
    for region, document in documents.items():
        lines = document.split("\n")
        header = region + "怪物池"
        hidx = next((i for i, l in enumerate(lines) if l.startswith(header)), None)
        if hidx is None:
            pools[region] = []
            continue
        monsters = []
        for j in range(hidx + 1, len(lines)):
            m = pat.match(lines[j].strip())
            if m and len(monsters) < 12:
                name = m.group(1).strip()
                blood_limit, mana_limit = int(m.group(2)), int(m.group(3))
                dw_str = m.group(4) or ""
                dao_wen = _parse_daowen_field(dw_str)
                monsters.append({
                    "name": name, "blood_limit": blood_limit,
                    "mana_limit": mana_limit,
                    "dao_wen": dao_wen, "region": region,
                    "relics": re.findall(r"遗物【([^】]+)】", dw_str),
                })
                if len(monsters) >= 12:
                    break
            elif monsters and not m:
                break
        pools[region] = monsters
    return pools


def merge_monster_pools(monster_pools: dict) -> list[dict]:
    """无尽模式怪物池（怪物池包含所有副本）。

    按 `副本索引.md` 登记的已实现副本顺序合并全部怪物池；同名怪物只保留先出现的一只，
    避免"同一种怪在合并池里被抽到的概率翻倍"。草案副本不进入运行时，因此不参与合并。
    """
    merged: list[dict] = []
    seen: set[str] = set()
    for pool in (monster_pools or {}).values():
        for monster_def in pool:
            name = monster_def.get("name", "")
            if name in seen:
                continue
            seen.add(name)
            merged.append(monster_def)
    return merged


# 当前偏爱池。每只怪物按点数 P 从池中无放回随机抽取 `⌈P÷50⌉` 种，
# 使用引擎骰子记录每一次选择。
MONSTER_PREFERENCE_POOL = (
    "痛苦的偏爱", "贪婪的偏爱", "永恒的偏爱", "饥荒的偏爱", "时间的偏爱",
)


# 怪物随机遗物池（数量＝`⌈P÷50⌉`，与偏爱各自独立抽取）。
# 只收「效果由逐实体判定结算」的遗物：这些判定读持有者自身的 relics，
# 换到怪物身上照样成立。依赖局外／事件／玩家专属入口的遗物（同魂笔、
# 无所求、忘忧香、灾厄轮盘、蚀命刻尺、衰变沙漏、蚀界残钟）
# 不在池内——怪物抽到也不会结算，等于空遗物。
# 【共生血囊】入池：它的判定锚在「创建者持有该遗物」，
# 怪物成为造物创建者时同样成立。
MONSTER_RELIC_POOL = (
    "狂热", "癫狂之脑", "千荆甲", "活血衣", "增生药剂", "承露盏",  # 第2批Q20：旧名【疯狂】改名【狂热】
    "守夜灯", "避风铃", "回锋刀", "窥隙法匣", "逆血龙鳞",
    "噬伤血囊", "倍速齿轮", "寂灭面具", "沉重枷锁", "共生血囊",
)


def _roll_key(prefix: str, roll_key: str, tag: str) -> str:
    """统一骰池名：优先用调用方给定的稳定 key，避免 uuid 破坏可复现。"""
    return f"{roll_key}:{tag}" if roll_key else f"{prefix}{tag}"


def assign_monster_relics(entity, points: int, dice, roll_key: str = "") -> list[str]:
    """怪物随机获得 `⌈P÷50⌉` 种不重复随机遗物（与偏爱各自独立抽取）。"""
    from .api import GameEngine
    from .models import Relic
    from .monster_points import relic_count
    effects = dict(GameEngine.RELIC_DEFS)
    count = min(len(MONSTER_RELIC_POOL), max(0, relic_count(points)))
    remaining = [name for name in MONSTER_RELIC_POOL
                 if not any(relic.name == name for relic in entity.relics)]
    selected: list[str] = []
    for index in range(count):
        if not remaining:
            break
        roll = dice.auto_roll(
            _roll_key(f"monster_relic_{entity.name}_", roll_key,
                      f"monster_relic_{index + 1}"),
            remaining,
            context=f"{entity.name}·第{index + 1}件怪物随机遗物",
        )
        choice = str(roll["selected"])
        remaining.remove(choice)
        selected.append(choice)
        entity.relics.append(Relic(name=choice, effect=effects.get(choice, ""),
                                   tags=["怪物随机遗物"]))
    return selected


def assign_monster_preferences(entity, points: int, dice, roll_key: str = "") -> list[str]:
    """为怪物配置 `⌈P÷50⌉` 种不同偏爱，并抽取随机遗物。"""
    from .monster_points import preference_count
    count = min(len(MONSTER_PREFERENCE_POOL), max(0, preference_count(points)))
    remaining = list(MONSTER_PREFERENCE_POOL)
    selected: list[str] = []
    for index in range(count):
        roll = dice.auto_roll(
            _roll_key(f"monster_preference_{entity.name}_", roll_key,
                      f"monster_preference_{index + 1}"),
            remaining,
            context=f"{entity.name}·第{index + 1}种固有偏爱",
        )
        choice = str(roll["selected"])
        selected.append(choice)
        remaining.remove(choice)
    entity.preferences = selected
    # 持有何种先天遗物＝何种族：怪物的先天件就是它抽到的那些偏爱。
    from .models import sync_preference_relics
    sync_preference_relics(entity, selected)
    # 「痛苦的偏爱」沿用原有[回始]效果，但只在该偏爱被抽中时授予；
    # 不能再让一阶怪物固定拥有它、同时又额外抽取一项偏爱。
    from .models import MONSTER_MANA_RELIC, MONSTER_MANA_RELIC_EFFECT, Relic
    if "痛苦的偏爱" in selected:
        if not any(relic.name == MONSTER_MANA_RELIC for relic in entity.relics):
            entity.relics.append(Relic(
                name=MONSTER_MANA_RELIC, effect=MONSTER_MANA_RELIC_EFFECT,
                tags=["怪物偏爱"]))
    else:
        entity.relics = [relic for relic in entity.relics
                         if relic.name != MONSTER_MANA_RELIC]
    assign_monster_relics(entity, points, dice, roll_key)
    return selected


# 各地区文档的「本地区怪物道纹：」行——怪物补充道纹的唯一事实源（返工单 #181-5：
# 代码不写死池子）。行内顿号/逗号分隔，条目可带数字 X（写死 X 原样保留）。
_MONSTER_DAOWEN_LINE = re.compile(r"^本地区怪物道纹[:：](.+)$", re.MULTILINE)


def _extract_monster_daowen_line(document: str) -> tuple[str, ...]:
    """从地区文档正文提取「本地区怪物道纹：」一行的条目（保持文档顺序）。"""
    match = _MONSTER_DAOWEN_LINE.search(document)
    if not match:
        return ()
    out: list[str] = []
    for token in re.split(r"[，,、]", match.group(1)):
        token = token.strip()
        if token:
            out.append(token)
    return tuple(out)


def region_monster_daowen_pools(index_path: str | Path | None = None):
    """解析全部实装地区文档的怪物道纹池：``{地区名: (道纹名, …)}``。

    事实源＝各地区文档的「本地区怪物道纹：」行；文档没写该行的地区没有
    补充池（怪物只保留面板既有道纹）。结果按索引路径缓存——文档在进程内
    静态，测试用临时索引传不同路径即可绕开缓存。
    """
    from functools import lru_cache
    from .dungeons import DEFAULT_INDEX
    cache = _pools_cache()
    path_key = str(index_path or DEFAULT_INDEX)
    if path_key not in cache:
        cache[path_key] = {
            region: _extract_monster_daowen_line(document)
            for region, document in load_dungeon_documents(path_key).items()
        }
    return cache[path_key]


def _pools_cache() -> dict:
    global _REGION_DAOWEN_POOLS_CACHE
    try:
        return _REGION_DAOWEN_POOLS_CACHE
    except NameError:
        _REGION_DAOWEN_POOLS_CACHE = {}
        return _REGION_DAOWEN_POOLS_CACHE


def apply_monster_daowen(entity, points: int, region: str, dice,
                         roll_key: str = "") -> list[str]:
    """道纹数量 `⌈P÷20⌉`（出生自带【阴阳】不计）。

    先用怪物面板写的道纹；不足的从**地区文档「本地区怪物道纹：」行**里
    随机补，不重复；补到池子空了为止。面板已超出的不删。
    """
    from .daowen import normalize_daowen_name
    from .gamedata import BIRTH_DAOWEN
    from .models import DaoWen, DaoWenInstance
    from .monster_points import daowen_count
    needed = daowen_count(points)
    existing = [name for name in entity.dao_wen if name not in BIRTH_DAOWEN]
    raw_pool = region_monster_daowen_pools().get(region, ())
    names = []
    x_by_name: dict[str, int | None] = {}
    for token in raw_pool:
        match = _DAOWEN_TOKEN.match(token)
        if not match:
            continue
        name, digits = match.group(1), match.group(2)
        if name not in x_by_name:
            names.append(name)
        x_by_name[name] = int(digits) if digits else None
    pool = sorted(names)
    remaining = [name for name in pool if name not in entity.dao_wen]
    remaining = [name for name in pool if name not in entity.dao_wen]
    added: list[str] = []
    for index in range(max(0, needed - len(existing))):
        if not remaining:
            break
        roll = dice.auto_roll(
            _roll_key(f"monster_daowen_{entity.name}_", roll_key,
                      f"monster_daowen_{index + 1}"),
            remaining,
            context=f"{entity.name}·补充本地区专属道纹第{index + 1}条",
        )
        choice = normalize_daowen_name(str(roll["selected"]))
        remaining = [name for name in remaining if name != choice]
        if choice in entity.dao_wen:
            continue
        x = x_by_name.get(choice)
        entity.dao_wen[choice] = DaoWenInstance(
            dao_wen=DaoWen(name=choice, formula="", cost_type="", cost_formula="",
                           effect_formula=""),
            x_value=(x or 0), x_free=(x is None))
        added.append(choice)
    return added


def generate_monster(monster_def: dict, *, points: int, region: str, dice,
                     roll_key: str = "", apply_panel: bool = True):
    """统一怪物生成入口（任务单一 3.6）。

    * `apply_panel=True`（开放地图生成、悬赏额外怪、非地图开战）：
      面板按点数公式分配，道纹/偏爱/随机遗物按点数抽取；正血限和正法限共至少 3 点。
    * `apply_panel=False`（事件登记的强制出场怪，如"追求者"）：
      面板以事件给定的血限/法限为准，只按同一公式补道纹/偏爱/遗物
      （数量按该面板自己的点数成本 ⌈血限÷6⌉＋法限×2 推导）。

    已生成并存进地图/存档的怪读回时不重掷。
    """
    from .monster_points import allocate_panel, panel_cost, scale_panel_points
    from .models import grant_mutation_immunities
    from .rules_source import lethal_events
    definition = dict(monster_def)
    if apply_panel:
        if points < 3:
            raise ValueError("公式生成要求至少3点，才能同时分配正血限和正法限")
        # 面板先掷后建：血限/法限作为构造入参传入，[战始]血限快照
        # （Entity.__post_init__ 的 battle_start_blood_limit）随之同口径。
        blood, mana = allocate_panel(
            points, dice,
            _roll_key(f"monster_panel_{monster_def.get('name', '')}_", roll_key, "panel"))
        definition["blood_limit"] = blood
        definition["mana_limit"] = mana
    # 出生异变取生成面板，不追溯任何遗物调整，也不会在回场/读档/变形时重算。
    birth_points = points if apply_panel else panel_cost(
        int(definition.get("blood_limit", 0)), int(definition.get("mana_limit", 0)))
    entity = make_monster_entity(definition)
    entity.add_mutation(scale_panel_points(birth_points, lethal_events.by_id("mishi")["monster_birth_ratio"]))
    grant_mutation_immunities(entity, dice.world_roll, roll_key=roll_key)
    apply_monster_daowen(entity, points, region, dice, roll_key)
    assign_monster_preferences(entity, points, dice, roll_key)
    return entity


def make_monster_entity(monster_def: dict):
    """按怪物定义构造Entity（延迟导入避免循环依赖）"""
    from .models import Entity, DaoWen, DaoWenInstance, Relic
    # 怪物与其他角色共用血限/法限面板；独立速限、攻击次数和攻击力不再从旧定义迁入。
    # 面板键缺省容错：事件登记只给名字的怪（如"追求者"，返工单 #181-6）
    # 由 generate_monster(apply_panel=True) 先算好面板再进来。
    mana_limit = int(monster_def.get("mana_limit", 0))
    blood_limit = int(monster_def.get("blood_limit", 0))
    m = Entity(name=monster_def["name"], entity_type="怪物",
               blood_limit=blood_limit, current_hp=blood_limit,
               mana_limit=mana_limit, current_mana=mana_limit)
    # 遗物【痛苦的偏爱】由 Entity.__post_init__ 统一授予，此处不再重复挂载。
    from .api import GameEngine
    relic_defs = dict(GameEngine.RELIC_DEFS)
    panel_relics = list(monster_def.get("relics", []))
    # Compatibility for old saved panels: retype, do not silently drop abilities.
    panel_relics += [n for n in (monster_def.get("dao_wen") or {})
                     if n in {"疯狂", "狂热", "龙鳞", "裂变"}]
    for relic_name in dict.fromkeys(panel_relics):
        # 旧档面板里的【疯狂】遗物已改名【狂热】（Q20），读入即映射。
        relic_name = {"疯狂": "狂热", "龙鳞": "叠鳞甲", "裂变": "缓厄沙漏"}.get(relic_name, relic_name)
        if not any(r.name == relic_name for r in m.relics):
            m.relics.append(Relic(relic_name, relic_defs.get(relic_name, "")))
    from .daowen import normalize_daowen_name
    for dw_name, x in (monster_def.get("dao_wen") or {}).items():
        if dw_name in {"疯狂", "狂热", "减速", "龙鳞", "固执", "贯穿", "裂变", "背负", "蒙蔽", "清算", "瓦解",
                       "抢劫", "勒索"}:
            continue
        dw_name = normalize_daowen_name(dw_name)  # 旧面板【血债】读入即映射【连击】
        # x 为 None → 面板未写死 X，标记 x_free 由发动方自选；
        # x 为整数 → 旧面板的固定 X，原样保留。
        m.dao_wen[dw_name] = DaoWenInstance(
            dao_wen=DaoWen(name=dw_name, formula="", cost_type="", cost_formula="", effect_formula=""),
            x_value=(x if x is not None else 0), x_free=(x is None))
    # 注意：不在此设 is_flying。飞行是状态，由消耗品（血翼／烬翼）的飞行选项结算。
    # （已删除"登场回合不出道纹"的白板限制）。
    return m
