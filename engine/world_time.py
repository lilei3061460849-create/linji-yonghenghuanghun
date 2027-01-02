"""世界时间常量：唯一事实源 data/rules/world_time.toml。"""
from pathlib import Path
import tomllib

_DATA = tomllib.loads((Path(__file__).resolve().parents[1] / "data" / "rules" / "world_time.toml")
                      .read_text(encoding="utf-8"))

MAP_STEP_UNITS: int = _DATA["map_step_units"]
COMBAT_ROUND_UNITS: int = _DATA["combat_round_units"]
UNITS_PER_DAY: int = _DATA["units_per_day"]
DAILY_BLOOD_LIMIT_COST: int = _DATA["daily_blood_limit_cost"]
CROWN_SPAWN_WORLD_TURNS: int = _DATA["crown_spawn_units"]
CROWN_HOLD_WORLD_TURNS: int = _DATA["crown_hold_units"]


def rule_paragraphs() -> str:
    """写进《规则正文》的段落（带数值）。"""
    return (
        f"**世界时间**：地图走一步计 {MAP_STEP_UNITS} 个时间单位，一个战斗回合计 "
        f"{COMBAT_ROUND_UNITS} 个时间单位（战斗中时间照常流动）。【最终的冠冕】排期后 "
        f"{CROWN_SPAWN_WORLD_TURNS} 个时间单位刷新，持有者存活 {CROWN_HOLD_WORLD_TURNS} 个时间单位后带出地区。\n\n"
        f"**每日消耗**：1天等于{UNITS_PER_DAY}个时间单位，天数记在角色身上、跨副本累计。无书微光者"
        f"（含[朋友]、[员工]身份）每天失去{DAILY_BLOOD_LIMIT_COST}[血限]；持书者免疫；怪物、异族、造物不付。"
        "跨天当场扣除，[血限]降低按总则等额降低当前生命并立即结算。与状态【饥饿】无关。"
    )
