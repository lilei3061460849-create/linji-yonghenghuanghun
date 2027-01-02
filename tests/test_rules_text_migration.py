# 层级：实现层
"""README 精确中文规则迁移：入口层 ↔ 规则正文 ↔ 推演规范 ↔ 运行时解析器。

2026-10-09 用户授权：README 不再堆放会变动的中文规则；精确规则迁入 `规则正文.md`，
开局/战斗/死斗/战报流程迁入 `推演规范.md`。本文件守住迁移不可回退的边界：

    README.md          入口、AI/维护速览、导航（非规范）
    规则正文.md         《通用规则》：通用公理/机制与通用事件的唯一精确 Markdown 事实源
                       （第2批§1 搬迁后单道纹条文以全道纹索引为准）
    推演规范.md         操作与记录规范
    engine/events.py   从规则正文解析通用事件
    engine/rule_sync.py 从全道纹索引提取道纹条文

若将条文偷偷抄回 README，会重新制造双事实源；若解析器仍读 README，则 README 瘦身后
通用事件或道纹同步会静默失效。两种退化均必须在这里直接失败。
"""
from pathlib import Path

from engine.document_sources import COMMON_RULES_FILE, DAOWEN_INDEX_FILE, PLAYBOOK_FILE, README_FILE
from engine.events import RULES_TEXT_FILE, parse_events
from engine.rule_sync import RuleSync

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / README_FILE
RULES_TEXT = ROOT / COMMON_RULES_FILE
PLAYBOOK = ROOT / PLAYBOOK_FILE


def test_document_source_constants_and_runtime_readers_use_the_migrated_source():
    """运行时事件解析与规则同步必须指向规则正文，README 不得再充当规则输入。"""
    assert COMMON_RULES_FILE == "规则正文.md"
    assert PLAYBOOK_FILE == "推演规范.md"
    assert README_FILE == "README.md"
    assert RULES_TEXT_FILE == COMMON_RULES_FILE
    assert RuleSync.DEFAULT_RULE_FILES[0] == COMMON_RULES_FILE
    assert README_FILE not in RuleSync.DEFAULT_RULE_FILES

    events = parse_events(ROOT / "副本索引.md")
    assert set(("无名冢", "遗忘书屋", "祭坛", "无魂泥潭")) <= set(events)


def test_exact_rule_and_playbook_sections_moved_without_loss():
    """迁出的三段关键正文/流程仍在新文件，不是删规则。"""
    rules = RULES_TEXT.read_text(encoding="utf-8")
    playbook = PLAYBOOK.read_text(encoding="utf-8")

    assert rules.startswith("# 通用规则"), "规则正文标题应为《通用规则》（第2批§1）"
    for heading in ("## 总则", "## 属性", "## 发动", "## 回合", "### 道纹体系",
                    "### 特殊事件", "### 通用事件池"):
        assert heading in rules, f"规则正文缺少章节：{heading}"
    # 第2批§1：单道纹条文已搬迁，通用规则正文不得再回长逐条条文行。
    assert "杀伐X（起点）" not in rules and "层数类清单" not in rules
    for heading in ("## 五分钟上手", "## 游戏流程", "### 战斗整体结构", "### 报告书写口径"):
        assert heading in playbook, f"推演规范缺少迁出的章节：{heading}"


def test_readme_is_only_entry_not_a_second_chinese_rule_source():
    """README 只留导航/速览，不能回长出精确正文的章节或通用事件原文。"""
    readme = README.read_text(encoding="utf-8")
    assert "入口与速览，不是规则正本" in readme
    assert "[规则正文](规则正文.md)" in readme
    assert "[推演规范](推演规范.md)" in readme
    for forbidden in ("## 第四宇宙规则正文", "### 基础定义", "### 道纹体系",
                      "### 特殊事件", "### 通用事件池", "## 游戏流程", "六、战斗推演格式"):
        assert forbidden not in readme, f"README 重新承载精确规则：{forbidden}"
    # 典型通用事件原文只应留在规则正文，不能重造第二份。
    assert "无名冢：一片插满残破兵器的荒地" not in readme


def test_rule_sync_extracts_same_common_daowen_after_migration():
    """瘦身 README 后通用道纹同步仍完整，避免错误迁移成 0 条的静默退化。"""
    sync = RuleSync(db_path="data/test_rule_sources.db")
    names = {item["name"] for item in sync.extract_daowen_from_file(DAOWEN_INDEX_FILE)}
    # 第2批§1：道纹条文事实源改《全道纹索引》（引擎生成 86 条全量：先天/通用/普通后天/副本专属）；
    # 旧口径「规则正文通用区去重计数 33」废止。普通后天 9 牌 is_derivative 为 False，照常计入。
    assert len(names) == 92  # 2026-12-27 新增【慈悲】
    assert {"明灭", "化力", "铸盾", "看破"} <= names
    assert {"连击", "断脉", "买命", "冲击", "呼唤", "燃命", "折年", "疯长", "自愈"} <= names
    assert "阴阳" in names
    assert not ({"日灼", "月蚀"} & names)
    assert not ({"太极", "招架"} & names), "已删除旧道纹不得回流"
    # §1 后索引全量抽取：共罪（永夜庭节）也在抽取集内。
    assert {"杀伐", "穿梭", "飞行", "压迫", "全力", "必中", "破碎", "强化", "弱化",
            "庇护", "传送"} <= names
    assert "封印" not in names and "逃离" not in names
    assert "全速" not in names, "【全速】已改名【破碎】并迁入一组"
    assert "共罪" in names and "波及" in names and "增殖" in names, "§1 后索引全量（含副本节）"
    assert "寄生" not in names, "已删除旧道纹不得回流"
    assert sync.extract_derivative_daowen(DAOWEN_INDEX_FILE) == [], "静态衍生类别已取消"
    assert sync.extract_daowen_from_file(README_FILE) == []
