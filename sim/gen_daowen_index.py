#!/usr/bin/env python3
"""生成 全道纹索引.md（一次性工具：道纹数据源变更后重跑即可）。

数据源（全部取当前版本引擎/文档事实，不抄旧数据）：
- 效果正文/支付方式：运行时道纹取 engine/rule_engine.py 或 DaoWenEngine.calculate_*；DRAFT_DAOWEN 仅预留给未来的纯草案节点
- 归属分类：engine/gamedata.py（通用核心 / REGION_EXCLUSIVE / RACE_EXCLUSIVE / BLOODLINE_EXCLUSIVE / UNIMPLEMENTED）；原始/转化怪物分类已取消
- 残韵闭环：engine/daowen.py DaoWenEngine.CLOSED_LOOPS
- 承载怪物：已实现副本文档及沉沦海专属网络草案的全部面板行（怪物池 + 事件/雇佣面板）
"""
import inspect
import difflib
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.daowen import DaoWenEngine, ResonanceEngine, display_resonance_node  # noqa: E402
from engine import derivatives as derivative_rules  # noqa: E402
from engine.rule_engine import DAOWEN_RULES, UNMIGRATED_REASON  # noqa: E402
from engine.gamedata import (  # noqa: E402
    REGION_EXCLUSIVE_DAOWEN,
    REGION_TIERS,
    SHAFA_LOOP_DAOWEN,
    UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN,
    UNIMPLEMENTED_DAOWEN,
    WUXING_DAOWEN,
    FIRST_EMBRACE_DAOWEN,
    RACE_EXCLUSIVE_DAOWEN,
    BLOODLINE_EXCLUSIVE_DAOWEN,
    INNATE_DAOWEN,
    MARTIAL_DAOWEN,
    daowen_classification,
    daowen_origin,
)
from engine.dungeons import load_dungeon_documents  # noqa: E402

DaoWenEngine.register_all()

# 纯草案节点只收录定义，不进入DaoWenEngine运行时注册表。
# 流动与遗忘已于2026-10-29接入运行时，改从DaoWenEngine docstring取正本。
# 龙心谷【炽热】【熔化】【锻造】已实装，草案字典清空。
# 这里只预留给未来的纯草案节点（未注册进 DaoWenEngine 的候选），实装后必须移出。
DRAFT_DAOWEN = {}

# 当前面板为 `名字（血限/法限，道纹…）`；旧副本草案的第三个速限值只作语法兼容并忽略。
# 同时识别历史 `血限×法限/速限`，捕获道纹列时一律保留在 group(6)。
PANEL = re.compile(r'^([\u4e00-\u9fff\w·]+)[（(](\d+)(?:[×x](\d+)|/(\d+))(?:/(\d+))?(?:[，,]([^)）\n]*))?[）)]')

# ---------- 采集 ----------
effects, costs, params_of = {}, {}, {}
for name, fn in DaoWenEngine._registry.items():
    rule_definition = DAOWEN_RULES.get(name)
    if name in derivative_rules.BY_NAME and not derivative_rules.spec_of(name).cost_text:
        costs[name] = "—"
        effects[name] = derivative_rules.spec_of(name).effect_text
    elif rule_definition is not None:
        raw_cost = rule_definition.cost_text("X")
        if rule_definition.cost_type == "消耗":
            costs[name] = f"支付：法力{raw_cost.removeprefix('消耗')}"
        elif rule_definition.cost_type == "冷却":
            costs[name] = f"支付：冷却{raw_cost.removeprefix('冷却').removesuffix('场')}"
        else:
            costs[name] = f"支付：{raw_cost}"
        effects[name] = rule_definition.effect_text(
            x="X", target_name=None if rule_definition.default_subject == "自身" else "[目标]"
        ) + "。"
    else:
        doc = (fn.__doc__ or "").strip().splitlines()
        first = doc[0].strip()
        # 2026-10-03：容忍道纹名后的括注（如「全速X（原名【迟滞】）」「必中X（2026-09-28 二次更正）」），
        # 括注不参与解析；效果正文仍取紧随其后的第一段。
        m = re.match(r'^\S+?\s*X(?:/[A-Za-z]+)?(?:（[^）]*）)?[：:](.+?)。(.*)$', first)
        if not m:
            # 兼容以逗号分隔 cost/effect 的单行原文（如 2026-12-10 阴阳/化力裁定原文）。
            m = re.match(r'^\S+?\s*X(?:/[A-Za-z]+)?(?:（[^）]*）)?[：:](.+?)[，,](.*)$', first)
        assert m, f"{name}: docstring 格式无法解析: {first!r}"
        costs[name] = m.group(1).rstrip('。')
        eff = m.group(2)
        effects[name] = (eff + "。") if eff and not eff.endswith("。") else eff
    params_of[name] = list(inspect.signature(fn).parameters)

