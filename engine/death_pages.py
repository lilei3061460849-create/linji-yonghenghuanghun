"""死者之页的统一承载：承载＝【死者之页】当前耐久（开局3，合订为书后至多10）。

先天道纹不占页；一种后天道纹或一件遗物占 1 页；未收入【煌妖幡】的妖怪每只五页。
页数源于灵魂完整性：怪物灵魂已扭曲，
不受页数约束（随机遗物不计页保留）。

命零属性点公式：败者 20% 属性点（面板折算，向上取整），与道纹占页数无关。
"""
from .gamedata import non_page_daowen
from .yaoguai import UNHOUSED_PAGE_COST, unhoused_yaoguai


def _page_exempt_relic(name: str) -> bool:
    """先天偏好件（怪物先天件）由怪物侧承载，不占任何人的死者之页。"""
    from .models import PREFERENCE_RELICS
    return name in PREFERENCE_RELICS


def resource_keys(entity, *, relics=None):
    # 怪物灵魂已扭曲，不受页数约束（同一规则不同灵魂状态的结果）。
    # 按**种族**判；妖怪是怪物亚种，但它的页数规则只长在妖怪自己身上
    # （签名称号记在妖怪自身页上），所以妖怪不跟着享受怪物的免页。
    if getattr(entity, "race", "") == "怪物" and not getattr(entity, "is_yaoguai", False):
        return set()
    resources = getattr(entity, "_page_resources", {})
    # 先天道纹不占页（non_page_daowen＝全部先天，2026-12-24 最终版规格）。
    skip = non_page_daowen()
    keys = {("道纹", name) for name in entity.dao_wen if name not in skip}
    # 一件遗物占 1 页（遗物含原法器/消耗品，统一按遗物计，逐件编号）。
    index = 0
    for field in ("relics", "consumables", "artifacts"):
        # 对垒轮回者的实际持有栏在 state；发现时传入它，不误算成实体上的空列表。
        entries = relics if field == "relics" and relics is not None else resources.get(field, getattr(entity, field, []))
        for item in entries or []:
            name = item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else item.name
            if name and not _page_exempt_relic(name):
                keys.add(("遗物", f"{name}#{index}"))
                index += 1
    for being in resources.get("unhoused_yaoguai", []) or []:
        for page_index in range(UNHOUSED_PAGE_COST):
            keys.add(("妖怪", f"{being.runtime_id}:{page_index + 1}"))
    return keys


def entities(state):
    result = [state.player] if state.player else []
    for field in ("friends", "employees", "temp_friends", "enemies"):
        result.extend(getattr(state, field, []) or [])
    merchant = getattr(state, "merchant", None)
    if merchant is not None:
        result.append(merchant)
    return {entity.runtime_id: entity for entity in result}.values()


def bind_resources(state):
    """兼容玩家资源存于GameState的既有布局，不建立第二份物品或背包。"""
    if state.player:
        state.player._page_resources = {
            "relics": state.relics, "consumables": state.consumables,
            "artifacts": list(state.artifacts_owned) + list(state.artifacts),
            "unhoused_yaoguai": unhoused_yaoguai(state)}



def can_accept(entity, kind, name):
    keys = resource_keys(entity)
    return (kind, name) in keys or len(keys) < entity.load_capacity


def usage(state):
    bind_resources(state)
    return {entity.runtime_id: (entity, resource_keys(entity)) for entity in entities(state)}


def growth_error(state, before):
    for actor_id, (entity, keys) in usage(state).items():
        old_keys = before.get(actor_id, (None, set()))[1]
        if len(keys) > entity.load_capacity and len(keys) > len(old_keys):
            return (f"【{entity.name}】死者之页承载不足：共{entity.load_capacity}张，"
                    f"本次将占用{len(keys)}页（后天道纹每种1页、遗物每件1页，未入幡妖怪每只5页）；"
                    "未获得，原行动已回滚")
    return None


# 新建妖怪的死者之页默认值（与 `Entity.death_page_count` 的默认值同源）。
DEFAULT_PAGE_COUNT = 3


def yaoguai_creation_error(state, signature_daowen_name: str = "") -> str | None:
    """【造生】付费前的页数预检，口径与事务层 `growth_error` **完全一致**。

    做法是直接模拟"造生完成后"的键集合，而不是另写一份近似算式：

    - 主人：现有键 + `UNHOUSED_PAGE_COST` 个妖怪页（妖怪本体）；
    - 新妖怪自身：签名道纹若为后天道纹记在妖怪自己的页上（先天不占页）；
      偏爱遗物属怪物侧承载，怪物不受页数约束，故不计入主人页数。

    任一方的键数超过其自身 `load_capacity` 才报错，所以本函数放行的结果
    与 `growth_error` 放行的结果一致（不存在"预检过、事务层再拦"的错位）。
    """
    bind_resources(state)
    player = getattr(state, "player", None)
    if player is None:
        return None
    keys = set(resource_keys(player))
    for page_index in range(UNHOUSED_PAGE_COST):
        keys.add(("妖怪", f"new-being:{page_index + 1}"))
    if len(keys) > player.load_capacity:
        return (f"未入幡妖怪每只占{UNHOUSED_PAGE_COST}张死者之页；"
                f"当前已用{len(resource_keys(player))}/{player.load_capacity}页，"
                f"无法创造新妖怪")
    # 新妖怪自带签名道纹：记在它自己的页上（新实体默认 3 页，仅1页占用）。
    if signature_daowen_name and 1 > DEFAULT_PAGE_COUNT:
        return "新妖怪的签名道纹占页超过其自身死者之页上限"
    return None
