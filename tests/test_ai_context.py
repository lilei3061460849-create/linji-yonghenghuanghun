"""外部 AI 单文件入口：规范源 → AI_CONTEXT.md 的可复现聚合。

外部 AI 常只会读取一个 GitHub raw URL，不能保证继续抓 README 的相对链接。AI_CONTEXT.md
优先保留世界观、角色名单，并附机制速查：道纹／遗物／
法术／已实现副本各取名称与一行效果（——外部 AI 不知道具体道纹与
遗物就会胡说八道）。通用规则正文、完整推演规范、副本机制细节与战报仍按需查询，
不成为新的规则正本。

本文件守住：
- 生成物逐字等于生成器输出；
- 来源＝世界观正典＋机制速查表＋角色名单；
- 通用规则正文、完整推演规范与副本机制不批量嵌入；
- 已废弃的角色扮演与推演约束不得进入生成上下文；
- README 保留外部 raw 入口，且说明生成物不是事实源。
"""
from pathlib import Path

from engine.document_sources import AI_CONTEXT_FILE, README_FILE
from sim.gen_ai_context import (
    OUTPUT,
    context_blocks,
    context_sources,
    digest_sources,
    render_context,
)

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / README_FILE
AI_EXPERIENCE = ROOT / "AI_EXPERIENCE.md"

REQUIRED_SOURCES = {"世界观.md"}
# AI 上下文必须能回答「这一手怎么打」。
# 规则正文只以「战斗行动」节的整段摘录进入（见 extract_actions），
# 其余机制原文照旧按需查询，因此它从 EXCLUDED_MECHANICS_SOURCES 移入速查。
DIGEST_SOURCES = {"规则正文.md", "全道纹索引.md", "物品索引.md", "法术索引.md", "副本索引.md", "角色记忆"}
EXCLUDED_MECHANICS_SOURCES = {
    "推演规范.md", "死者之书.md",
    "副本/扭曲都市.md", "副本/罪孽都市.md", "副本/龙心谷.md", "副本/乱葬岗.md",
}

FORBIDDEN_IN_BODY = (
    "```toml", "data/rules", "gen_rules", "gen_ai_context", "sim/", "engine/", "tests/",
    "action_count", "define_spell", "use_daowen",
    "战斗推演格式", "报告书写口径", "遗言格式", "自创法术标准语法", "触发时机接线状态",
    "收录规则", "待核查区", "正文区", "未实现副本草案遗物", "鲛族遗物沉沦海草案",
    "数值规则迁移状态", "新增副本规范", "未实现规则草案",
    "草案", "未实现", "占位", "待补", "尚未接入", "未接入",
)


def _bodies() -> dict[str, str]:
    return {relpath: body for _, relpath, body, _ in context_blocks()}


def test_ai_context_is_exactly_up_to_date_with_its_sources():
    """生成物逐字等于当前 render；防止忘记重生成。"""
    assert OUTPUT == ROOT / AI_CONTEXT_FILE
    assert OUTPUT.is_file(), "缺少外部 AI 单文件入口：AI_CONTEXT.md"
    assert OUTPUT.read_text(encoding="utf-8") == render_context(), (
        "AI_CONTEXT.md 与当前来源不一致，请跑 python3 sim/gen_ai_context.py")


def test_context_covers_canonical_sources_digests_and_excludes_bulk_mechanics():
    """来源＝世界观正典＋扮演规范＋机制速查＋角色名单；机制原文与副本机制仍按需查询。"""
    paths = {source.relative_path for source in context_sources()}
    paths |= {digest.path for digest in digest_sources()}
    assert paths == REQUIRED_SOURCES | DIGEST_SOURCES
    assert not (paths & EXCLUDED_MECHANICS_SOURCES)
    assert not any(path.endswith(".toml") for path in paths)
    assert README_FILE not in paths
    assert "报告.md" not in paths

    text = OUTPUT.read_text(encoding="utf-8")
    for relpath, body in _bodies().items():
        assert f"- 路径：`{relpath}`" in text
        assert body in text, f"AI_CONTEXT 缺少过滤后的来源正文：{relpath}"


def test_action_digest_is_only_the_combat_action_section():
    """边界：规则正文进上下文的两块只能是「战斗行动」与「法力结构」整段摘录，
    不许夹带别的规则章节。"""
    rule_blocks = {role: body for role, relpath, body, _ in context_blocks()
                   if relpath == "规则正文.md"}
    assert set(rule_blocks) == {"机制速查·行动", "机制速查·构造术"}, set(rule_blocks)
    body = rule_blocks["机制速查·行动"]
    # 2026-12-01：【攻击】行动条目道纹化为【太极X】（后天道纹），战斗行动节只留指引句，
    # 正式条文在道纹体系节；机制不变（出手X、上限＝速度×法力）。
    # 2026-12-06：【招架】改为【庇护】衍生道纹（付法力）。
    # 2026-12-09：删除【太极】（攻击行动随之退出），不再断言太极条文。
    assert "攻击行动即道纹【太极X】" not in body
    assert "总伤害上限＝当前速度×当前法力" not in body
    assert "攻击 X：失去 X 次出手" not in body  # 旧条目不得残留
    assert "招架X（【庇护】的衍生道纹，对任意伤害生效" in body
    assert "支付X点法力" in body  # 2026-12-09：招架改为支付X点法力、逐击减免
    # 只摘一节：篇幅有界，且其余章节标题一个都不许出现
    assert len(body) < 3000, f"行动摘录过长，疑似整篇规则被塞进来：{len(body)} 字"
    for other in ("基础定义", "道纹体系", "核心规则", "怪物准则", "特殊事件", "通用事件池"):
        assert other not in body, f"行动摘录混入了《规则正文》其它章节：{other}"
    structure_body = rule_blocks["机制速查·构造术"]
    assert "承载" in structure_body and "永焰X" in structure_body
    for other in ("基础定义", "道纹体系", "核心规则", "怪物准则", "特殊事件", "通用事件池"):
        assert other not in structure_body, f"结构摘录混入了《规则正文》其它章节：{other}"