for name, draft in DRAFT_DAOWEN.items():
    costs[name] = draft["cost"]
    effects[name] = draft["effect"]
    params_of[name] = draft["params"]

# 承载怪物：扫描已实现副本 + 本阶段纳入道纹索引的沉沦海草案面板。
# 其它未实现草案仍不计入当前可用道纹的承载怪物列。
carriers = defaultdict(list)
dungeon_documents = load_dungeon_documents()
sunken_sea_path = ROOT / "副本" / "沉沦海.md"
if sunken_sea_path.is_file():
    dungeon_documents["沉沦海"] = sunken_sea_path.read_text(encoding="utf-8")
for region, text in sorted(dungeon_documents.items()):
    for line in text.splitlines():
        m = PANEL.match(line.strip())
        if m and m.group(6):
            # 新面板格式的道纹列不带次数（如「畸变，坏死，狂暴」），旧格式带次数（如「执念2」）。
            # 两种都解析：有次数就带次数，没有就只记怪物名。
            for token in re.split(r'[，,、]', m.group(6)):
                token = token.strip()
                mm = re.match(r'^([\u4e00-\u9fff·]+?)(\d+)?$', token)
                if not mm or mm.group(1) not in (set(DaoWenEngine._registry) | set(DRAFT_DAOWEN)):
                    continue
                entry = f"{m.group(1)}{mm.group(2) or ''}"
                if entry not in carriers[mm.group(1)]:
                    carriers[mm.group(1)].append(entry)

# 残韵边（双向：——同一条边正反两向都走，同一种残韵、同样消耗一次）
out_edges = defaultdict(list)
for _name in (list(DaoWenEngine._registry) + list(DRAFT_DAOWEN)):
    for _p in ResonanceEngine.get_available_resonance(_name):
        out_edges[_name].append(
            f"（{_p['resonance_type']}）→{_p['target_daowen']}"
            f"（{'正向' if _p['direction'] == '正向' else '反向'}）")
in_edges = defaultdict(list)

# 目标需求
def target_label(name):
    p = params_of[name]
    if name == "波及":
        return "X个（显式提交）"
    if name == "共罪":
        return "X个非自身（显式提交）"
    if name == "招魂":
        return "X个已死亡角色（显式选择）"
    if name == "勾魂":
        return "道纹来源、X种道纹、1个接收造物（显式选择）"
    if name == "合体":
        return "X个造物（显式选择）"
    if name == "唤潮":
        return "自身周围X个可用地图格"
    if name == "蜃景":
        return "自身所在格"
    if "target" in p:
        return "需显式选定"
    # 【必中】的结算函数签名是 calculate_bizhong(x)，没有 target 形参，会被下面的
    # 兜底判成「自身」——那是 2026-09-28 的 self-buff 旧口径。增强后
    # 它是「你选中的[目标]无法进行回合外行动」，按规则文必须显式选定目标。
    if name == "必中":
        return "需显式选定"
    if name == "穿梭":
        return "需显式选定（任意角色）"
    doc = effects[name]
    if "所有敌方" in doc:
        return "敌方全体"
    if re.search(r"所有|全场|场上所有", doc):
        return "全局"
    return "自身"

# 确定性顺序（2026-10-03 修）：REGION_EXCLUSIVE_DAOWEN 的值是 **set**，直接迭代会得到
# 随进程变化的哈希序——每次重新生成索引，副本专属段与总览表里的行序都会漂移。
# 这里改为确定口径：先按该副本闭环链的出场顺序，其余按名字排序补齐。
def region_daowen_order(region: str) -> list:
    # 纯草案节点（未注册进运行时的候选）也归入其副本小节，与可获取/可发动的专属池分开标记。
    ns = set(REGION_EXCLUSIVE_DAOWEN[region]) | {
        name for name, owner in UNIMPLEMENTED_DAOWEN.items()
        if owner == region and name in DRAFT_DAOWEN
    }
    # 2026-11-02 节点组大改：顺序取该副本节点组里的节点出场序（已去重）。
    chain: list = [n for n in ResonanceEngine.nodes_of_region(region) if n in ns]
    return chain + sorted(ns - set(chain))


# 分类（2026-12-21 用户裁定：6 先天只阴阳出生自带且免页；格挡/原10衍生牌均为普通后天）
CATEGORY = {}
for n in SHAFA_LOOP_DAOWEN:
    CATEGORY[n] = "shaifa"
CATEGORY["共罪"] = "unimpl"
CATEGORY["怜悯"] = "unimpl"
CATEGORY["篡改"] = "other"
for _n in INNATE_DAOWEN:
    CATEGORY[_n] = "innate"
for _n in MARTIAL_DAOWEN:
    CATEGORY[_n] = "martial"
# 原衍生池 10 牌已全部转为普通后天道纹，不再是衍生类别。
for _n in derivative_rules.DERIVED_DAOWEN:
    CATEGORY[_n] = "former_derivative"
