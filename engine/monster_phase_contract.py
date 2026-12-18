"""怪物阶段 prepare/resolve 的共享接口文案。"""

MONSTER_PHASE_SUBMISSION_INSTRUCTION = (
    "请提交一个actor的单一行动；若批量提交，choices须与prepare返回的actors一一对应、"
    "每个actor恰好一项（不得遗漏、重复或增加），再调用resolve_monster_phase。"
)