def test_context_body_contains_no_code_interface_format_or_future_plans():
    """收录正文不含代码、接口、机械格式与未来规划。"""
    for path, body in _bodies().items():
        assert "`" not in body, f"正文残留代码反引号：{path}"
        for marker in FORBIDDEN_IN_BODY:
            assert marker not in body, f"正文残留「{marker}」：{path}"


def test_mechanics_digest_covers_daowen_relics_spells_and_regions():
    """机制速查必须给出具体名称与一行效果，供外部 AI 避免凭空编造。"""
    bodies = _bodies()
    daowen, relics = bodies["全道纹索引.md"], bodies["物品索引.md"]
    spells, regions = bodies["法术索引.md"], bodies["副本索引.md"]

    for marker in ("杀伐：支付：法力X。", "封印：支付：异变X", "聚能：支付2X次出手。", "变形：支付：法力X。"):
        assert marker in daowen, marker
    for name in ("不死", "出土", "篡改", "催化", "净化", "流动", "遗忘"):
        assert f"{name}：" in daowen, "已实装效果不能因所属副本尚未开放而被摘要丢弃"
    assert "分裂：支付：生命3X。创造X个1/1/1的造物为你而战。" in daowen
    assert "凋零：支付：法力10X。除[目标]外，当前生命≤X的角色立即死亡。" in daowen
    assert "沉溺：支付：法力10X。使[目标]无法经历X个回合。" in daowen

    for marker in ("守夜灯：", "万钧印：", "回锋刀：", "痛苦的偏爱：", "猩红果实："):
        assert marker in relics, marker
    assert "???" not in relics and "占位" not in relics

    for marker in ("先发制人：所需道纹 杀伐", "镇魔印：所需道纹 封印", "血炼周天："):
        assert marker in spells, marker
    assert "真理：支付：冷却2场。提出X句陈述，要求[目标]逐句言明真理；任一句被DM判定为说谎，目标立即命零。" in daowen
    assert "无法开口" not in daowen, "旧禁言描述不得重新进入派生上下文"

    for marker in ("扭曲都市（一阶", "乱葬岗（二阶"):
        assert marker in regions, marker


def test_ai_experience_keeps_development_collaboration_and_drops_old_playbooks():
    """开发协作规范保留；旧角色扮演与手操脚本从源文件彻底移除。"""
    content = AI_EXPERIENCE.read_text(encoding="utf-8")
    assert "## AI开发协作规范" in content
    assert "## 第四宇宙开发与维护规则（项目最高优先级）" in content
    for marker in (
        "## AI角色扮演、协作规范与推演铁律",
        "### 职责划分",
        "### 角色性格塑造",
        "### 外部推演守则",
        "### 行文十诫",
        "### 推演铁律",
        "## 战斗推演原子流水线与典型实战示例",
        "### 白刃战双操推演模式",
        "## 现行手操经验",
        "手操铁律",
        "死锁判卫冕",
        "待修缺陷",
        "当前固定2次",
    ):
        assert marker not in content, marker


def test_obsolete_roleplay_and_simulation_constraints_are_not_packed():
    """旧角色扮演脚本与推演铁律不得重新进入单文件上下文。"""
    text = OUTPUT.read_text(encoding="utf-8")
    for marker in ("外部推演守则", "角色性格塑造", "推演铁律", "行文十诫", "白刃战双操推演模式", "剧情优先", "单角色推演"):
        assert marker not in text, marker


def test_worldview_context_includes_both_creation_and_biology():
    body = _bodies()["世界观.md"]
    for marker in ("《造物学》与法力结构", "法力结构", "《生物学》与生命蓝图", "育兽术", "蔓生术", "演化术", "归源术", "两门学科的边界与互补"):
        assert marker in body, marker


def test_readme_exposes_the_one_url_external_ai_entry_and_context_contract():
    """README 暴露 raw 入口；上下文说明事实源边界与按需查询。"""
    readme = README.read_text(encoding="utf-8")
    assert "[AI_CONTEXT.md](AI_CONTEXT.md)" in readme
    assert ("https://raw.githubusercontent.com/lilei3061460849-create/"
            "linji-yonghenghuanghun/main/AI_CONTEXT.md") in readme

    text = OUTPUT.read_text(encoding="utf-8")
    for marker in (
        "## 使用契约（先读）", "## 来源目录与校验指纹", "## 打包正文",
        "死者之书的遗言不是规则", "副本状态要区分", "禁止手改",
        "世界观与机制速查上下文", "按需查询", "机制速查",
    ):
        assert marker in text
    assert len(text) < 25000, "AI_CONTEXT 应明显小于原先包含完整机制索引的版本"


def test_context_cli_writes_and_checks_the_generated_output(tmp_path, monkeypatch):
    """CLI 必须真正输出文件；--check 应发现过期内容且不能改写文件。"""
    from sim import gen_ai_context

    output = tmp_path / "AI_CONTEXT.md"
    monkeypatch.setattr(gen_ai_context, "OUTPUT", output)
    assert gen_ai_context.main(["--check"]) == 1
    assert not output.exists()
    assert gen_ai_context.main([]) == 0
    assert output.read_text(encoding="utf-8") == gen_ai_context.render_context()
    assert gen_ai_context.main(["--check"]) == 0
    output.write_text("stale\n", encoding="utf-8")
    assert gen_ai_context.main(["--check"]) == 1
    assert output.read_text(encoding="utf-8") == "stale\n"