# 化力、庇护退出先天成为普通后天；格挡为新注册普通后天道纹。
# 化力、庇护退出先天成为普通后天；铸盾（原【格挡】改名）为普通后天道纹。
for _n in ("化力", "庇护", "铸盾", "慈悲"):
    CATEGORY[_n] = "other"
for _n in WUXING_DAOWEN:
    CATEGORY[_n] = "wuxing"
for n in ("全力", "必中", "飞行", "强化", "弱化", "压迫"):
    CATEGORY[n] = "common"
for region in REGION_EXCLUSIVE_DAOWEN:
    for n in region_daowen_order(region):
        CATEGORY[n] = region
for race, pool in RACE_EXCLUSIVE_DAOWEN.items():
    for n in pool:
        CATEGORY[n] = race
for n in BLOODLINE_EXCLUSIVE_DAOWEN:
    CATEGORY[n] = "bloodline"
for n in FIRST_EMBRACE_DAOWEN:
    CATEGORY[n] = "first_embrace"
for n, region in UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.items():
    CATEGORY[n] = "unimpl"

# 「其他通用」按显式顺序渲染（不属于通用节点组、也不属于任何副本节点组的通用道纹）。
OTHER_DAOWEN = ["化力", "庇护", "铸盾", "慈悲", "篡改"]  # 普通后天（前四者不属任何组，篡改属四组）
INNATE_NAMES = list(INNATE_DAOWEN)
MARTIAL_NAMES = list(MARTIAL_DAOWEN)

assert set(CATEGORY) == (set(DaoWenEngine._registry) | set(DRAFT_DAOWEN)), (
    set(CATEGORY) ^ (set(DaoWenEngine._registry) | set(DRAFT_DAOWEN)))

