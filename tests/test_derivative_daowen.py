# 层级：规则层
"""【衍生】是局内 0 出手行动；【脆弱】为一次性次数型失血重复。

本文件锁四件此前只有临时脚本验过的事：

1. 三个衍生 action 的阶段声明、局外拒绝、战斗内可用，且**不消耗主动出手**；
2. 代价不变（【转换】×1＋血限2＋属性点3；刷新只付血限2）；
3. 发现 pending 的门禁：领取／刷新／放弃都是 0 出手，战斗流程动作不被阻塞；
4. 【脆弱】X 的结算口径与「次数型、不按回合递减」。
"""
from __future__ import annotations

import pytest

from engine import derivatives as derivative_rules
from engine.action_registry import ACTION_REGISTRY
from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.gamedata import learnability_error
from engine.models import StatusEffect

from tests.setup_support import (begin_battle, begin_round, finish_initial_daowen,
                                hand_priority_to_player)


DERIVATIVE_ACTIONS = ("derive_daowen", "refresh_derivative_choices",
                      "choose_derivative_daowen")


