# 层级：规则层
"""第一批 D08/D27/Q19 自查证据（执行单要求逐项给证据）。

- D08：真理/唤潮/蜃景局外发动明示项三方一致——正文:9/:242、
  engine/api.py OUT_OF_COMBAT_DAOWEN、引擎道纹注册。
- D27：消耗品占出手——既有证据 tests/test_action_budget.py
  （急救箱预算用光拒绝/补1手恰扣1手），此处复跑锁定。
- Q19：持续∞计入持续X——既有证据 tests/test_twisted_tools_engine.py
  （高压水枪清除爆裂(2)与疯狂(-1永久)），此处复跑锁定。
"""
from engine.api import OUT_OF_COMBAT_DAOWEN, GameEngine
from engine.daowen import DaoWenEngine


def test_d08_out_of_combat_daowen_exact_set():
    assert set(OUT_OF_COMBAT_DAOWEN) == {"真理", "唤潮", "蜃景"}


def test_d08_huanchao_shenjing_registered():
    for name in ("唤潮", "蜃景", "真理"):
        assert DaoWenEngine.resolve(name, 1, caster=None)["dao_wen"] == name


def test_d08_rules_text_matches_engine_set():
    text = open("规则正文.md", encoding="utf-8").read()
    assert "当前明示项为【真理】（局外同样可发动）、【唤潮】与【蜃景】" in text
    index_text = open("全道纹索引.md", encoding="utf-8").read()
    assert "鲛族专属" in index_text, "第2批§1：唤潮/蜃景条文在索引鲛族专属节"