# 特殊注记（引擎机制，非数值）
NOTES = {
    "血契": "按你的名义支付量让目标额外支付X倍同种资源，不是代付；目标资源不足扣至0，生命不足正常命零。血契不能局外生效。",
    "唯一": "任何方式成功使用过的道纹都进入历史；持续X内不能再次使用。",
    "穿梭": "原【封印】改名（2026-12-21 起为普通后天道纹）：支付异变X，使一个显式选定的[目标]（任意角色，不限怪物）于X回合后进入战场（延后回场）；暂离仍阻塞战终，怪物回场当回合不发动道纹，最终命零正常进入死亡与属性点结算。",
    "凋零": "一次性瞬发效果，只在施放当次按场上快照判定；不挂持续状态，后续生命变化及新单位入场不会再次触发。只判定除[目标]外其他在场角色的当前生命，施法者并非目标时同样参与判定；直接判死而非伤害。",
    "压迫": "纯目标限制：除本次显式[目标]外，所有角色仅能显式选择自身为[目标]，持续X回合；状态挂在该目标身上，不检查生命、不判死。与飞行互为反转。",
    "沉溺": "目标即将进入普通回合或大梦产生的额外回合时消耗1次阻断并跳过该次完整回合；降至0的本次仍跳过。被跳过者不执行回始/回终、主动出手、凡庸计数或状态递减，其他角色与世界回合照常。",
    "招魂": "唤回者为[造物]，[战终]消失。施法者从本场死亡名单中显式选择；每个死亡角色只唤回一次。X 按通用目标规则结算。",
    "真理": "初拥之夜选项5授予的血族专属道纹。X=陈述句数，由DM逐句裁定真伪；任一句被判定为说谎，目标立即命零。拒绝回答或无法回答不等于说谎。冷却2场战斗。",
    "原初": "支付异变5X，借用目标身上自身未拥有的随机X种道纹。",
    # 2026-11-30（Issue #150）：【透支】已并入【聚能】，注册表里只有【聚能】；
    # 旧名只保留读入兼容别名（engine/daowen.py::LEGACY_DAOWEN_ALIASES），
    # 注记必须跟着注册名走，否则每次重生成都会把已删条目印回索引。
    "阴阳": "先天道纹：支付 X 点法力，对目标造成 X 次0～∞伤害，0≤总和≤X²（2026-12-10 裁定原文）。原【日灼】【月蚀】只保留读入别名。",
    "金行": "穿透伤害只无视格挡，【化力】仍能抵消。",
    "木行": "吸血量等于实际造成的伤害量（超杀不算）；自疗达阈值照常癌变。",
    "水行": "逐段结算，每段都触发双方的受击窗口。",
    "火行": "到期清除时按实际扣掉的生命还回：不算回复、不触发癌变；生命已归零者不还回，仍按总则在下回合开始死亡。",
    "土行": "份额按总则取整。选自己为[目标]则其他人分担；选他人则施法者也在分担之内。",
    "化力": "普通后天道纹（原先天道纹，2026-12-21 退出先天）：支付X点法力，目标获得X层化力，每层抵消1次0～∞伤害，持续∞，层数用尽即消散。0伤害照样消耗1层；代价与直接失去生命不是伤害，不消耗化力。同名叠层。",
    "饥饿": "施加时立即把[血限]压到当前生命（不产生失血）；持续X，到期还原施加前的[血限]。",
    "扭曲": "治疗增量经×2^X 放大后，按单次回复增量与癌变阈值判定是否触发[癌变]。",
    "淬火": "当前耐久+X，不超过各自的耐久上限（满耐久条目无收益）。",
    "涌潮": "法限变为∞期间当前法力可突破法限；到期把当前法力压回原法限。可作用于任意目标。",
    "迟滞": "每一次行动所需出手+1，含零出手的回合外行动。",
    "庇护": "免疫的是敌方实际选中[目标]的事件：攻击按击，一击一次；道纹及其他效果按实际选中次数逐次消耗（含多目标／逐击）。"
            "被免疫的那次效果整体不结算，不是减免也不是格挡。必中只限制目标回合外主动发动道纹，与庇护的选中免疫独立判定，不改变其规则。"
            "敌方选中即扣次（含0伤的选中效果），与伤害数值无关。",
    "铸盾": "支付法力X，使[目标]获得 X² 格挡（原【格挡】道纹改名【铸盾】，状态名保留格挡）。"
            "格挡分批持有：每批独立持续2个目标回合，先扣最早到期的一批，0伤不扣层，持有量无上限。"
            "普通后天道纹，仅经残韵等后天途径获得；[目标]可显式选自己。",
    "看破": "2026-12-21 裁定原话：「支付：法力X，目标可以看到所有数值，持续 X」。"
            "给[目标]挂持续X的【看破】状态（不用回蓝机制已占用的「洞察」作状态名），持续期间可通过 "
            "CombatEngine.visible_values_for / GameEngine.get_visible_values 读取全场纯数值面（含普通 to_dict 不列出的道纹当前X）。"
            "按既有架构不改 execute_action 的上帝视角审计返回与 duel_perspective 死斗前台战报过滤。",
    # —— 第2批§1 搬迁：以下条目原在《规则正文》单体条文/状态清单中，规则正文删条文后以本注为准 ——
    "脆弱": "一次性次数型状态：目标下一次实际失去生命时，按本次实际失血量额外结算X份，合计X+1份，随后全部层数清空；重复份在同一笔结算内合并落地，不另开「失去生命前／后」反应窗口，也不再触发另一层脆弱。任何真实降血通道都算——伤害、代价失血、直接失血、血限压顶；被【庇护】整笔免疫时不算失去生命，脆弱不消费。",
    "破碎": "复制份与原伤害数值完全相同，不重算伤害来源、法力、伤害实例数或其他伤害修正（原伤害100、X=3 时共承受4次100）；复制份不过护盾与减伤，按固定值直接扣生命，不再触发「受到伤害前／后」窗口，也不会自我增殖。",
    "传送": "脱离进度层数 ≥ 敌方法限 − 目标法限 时立刻脱离：轮回者一侧达成则本场战斗结束，敌方一侧达成则只有该单位脱离本场战斗（走统一【离场】，不视为击杀、不给[属性点]）。敌方取敌方场上存活单位中最高[法限]，目标法限取发动对象自身[法限]，差值为零或负数按0收口（任意正的X立刻脱离）。【不离】生效时在支付前即被拒绝：不扣法力、不加层数。",
    "明灭": "由施法者指定目标和遗物。目标持有的遗物不足 X 件时，X 降至实际件数，按降后的 X 支付生命；X 降为 0 时不发动、不支付生命、不消耗出手。",
    "净化": "仅限法限、枯竭、血限、异变，最低降至0；单选项省略层数时按X层计，未用完的层数不退费。净化枯竭只减少尚未在下一次[战始]结算的待扣额度。失忆、冷却、唯一、生命/流血、法力、属性点等已发生的历史结果与不可逆记录不能净化。",
    "流动": "须提交接收目标flow_target_ref与X个状态索引；移动原状态对象，保留剩余回合和效果数据。目标有效持续状态不足X时，X自动降至实际种数，按降后的X支付法力；X降为0时不发动、不支付法力、不消耗出手；未显式选择状态时自动全选降后的X种。",
    "遗忘": "目标有效持续状态不足X时，X自动降至实际种数，按降后的X支付法力；X降为0时不发动、不支付法力、不消耗出手；未显式选状态时自动全选降后的X种。",
    "操纵": "行动仍由本人选择；跳过、无目标行动和非选中伤害不扣次数。",
    "变形": "选X个[目标]（可含自己），每个目标各挑一族：微光者／怪物／鲛族／血族／龙族／NPC"
            "（清单唯一事实源＝`engine/enums.py::RACE_IDENTITIES`；朋友／员工／轮回者／造物／妖怪／赤族是亚种，不作候选）。"
            "提交须正好X个互不重复的目标、每个都写明种族，缺项／重复／写亚种名一律不发动、不扣法力、不消耗出手。"
            "只改种族（即身份）栏，身份随种族走；同时交换先天遗物（失去原种族的、得到新种族的），"
            "不移动朋友／员工名单、不发《死者之书》、不改面板数值；到期恢复原种族并把先天遗物换回来。",
    "初拥": "持续期间每逢回合结算重新对齐；对齐是关系规则，不按回复／失血结算。",
    "勾魂": "造物已持有同名时该种不转移；[目标]有【出土】余次时按次保留原纹、改为复制。",
    "聚能": "属性点按面板折算计算；本条只按点数取百分比，不做兑换。",
    "召唤": "默认法限为0；指定法限后，剩余点数全部分配给血限。入场配置见《规则正文·NPC》。",
    "锻造": "只发现既有固定规格遗物，不接受自定义物品名称或效果。",
    "豪夺": "夺取期间施法者真正持有；到期归还。",
    "永生": "直接失血与代价不是伤害，不转换；回复照常受禁疗等规则约束。",
    "借尸": "到期恢复借用前的[法限]、[血限]、当前法力与当前生命。",
    "立冢": "进入尸体账本，可供【招魂】【借尸】使用，不触发死亡结算。",
    "合体": "被并入的造物离场，不视为击杀。",
    "重演": "不再另付该道纹的代价；需要额外选择的道纹不能被重演。",
    "病变": "仅限法限、枯竭、血限、异变。",
    "感染": "替换时保留原道纹信息，供尘封图书馆恢复；后续感染仍须主动发动并支付代价。",
    "逆血": "持续结束时恢复至本次互换发生前记录的当前生命，而不是按届时数值再次互换；不回退期间的回复记录、失血记录或已支付代价。",
    "索取": "按实际支付量获得。",
    "炽热": "0耐久仍可被维修等效果恢复。",
    "熔化": "移除条目本身，切断之后对原条目的恢复与同名合并。",
    "回炉": "发现池与【锻造】相同（既有固定规格遗物）。",
    "必中": "以发动道纹步骤构成的回合外反应法术也受此限；非道纹类回合外响应与主动遗物不因【必中】一概封锁，自动触发和预存状态照常结算。",
    "冰冻": "目标不足X种时，X在支付、冷却与效果结算前自动降至实际种数；目标0种时X降为0，不发动、不支付代价、不消耗出手。",
}

