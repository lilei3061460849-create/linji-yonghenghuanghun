# 层级：实现层
"""§七 E-03：每个测试文件头部声明自己守的是哪一层。

规则层＝断言规则文档写明的游戏行为（改它要有规则依据）；
实现层＝引擎内部结构、迁移护栏、工具链、模拟器、网页与 AI（可随实现调整）。
"""
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ALLOWED = {"# 层级：规则层", "# 层级：实现层"}


def test_every_test_file_declares_its_layer():
    missing = [p.name for p in sorted(TESTS.rglob("test_*.py"))
               if not ALLOWED & set(p.read_text(encoding="utf-8-sig").splitlines()[:3])]
    assert missing == []
