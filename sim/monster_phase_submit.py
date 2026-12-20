"""兼容薄壳：怪物道纹提交助手已移到 `engine/monster_phase_submit.py`。

新代码请直接从 `engine.monster_phase_submit` 导入；此处仅转出仍属现行契约的
道纹提交工具，不再导出独立普攻或逐击响应参数助手。
"""
from __future__ import annotations

from engine.monster_phase_submit import (  # noqa: F401
    choose_daowen_extras,
    daowen_choice_from,
    daowen_submission,
    monster_phase_choices,
    single_actor_choices,
)

__all__ = [
    "choose_daowen_extras",
    "daowen_choice_from",
    "daowen_submission",
    "monster_phase_choices",
    "single_actor_choices",
]