def tetra_chain(region):
    """把一个副本的节点组关系渲染成「反转/转换/曲解 各一组 ⇄」的文本。"""
    blocks = []
    for name, edges in ResonanceEngine.tetrahedra_of_region(region).items():
        groups = {}
        for src, rtype, dst in edges:
            groups.setdefault(rtype, []).append(
                f"{display_resonance_node(src)}⇄{display_resonance_node(dst)}")
        rendered = "；".join(f"{rtype}：{'、'.join(pairs)}"
                             for rtype, pairs in groups.items())
        blocks.append(f"{name}（{rendered}）")
    return "　｜　".join(blocks)

# ---------- 渲染 ----------
L = []
A = L.append
A("# 全道纹索引")
A("")
A("查道纹用这份。每条写清：怎么支付、效果是什么、作用在谁身上、和哪些道纹互为残韵、哪些怪物会带。")
A("通用规则见[《通用规则》](规则正文.md)；每条道纹的完整条文在本索引对应条目，这里只做速查。")
A("")
A(f"本索引收录 {len(DaoWenEngine._registry) + len(DRAFT_DAOWEN)} 条道纹："
  f"先天 {len(INNATE_NAMES)}、"
  f"通用核心（一·二组）{len(SHAFA_LOOP_DAOWEN)}、三·四组 6、"
  f"原衍生池普通后天牌 {len(derivative_rules.DERIVATIVE_SPECS)}、"
  f"其他普通后天 {len(OTHER_DAOWEN)}、"
  f"副本专属、种族专属与未开放副本专属道纹若干（详见下方各分节）。")
A("")
A("> 通用规则（自由控X、[目标]、代价结算、平分、声明等）见[《通用规则》](规则正文.md)，本文件不重复。")
A("> 跳过结转：保留并跨回合累积未消耗的出手；完整口径见[规则正文](规则正文.md#战斗行动)。")
A("")
A("## 目录")
A("")
A("- [总览表](#总览表)")
A(f"- [先天道纹（{len(INNATE_NAMES)}）](#先天道纹{len(INNATE_NAMES)})")
A(f"- [通用核心（一·二组，{len(SHAFA_LOOP_DAOWEN)}）](#通用核心一二组{len(SHAFA_LOOP_DAOWEN)})")
A(f"- [其他普通后天道纹（{len(OTHER_DAOWEN)}）](#其他普通后天道纹{len(OTHER_DAOWEN)})")
A(f"- [五行（{len(WUXING_DAOWEN)}）](#五行{len(WUXING_DAOWEN)})")
A(f"- [普通后天道纹·原衍生池牌（{len(derivative_rules.DERIVATIVE_SPECS)}）](#普通后天道纹原衍生池牌{len(derivative_rules.DERIVATIVE_SPECS)})")
for _r in REGION_EXCLUSIVE_DAOWEN:
    A(f"- [{_r}专属（{len(region_daowen_order(_r))}）](#{_r}专属{len(region_daowen_order(_r))})")
