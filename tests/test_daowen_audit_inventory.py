"""审查覆盖护栏，不是道纹设计全部合规的证明。"""
import json
import re
import unittest
from pathlib import Path

from engine.daowen import DaoWenEngine

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / '内部/审查报告/全道纹标准审查清单-2026-10-28.json'


class DaoWenAuditInventoryTests(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads(AUDIT.read_text(encoding='utf-8'))['rows']

    def test_all_current_definitions_have_review(self):
        DaoWenEngine.register_all()
        runtime = set(DaoWenEngine._registry)
        dungeon = set()
        for path in (ROOT / '副本').glob('*.md'):
            dungeon.update(re.findall(r'^\d+\.([\u4e00-\u9fff]{2})X',
                                     path.read_text(encoding='utf-8'), re.M))
        examples = set()
        for path in (ROOT / 'data/custom_resources/examples').glob('*.json'):
            spec = json.loads(path.read_text(encoding='utf-8'))
            if spec['category'] == '道纹':
                examples.add(spec['name'])
        names = [row['name'] for row in self.rows]
        self.assertEqual(len(names), len(set(names)), '清单不得重复计数')
        self.assertEqual(set(names), runtime | dungeon | examples,
                         '定义有增删，须人工补审清单；不能自动标为合规')
        self.assertEqual({r['name'] for r in self.rows if r['runtime']}, runtime)
        self.assertEqual({r['name'] for r in self.rows if r.get('example')}, examples)

    def test_each_review_has_traceable_evidence_and_explicit_conclusion(self):
        allowed = {'暂未发现结构违规', '明确重审', '语义待定', '边界复核', '待按统一定义复核'}
        for row in self.rows:
            with self.subTest(name=row['name']):
                self.assertEqual(len(row['name']), 2)
                self.assertIn(row['review'], allowed)
                self.assertTrue(row['note'])
                self.assertTrue(row['sources'])
                for source in row['sources']:
                    path = ROOT / source['path']
                    self.assertTrue(path.is_file())
                    self.assertGreater(source['line'], 0)
                    self.assertTrue(source['text'])
                    # 源句变化须人工重审；行号仅供导航，不因上方增删行误报。
                    self.assertIn(source['text'], path.read_text(encoding='utf-8'))

    def test_persistent_relations_are_not_misclassified_as_triggers(self):
        by_name = {r['name']: r for r in self.rows}
        for name in ('共罪', '波及', '坏死', '勾魂', '血契'):
            self.assertEqual(by_name[name]['review'], '暂未发现结构违规')
            self.assertNotIn('后续事件触发/改写', by_name[name]['tags'])

    def test_truth_is_immediate_adjudication_with_persistent_duration(self):
        row = next(r for r in self.rows if r['name'] == '真理')
        self.assertEqual(row['review'], '暂未发现结构违规')
        self.assertNotIn('状态边界待裁定', row['tags'])
        self.assertIn('发动时一次性提出', row['note'])
        self.assertIn('未来发言监听', row['note'])

    def test_mirage_is_a_map_entity_quantity_with_lifecycle_behavior(self):
        row = next(r for r in self.rows if r['name'] == '蜃景')
        self.assertEqual(row['review'], '暂未发现结构违规')
        self.assertNotIn('状态边界待裁定', row['tags'])
        calc = DaoWenEngine.resolve('蜃景', 3)
        self.assertEqual(calc['map_illusions'], 3)
        world = (ROOT / 'engine/world.py').read_text(encoding='utf-8')
        for method in ('def _move_mirage_illusions', 'def _dispel_illusions_at',
                       'def _clear_illusions_for_owner'):
            self.assertIn(method, world)

    def test_shelter_is_a_pure_count_based_protection(self):
        by_name = {r['name']: r for r in self.rows}
        # 2026-12-02 用户裁定改为「免疫被敌方选中的下X次效果」：新定义尚未经人工按统一定义复核，
        # 清单只能如实标「待按统一定义复核」，不得自动标合规。
        self.assertEqual(by_name['庇护']['review'], '待按统一定义复核')
        calc = DaoWenEngine.resolve('庇护', 3)
        self.assertEqual(calc['shelter_charges'], 3)
        self.assertNotIn('duration', calc)

    def test_parry_is_a_bihu_derived_daowen(self):
        """2026-12-06 用户裁定：【招架】改为【庇护】的衍生道纹，清单与注册表都收它。

        它不再是"人人可用的通用规则"，也不同时按通用规则存在——只保留衍生道纹一条事实源。
        """
        self.assertIn('招架', {r['name'] for r in self.rows})
        self.assertIn('招架', DaoWenEngine._registry)
        from engine import derivatives as derivative_rules
        spec = next(s for s in derivative_rules.DERIVATIVE_SPECS if s.name == '招架')
        self.assertEqual(spec.parent, '庇护')
        rules = (ROOT / '规则正文.md').read_text(encoding='utf-8')
        self.assertIn('招架X（【庇护】的衍生道纹，对任意伤害生效', rules)
        self.assertNotIn('招架（回合外，不占出手，仅对攻击）', rules)

    def test_retired_kuizeng_is_only_an_archived_design(self):
        self.assertNotIn('馈赠', {r['name'] for r in self.rows})
        dungeon = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertNotRegex(dungeon, r'馈赠(?:X|\d+)')
        self.assertIn('永夜庭·四面体一：反转 血契X⇄索取X、共罪X⇄怜悯X', dungeon)
        scraps = (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8')
        self.assertIn('| A09 | 馈赠、受击次数供法力', scraps)
        self.assertIn('使目标受击时获得X点法力，持续∞', scraps)

    def test_round_blocking_is_implemented_sea_reversal(self):
        sea = (ROOT / '副本/沉沦海.md').read_text(encoding='utf-8')
        night = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertIn('沉沦海·四面体二：反转 大梦X⇄沉溺X、冰冻X⇄涌潮X', sea)
        self.assertIn('8.沉溺X（四面体二）：支付：法力10X。', sea)
        self.assertIn('使[目标]无法经历X个回合。', sea)
        self.assertIn('中断该次回合，并使剩余阻断次数-1', sea)
        self.assertIn('普通回合与大梦产生的额外回合均适用', sea)
        self.assertNotIn('沉溺尚未接入', sea)
        self.assertNotIn('沉溺，支付待定', sea)
        # 【长夜】道纹正式删除（不再保留待重做名额）。
        self.assertNotIn('长夜', night)
        self.assertNotIn('长夜', {r['name'] for r in self.rows})
        row = next(r for r in self.rows if r['name'] == '沉溺')
        self.assertTrue(row['runtime'])
        self.assertEqual(row['review'], '暂未发现结构违规')
        pending = json.loads(AUDIT.read_text(encoding='utf-8'))['pending_designs']
        self.assertNotIn('沉溺', {design['name'] for design in pending})

    def test_undying_draft_uses_cooldown_and_life_floor(self):
        dungeon = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertIn('3.不死X：支付：冷却X。使[目标]的生命无法降至1以下，持续X。', dungeon)
        self.assertNotIn('3.不死X：支付：法力10X', dungeon)
        self.assertNotIn('当前生命为0及以下时不触发[命零]', dungeon)
        row = next(r for r in self.rows if r['name'] == '不死')
        self.assertTrue(row['runtime'])
        self.assertEqual(row['review'], '暂未发现结构违规')

    def test_eternal_life_swap_has_no_healing_exemption(self):
        # 互换效果归【逆血】（血限5X），【永生】改新定义
        # （冷却X，受到的伤害改为回复等量生命），二者均已转正接入运行时。
        dungeon = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertIn('6.逆血X：支付：血限5X。使［目标］的当前生命与已损生命互换（最低保留1点生命），持续X。', dungeon)
        self.assertIn('生命增加视为回复，生命减少视为失血', dungeon)
        self.assertNotIn('［回终］［回复］你的所有已损生命', dungeon)
        self.assertIn('恢复至本次互换发生前记录的当前生命', dungeon)
        self.assertIn('而不是按届时数值再次互换', dungeon)
        self.assertIn('不回退期间的累计回复量、失血记录或已支付代价', dungeon)
        self.assertIn('7.永生X：支付：冷却X。使［目标］受到的伤害改为回复等量生命，持续X。', dungeon)
        row = next(r for r in self.rows if r['name'] == '永生')
        self.assertTrue(row['runtime'])
        self.assertNotEqual(row['review'], '语义待定')

    def test_pact_names_do_not_reuse_the_wrong_mechanism(self):
        from engine.gamedata import UNIMPLEMENTED_DAOWEN, UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN
        DaoWenEngine.register_all()
        self.assertIn('共罪', DaoWenEngine._registry)
        self.assertIn('血契', DaoWenEngine._registry)
        self.assertNotIn('血契', UNIMPLEMENTED_DAOWEN)
        self.assertEqual(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN['血契'], '永夜庭')
        calc = DaoWenEngine.resolve('共罪', 2)
        self.assertEqual(calc['dao_wen'], '共罪')
        self.assertNotIn('mark_targets', calc)
        # 生命5X／X个非自身目标／持续∞。
        self.assertEqual(calc['cost_type'], '生命')
        self.assertEqual(calc['cost'], 10)
        self.assertEqual(calc['cost_hp'], 10)
        self.assertEqual(calc['duration'], -1)
        pact = DaoWenEngine.resolve('血契', 2)
        self.assertEqual(pact['blood_pact_multiplier'], 2)
        self.assertEqual(pact['cost'], 2)
        dungeon = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertIn('2.共罪X', dungeon)
        self.assertIn('支付：生命5X', dungeon)
        self.assertIn('1.血契X：支付：法力X。你支付资源时，[目标]额外支付X倍同种名义资源，持续X。', dungeon)
        self.assertNotIn('使[目标]替你支付代价', dungeon)
        self.assertIn('获得道纹[共罪]', dungeon)
        by_name = {r['name']: r for r in self.rows}
        self.assertTrue(by_name['共罪']['runtime'])
        self.assertTrue(by_name['血契']['runtime'])

    def test_retired_life_loss_daowen_does_not_delete_life_loss_rules(self):
        self.assertNotIn('失血', {r['name'] for r in self.rows})
        dungeon = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertNotRegex(dungeon, r'失血(?:X|\d)')
        # 2026-10-31：共罪回到永夜庭主环，血契改为环外（不占主环格）。
        self.assertIn('转换 血契X⇄共罪X、索取X⇄怜悯X', dungeon)
        self.assertIn('生命减少视为失血', dungeon)
        scraps = (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8')
        self.assertIn('| A10 | 失血道纹、伤害来源自反噬', scraps)
        self.assertIn('法力3X，使目标每次造成伤害时失去等量生命，持续X', scraps)

    def test_hunger_moved_to_twisted_city_and_implemented(self):
        """2026-11-02：饥饿由永夜庭移入扭曲都市、代价改法力2X，并接入运行时。"""
        dungeon = (ROOT / '副本/扭曲都市.md').read_text(encoding='utf-8')
        self.assertIn('6.饥饿X（2026-11-02 由永夜庭移入并改价）：支付：法力2X。', dungeon)
        night = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertNotIn('饥饿X：支付', night)
        row = next(r for r in self.rows if r['name'] == '饥饿')
        self.assertTrue(row['runtime'])
        self.assertIn('后生效覆盖先生效', row['note'])

    def test_opposing_effects_follow_latest_effect_rule(self):
        rules = (ROOT / '规则正文.md').read_text(encoding='utf-8')
        for phrase in ('相反效果覆盖：', '后生效者覆盖先生效者',
                       '不按X大小、来源资源类型或是否为∞赋予额外优先级',
                       '先增殖后饥饿，饥饿覆盖增殖的无限血限',
                       '先饥饿后增殖，增殖覆盖饥饿的血限限制'):
            self.assertIn(phrase, rules)
        # 是规则文本护栏，不是相反状态覆盖运行时已实现的证明。

    def test_infection_replaces_daowen_and_library_restores_original(self):
        dungeon = (ROOT / '副本/荒疫古城.md').read_text(encoding='utf-8')
        # 感染转正（支付异变2X），荒疫满 8 纹。
        self.assertIn('1.感染X：支付：异变2X。使［目标］的X种道纹变为【感染】，持续∞。', dungeon)
        self.assertIn('后续感染仍须主动发动并支付代价，不会自动传播', dungeon)
        self.assertIn('2.辨认一龛：血限10。选择自身一种被【感染】替换的道纹，使其恢复为被感染前的原版道纹。', dungeon)
        self.assertNotIn('选择自身一种【尘封】', dungeon)
        self.assertNotIn('支付：法力3X。使[目标]获得X层【异变】', dungeon)
        self.assertIn('4.唯一X：支付：法力5X。使[目标]无法使用用过的道纹，持续X。', dungeon)
        self.assertNotIn('5.尘封X：', dungeon)
        self.assertNotRegex(dungeon, r'，尘封[，）]')
        by_name = {r['name']: r for r in self.rows}
        self.assertNotIn('尘封', by_name)
        self.assertTrue(by_name['唯一']['runtime'])
        row = by_name['感染']
        self.assertTrue(row['runtime'])
        self.assertIn('| A11 | 感染旧效、主动赋予异变',
                      (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8'))

    def test_excavation_is_retained_as_transformation_rule(self):
        dungeon = (ROOT / '副本/荒疫古城.md').read_text(encoding='utf-8')
        self.assertIn('3.出土X：支付：生命10X。自身接下来X次道纹变化保留原道纹。', dungeon)
        row = next(r for r in self.rows if r['name'] == '出土')
        self.assertEqual(row['review'], '暂未发现结构违规')
        self.assertTrue(row['runtime'])

    def test_tampering_retains_target_selection_rule(self):
        """2026-11-02：篡改移入通用正文，荒疫古城不再写它。"""
        dungeon = (ROOT / '副本/荒疫古城.md').read_text(encoding='utf-8')
        self.assertNotIn('篡改X：支付', dungeon)
        rules = (ROOT / '规则正文.md').read_text(encoding='utf-8')
        self.assertIn('篡改X（2026-11-02 由荒疫古城移入通用；2026-11-07 与【封印】互换、2026-11-08 再次调换，关系见通用四面体四）：'
                      '支付：生命3X。使[目标]接下来X次发动道纹时的目标由你选择。', rules)
        self.assertIn('**通用·四面体四**：反转 必中⇄飞行、压迫⇄篡改', rules)
        row = next(r for r in self.rows if r['name'] == '篡改')
        self.assertEqual(row['review'], '暂未发现结构违规')
        self.assertTrue(row['runtime'])
        self.assertIn('合法目标范围', row['note'])

    def test_catalysis_is_retained_without_rewriting_its_effect(self):
        dungeon = (ROOT / '副本/荒疫古城.md').read_text(encoding='utf-8')
        self.assertIn('5.催化X：支付：冷却2X。使自身或[目标]X种处于【冷却】状态的道纹立即发动一次。', dungeon)
        row = next(r for r in self.rows if r['name'] == '催化')
        self.assertEqual(row['review'], '暂未发现结构违规')
        self.assertTrue(row['runtime'])

    def test_origin_has_one_random_target_borrowing_definition(self):
        # 【原初】转正接入运行时（异变5X/借用/持续∞）。
        definition = '原初X：支付：异变5X。借用[目标]身上自身未拥有的随机X种道纹，持续∞。'
        sea = (ROOT / '副本/荒疫古城.md').read_text(encoding='utf-8')
        book = (ROOT / '死者之书.md').read_text(encoding='utf-8')
        self.assertIn('7.原初X：支付：异变5X。借用［目标］身上自身未拥有的随机X种道纹，持续∞。', sea)
        self.assertIn(definition, book)
        self.assertNotIn('原初X：支付：异变25X', sea)
        self.assertNotIn('其数值固定为本次X', book)
        row = next(r for r in self.rows if r['name'] == '原初')
        self.assertTrue(row['runtime'])
        self.assertNotIn('统一定义未接入', row['tags'])

    def test_retired_attack_prediction_control_is_archived(self):
        self.assertNotIn('料敌', {r['name'] for r in self.rows})
        dungeon = (ROOT / '副本/巴别塔.md').read_text(encoding='utf-8')
        self.assertNotRegex(dungeon, r'料敌(?:X|\d)')
        self.assertIn('独断X⇄（转换）？？⇄（反转）？？', dungeon)
        self.assertIn('| A12 | 料敌、预测攻击后施加禁攻',
                      (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8'))

    def test_retired_dodge_prediction_control_is_archived(self):
        self.assertNotIn('看破', {r['name'] for r in self.rows})
        dungeon = (ROOT / '副本/巴别塔.md').read_text(encoding='utf-8')
        self.assertNotRegex(dungeon, r'看破(?:X|\d)')
        self.assertIn('独断X⇄（转换）？？⇄（反转）？？⇄（转换）？？', dungeon)
        self.assertIn('| A13 | 看破、预测闪避后追加禁闪',
                      (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8'))

    def test_retired_target_prediction_control_is_archived(self):
        self.assertNotIn('攻心', {r['name'] for r in self.rows})
        dungeon = (ROOT / '副本/巴别塔.md').read_text(encoding='utf-8')
        self.assertNotRegex(dungeon, r'攻心(?:X|\d)')
        self.assertIn('？？⇄（转换）？？⇄（曲解）读心X', dungeon)
        self.assertIn('| A14 | 攻心、预测后接管一次行动目标',
                      (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8'))

    def test_retired_end_round_lifesteal_is_archived(self):
        self.assertNotIn('嗜血', {r['name'] for r in self.rows})
        dungeon = (ROOT / '副本/永夜庭.md').read_text(encoding='utf-8')
        self.assertNotRegex(dungeon, r'嗜血(?:X|\d)')
        self.assertNotIn('？？', dungeon.split('道纹定义：')[0].replace(
            '原「？？」占位撤销', ''))
        self.assertIn('| A15 | 嗜血原回终草案、延迟伤害兑换回复',
                      (ROOT / '内部/废稿汇总.md').read_text(encoding='utf-8'))

    def test_split_index_tracks_implemented_creation_rule(self):
        index = (ROOT / '全道纹索引.md').read_text(encoding='utf-8')
        entry = index.split('### 分裂\n', 1)[1].split('### ', 1)[0]
        self.assertIn('支付：生命3X', entry)
        self.assertIn('创造X个1/1/1的造物', entry)
        self.assertIn('每次发动创造X个独立造物', entry)
        self.assertIn('1血限/当前生命、1速限/当前速度、1法限/当前法力', entry)
        self.assertIn('与所有角色共用基础1次出手及通用修正', entry)
        self.assertIn('不另设专用上限', entry)
        self.assertNotIn('每回合最多出手1次', entry)
        self.assertIn('[战终]消散', entry)
        self.assertNotIn('尚未实现', entry)
        row = next(r for r in self.rows if r['name'] == '分裂')
        self.assertTrue(row['runtime'])
        self.assertEqual(row['review'], '暂未发现结构违规')

    def test_diaoling_is_reviewed_runtime_graveyard_daowen(self):
        dungeon = (ROOT / '副本/乱葬岗.md').read_text(encoding='utf-8')
        index = (ROOT / '全道纹索引.md').read_text(encoding='utf-8')
        self.assertIn('3.凋零X：支付：法力10X。', dungeon)
        self.assertIn('除[目标]外，当前生命≤X的角色立即死亡。', dungeon)
        self.assertIn('一次性瞬发效果，只在施放当次按场上快照判定', dungeon)
        self.assertIn('施法者并非目标时同样参与判定', dungeon)
        entry = index.split('### 凋零\n', 1)[1].split('### ', 1)[0]
        self.assertIn('支付：法力10X', entry)
        self.assertIn('除[目标]外，当前生命≤X的角色立即死亡。', entry)
        self.assertNotIn('持续∞', entry)
        self.assertIn('[目标]：需显式选定', entry)
        self.assertNotIn('仅自身', entry)
        row = next(r for r in self.rows if r['name'] == '凋零')
        self.assertTrue(row['runtime'])
        self.assertEqual(row['review'], '暂未发现结构违规')
        self.assertNotIn('内嵌触发', row['tags'])

    def test_rule_boundary_and_examples_remain_explicit(self):
        rules = (ROOT / '规则正文.md').read_text(encoding='utf-8')
        # 正文只留玩法边界与例子；判定指引（按语义判定、疑义处理）搬到《教案-涌现案例.md》附二。
        for phrase in ('允许：持续规则', '不允许：内嵌触发', '坏死禁止回复', '锈蚀禁止使用消耗品',
                       '共罪分担代价', '波及平分道纹效果',
                       '回终回复生命', '受击后获得法力', '状态结束时再生效'):
            self.assertIn(phrase, rules)
        self.assertNotIn('在事件发生时改写结算的效果，不符合道纹定义', rules)
        self.assertNotIn('按规则语义而非写法判定', rules, '判定指引不该再写在正文里')
        lesson = (ROOT / '教案-涌现案例.md').read_text(encoding='utf-8')
        for phrase in ('按结算语义判定，不按写法判定', '判不清就标待定'):
            self.assertIn(phrase, lesson)
        # 文本护栏只防止已裁定边界漂移，不是任意效果的自动语义判定器。


if __name__ == '__main__':
    unittest.main()