for _race, _pool in RACE_EXCLUSIVE_DAOWEN.items():
    A(f"- [{_race}专属（{len(_pool)}）](#{_race}专属{len(_pool)})")
if BLOODLINE_EXCLUSIVE_DAOWEN:
    A(f"- [血族专属（{len(BLOODLINE_EXCLUSIVE_DAOWEN)}）](#血族专属{len(BLOODLINE_EXCLUSIVE_DAOWEN)})")
A(f"- [初拥专属（{len(FIRST_EMBRACE_DAOWEN)}）](#初拥专属{len(FIRST_EMBRACE_DAOWEN)})")
A("- [道纹归属与获取途径](#道纹归属与获取途径)")
A("")
A("---")
A("")

# 总览表
A("## 总览表")
A("")
A("| 道纹 | 分类 | 来源／修习途径 | 支付方式 | [目标] | 残韵路径（双向） | 承载怪物 |")
A("| --- | --- | --- | --- | --- | --- | --- |")
CAT_LABEL = {
    "shaifa": "通用核心", "common": "通用",
    "扭曲都市": "扭曲专属", "罪孽都市": "罪孽专属", "龙心谷": "龙心专属",
    "乱葬岗": "乱葬专属", "沉沦海": "沉沦海专属", "荒疫古城": "荒疫专属", "鲛族": "鲛族专属",
    "bloodline": "血族专属", "other": "普通后天", "wuxing": "普通后天", "first_embrace": "初拥专属", "unimpl": "副本未开放",
    "former_derivative": "普通后天", "innate": "先天", "martial": "武学修习",
}
order = list(dict.fromkeys(
    INNATE_NAMES
    + list(SHAFA_LOOP_DAOWEN)
    + ["全力", "必中", "飞行", "压迫", "弱化", "强化"]
    + ["共罪", "怜悯"]
    + OTHER_DAOWEN
    + list(WUXING_DAOWEN)
    + [n for r in REGION_EXCLUSIVE_DAOWEN for n in region_daowen_order(r)]
    + [n for pool in RACE_EXCLUSIVE_DAOWEN.values() for n in sorted(pool)]
    + sorted(BLOODLINE_EXCLUSIVE_DAOWEN)
    + sorted(FIRST_EMBRACE_DAOWEN)
    + sorted(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN)
    + [s.name for s in derivative_rules.DERIVATIVE_SPECS]
))
assert set(order) == set(DaoWenEngine._registry), (
    "总览顺序列表须恰好覆盖全部注册道纹一次", set(order) ^ set(DaoWenEngine._registry))
for name in order:
    out = "、".join(out_edges[name]) if out_edges[name] else "—"
    if name == "共罪":
        out = "—（不属于残韵闭环）"
    c = carriers.get(name, [])
    cstr = "、".join(c[:6]) + (f"…+{len(c)-6}" if len(c) > 6 else "") or "—"
    origin = daowen_origin(name)
    A(f"| {name} | {daowen_classification(name)} | {origin['source']}／{origin['path']} | {costs[name]} | {target_label(name)} | {out} | {cstr} |")
A("")
A("> 「…」表示承载怪物超过 6 种，逐条见下方分类小节。")
A("")
A("---")
A("")

def section(title, names, note_lines=(), loop=None, loop_title=None):
    A(f"## {title}")
    A("")
    for n in note_lines:
        A(n)
        A("")
    if loop:
        A(f"残韵关系（节点组，双向）：{tetra_chain(loop)}")
        A("")
    for name in names:
        A(f"### {name}")
        # 条目正文必须以道纹名开头：旧模板漏了名字，只渲染成「X：支付：…」。
        A(derivative_rules.docstring_of(name) if name in derivative_rules.BY_NAME else
          f"{name}X：{costs[name]}。{effects[name]}" if effects[name]
          else f"{name}X：{costs[name]}。")
        origin = daowen_origin(name)
        meta = [f"分类：{daowen_classification(name)}（按获取方式）",
                f"来源：{origin['source']}", f"修习途径：{origin['path']}",
                f"获取条件：{origin['acquire']}", f"[目标]：{target_label(name)}"]
        if name in DRAFT_DAOWEN:
            meta.append("执行状态：当前定义尚未实现")
        if name == "共罪":
            meta.append("残韵路径：—（不属于残韵闭环）")
        elif out_edges[name]:
            meta.append("残韵路径（双向）：" + "、".join(out_edges[name]))
        c = carriers.get(name, [])
        meta.append("承载：" + ("、".join(c) if c else "—"))
        A(f"> {' ｜ '.join(meta)}")
        if name in NOTES:
            A(f"> 注：{NOTES[name]}")
        A("")

section(f"先天道纹（{len(INNATE_NAMES)}）", INNATE_NAMES,
        note_lines=["**道纹分类（按获取方式，只有两类）**：道纹只分先天与后天（普通后天道纹）两类。先天共 6 个：聚能、召唤、阴阳、传送、明灭、看破。",
                    "出生规则（2026-12-21 裁定）：所有角色（含怪物、[造物]）出生时只自带【阴阳】；开局已取消后天初始道纹 3 选 1，照常获发 1 件 3/3【残韵核心】。",
                    "先天道纹经出生配置、绝境觉醒或残韵反向获得。",
                    "死者之页：先天道纹不占页；普通后天道纹与遗物各占 1 张死者之页。"])

section(f"通用核心（一·二组，{len(SHAFA_LOOP_DAOWEN)}）", list(SHAFA_LOOP_DAOWEN),
        note_lines=["本节 8 种均为普通后天道纹（含【穿梭】——原【封印】于 2026-12-21 改名），各占 1 张死者之页，可经残韵、【典当】发现等后天途径获得。",
                    "本节经残韵、【典当】发现等后天途径获得。"],
        loop="通用")

section(f"其他普通后天道纹（{len(OTHER_DAOWEN)}）", OTHER_DAOWEN,
        note_lines=["本节 4 种均为普通后天道纹：【化力】【庇护】于 2026-12-21 退出先天成为普通后天，【铸盾】（原【格挡】改名）为普通后天道纹，【篡改】属通用四组。",
                    "普通后天道纹各占 1 张死者之页，仅经残韵、【典当】等后天途径获得；【化力】【庇护】【铸盾】也不在【典当】发现池（典当池保持原 15 项口径）。"])

section(f"五行（{len(WUXING_DAOWEN)}）", list(WUXING_DAOWEN),
        note_lines=["均为普通后天道纹，仅能由【阴阳】经转换残韵取得（发动者指定行），各占 1 张死者之页；【长明芯】只免【阴阳】。"])

DERIVATIVE_NAMES = [s.name for s in derivative_rules.DERIVATIVE_SPECS]
for spec in derivative_rules.DERIVATIVE_SPECS:
    if spec.name not in NOTES:
        NOTES[spec.name] = f"普通后天道纹（原衍生池牌；原母本参考：【{spec.parent}】）。{spec.note}"
section(f"普通后天道纹·原衍生池牌（{len(DERIVATIVE_NAMES)}）", DERIVATIVE_NAMES,
        note_lines=[
            "2026-12-21 用户裁定：以下 10 张原衍生池牌已全部转为普通后天道纹（is_derivative 为 False）。",
            "它们各占 1 张死者之页，经普通 use_daowen 按原有费用与原效果发动，不再通过静态衍生发现池获取，不新增进【典当】池。",
        ])

section("通用道纹（三·四组，6）",
        ["全力", "必中", "飞行", "压迫", "弱化", "强化"],
        note_lines=["六种道纹均为普通后天道纹，可经残韵、【典当】发现等后天途径获得。",
                    "残韵关系（双向）：三组：反转 强化⇄弱化、全力⇄（待补）；转换 强化⇄全力、弱化⇄（待补）；曲解 强化⇄（待补）、弱化⇄全力。",
                    "四组：反转 必中⇄飞行、压迫⇄篡改；转换 必中⇄压迫、飞行⇄篡改；曲解 必中⇄篡改、飞行⇄压迫。",
                    "重复发动同一道纹按同一X计费。"])
A("> 旧道纹【愤怒】已转换为遗物【怒火针】，固定使指定目标法力消耗减半，持续2回合；详见[物品索引](物品索引.md#怒火针)。")
A("")

for region in REGION_EXCLUSIVE_DAOWEN:
    ns = region_daowen_order(region)
    notes = ["地区不设阶级（2026-12-29 任务单一）。本地区专属道纹经残韵从本地区怪物处转化获得；其它地区专属道纹不可经残韵获得。"]
    if region == "沉沦海":
        notes.append("【唤潮】【蜃景】不属于闭环，由鲛渊陵墓的两个独立选项获得；怪物面板既有配置保留。")
        notes.append("【流动】【遗忘】须按X选择持续状态，流动还要另选接收目标；可选状态数量不足时拒绝发动。")
        notes.append("【涌潮】与【冰冻】互为反转。")
    if region == "龙心谷":
        notes.append("龙心谷满 8 纹、两组（2026-11-08 最终结构）：一组=淬火/炽热/百炼/锈蚀，二组=锻造/熔化/回炉/重铸。")
        notes.append("【锻造】只发现既有固定规格遗物，不接受自定义物品名称或效果；领取时耐久按本次 X 覆盖。")
    section(f"{region}专属（{len(ns)}）", list(ns), note_lines=notes,
            loop=region, loop_title=region)
    if region == "龙心谷":
        A("> 原龙心谷专属道纹【加害】已正式转换为遗物【灼罪钉】，固定使指定目标每次受到伤害+1，持续2回合；详见[物品索引](物品索引.md#灼罪钉)。")
        A("")

for race, pool in RACE_EXCLUSIVE_DAOWEN.items():
    section(f"{race}专属（{len(pool)}）", sorted(pool),
            note_lines=[f"仅通过{race}专属机制获得；普通残韵不能授予。"])

if BLOODLINE_EXCLUSIVE_DAOWEN:
    section(f"血族专属（{len(BLOODLINE_EXCLUSIVE_DAOWEN)}）", sorted(BLOODLINE_EXCLUSIVE_DAOWEN),
            note_lines=["仅通过血族专属机制获得；普通残韵不能授予。",
                        "血族专属获取机制尚未接入；当前不可经【典当】发现或残韵获得。"])
else:
    A("> 原血族专属道纹【消灾】已改为遗物【逆命筹】，详见[物品索引](物品索引.md#逆命筹)。")

section(f"初拥专属（{len(FIRST_EMBRACE_DAOWEN)}）", sorted(FIRST_EMBRACE_DAOWEN),
        note_lines=["初拥之夜专属道纹：仅由对应初拥选项授予，不可经【典当】发现或残韵获得。"])

for owner in sorted(set(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.values())):
    names = [name for name, region in UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.items() if region == owner]
    section(f"{owner}专属道纹（{len(names)}）", names,
            note_lines=["所属副本尚未开放：这些道纹的条文已定，但暂时无法获得。"])

A("---")
A("")
A("## 道纹归属与获取途径")
A("")
A("0. **道纹分类（只有先天与普通后天两类）**：先天共 6 个（【聚能】【召唤】【阴阳】【传送】【明灭】【看破】），出生只自带【阴阳】，其余 5 个先天经绝境觉醒或残韵反向获得；先天道纹不占死者之页，全部普通后天道纹各占 1 页。以下 1–8 条是来源与获取条件，不构成第三类。")
A("1. **通用核心（一·二组）**：普通后天道纹集合（含【穿梭】，即原【封印】）；可经残韵、【典当】发现等后天途径获得。")
A("2. **副本专属**：经残韵从本副本怪物处转化获得。")
A("3. **通用普通后天**：全力、必中、飞行、压迫、弱化、强化、化力、庇护、格挡及原衍生池 10 牌均为普通后天道纹，经残韵、【典当】发现等后天途径获得；【典当】发现池维持原 15 项通用后天（其中【封印】换为【穿梭】）。")
A("4. **血族专属转换遗物**：【逆命筹】第2批Q23已入通用遗物池（耐久1）。")
A("5. **初拥专属**：【真理】仅由初拥之夜选项5授予，不可经【典当】发现或残韵获得。")
A("6. **角色道纹唯一**：同名道纹不重复存在；通过残韵获得的道纹X按自由规则（自由控X）自定义。")
A("7. **道纹默认局内发动**；局外发动须条文明示，当前明示项为【真理】【唤潮】【蜃景】；【唤潮】【蜃景】仅作用于开放地图。")
A("8. **自由控X（自由规则的下属条文，不单独成规）**：发动时可自由指定 1 ≤ X ≤ 当前可用法力/代价上限；【波及】的X还受合法目标数封顶；【共罪】的目标数随X（X个非自身目标），持续∞。")
A("")

out = ROOT / "全道纹索引.md"
wanted = "\n".join(L) + "\n"

if "--check" in sys.argv:
    # 与 gen_rules.py / gen_ai_context.py 同口径：只校验不落盘，供 CI 与收尾自检调用。
    if not out.exists():
        print(f"MISSING: 缺少 {out.name}，请跑 python3 sim/gen_daowen_index.py")
        raise SystemExit(1)
    if out.read_text(encoding="utf-8") != wanted:
        print("DRIFT: 全道纹索引.md 与引擎/事实源不一致，请跑 python3 sim/gen_daowen_index.py")
        diff = difflib.unified_diff(
            out.read_text(encoding="utf-8").splitlines(),
            wanted.splitlines(),
            fromfile="全道纹索引.md",
            tofile="sim/gen_daowen_index.py",
            lineterm="",
        )
        print("\n".join(diff))
        raise SystemExit(1)
    print(f"OK: 全道纹索引.md 与引擎一致（{len(L)} lines, {len(DaoWenEngine._registry) + len(DRAFT_DAOWEN)} indexed daowen; {len(DaoWenEngine._registry)} runtime）")
    raise SystemExit(0)

out.write_text(wanted, encoding="utf-8")
print(f"written {out}: {len(L)} lines, {len(DaoWenEngine._registry) + len(DRAFT_DAOWEN)} indexed daowen; {len(DaoWenEngine._registry)} runtime")
