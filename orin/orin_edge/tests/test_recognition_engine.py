"""按工艺驱动的识别：配置校验、逐帧条件与成段结果（合成检测框，不代表检测精度）。

工艺与绑定从 config/pushed/published 读；帧由测试自己拼检测框、握点与笔头关键点，不跑模型。
边界：只验证识别配置的校验与识别结果结构，真实录像上的准确率在 PC 工程端做回归。
"""
import copy
import unittest

import edge.tools.config
from edge.recognition.engine import frame_state, recognition_errors, recognition_fingerprint, recognize
from edge.recognition.primitives import Frame

RECIPE = edge.tools.config.load('recipes', 'oil-tank')
BINDING = edge.tools.config.load('bindings', 'oil-tank-station40-reference')


def checks(recipe):
    """把工艺各卡片下的检查项按 id 建索引。"""
    return {c['id']: c for card in recipe['cards'] for c in card['checks']}


def box(name, bbox, conf=.9):
    """合成一个检测框（类别名 + 框 + 置信度）。"""
    return {'class_name': name, 'confidence': conf, 'bbox_xyxy': bbox}


def frame(t, parts=(), heads=(), grips=(), pen=False):
    """合成一帧：检测框、扳手头、握点与笔头关键点都由调用方给。"""
    keypoints = {} if pen is False else {'penKeypoints': pen}
    return Frame(t, {'parts': list(parts), 'wrenchHeads': list(heads)}, list(grips), keypoints, BINDING['objects'])


class ValidationTests(unittest.TestCase):
    """工艺识别配置的校验：对象映射、模型词表、参数、互斥组与验收指纹。"""

    def test_shipped_recipe_and_binding_are_valid(self):
        """验证发版的工艺与绑定没有校验错误，只对必须逐个覆盖的工步给警告（哪些工步由已发布工艺决定）。"""
        errors, warnings = recognition_errors(RECIPE, BINDING)
        self.assertEqual(errors, [])
        # 两个接头都要覆盖，不能只凭"其中一个接头"的证据填满：这一点在配置阶段就提示出来。
        self.assertEqual(sorted(w.split('：')[0] for w in warnings), ['install-couplings', 'install-nuts', 'tighten-couplings'])

    def test_unknown_and_unbound_objects(self):
        """验证引用未声明的对象、或绑定里没映射该对象时，各给出对应错误。"""
        recipe = copy.deepcopy(RECIPE)
        checks(recipe)['wet-pad']['recognition']['frame'] = [{'held': {'allOf': ['ghost']}}]
        errors, _ = recognition_errors(recipe, BINDING)
        self.assertIn('wet-pad 引用的对象 ghost 未在工艺 objects 中声明', errors)
        binding = copy.deepcopy(BINDING)
        del binding['objects']['airGun']
        errors, _ = recognition_errors(RECIPE, binding)
        self.assertIn('air-mount 引用的对象 airGun 未在工位绑定中映射到检测类别', errors)

    def test_model_vocabulary_is_checked_when_given(self):
        """验证给了模型类别表时，工艺里用到的类别不在表内会报错。"""
        errors, _ = recognition_errors(RECIPE, BINDING, model_classes={'parts': ['tank'], 'wrenchHeads': [
            'wrench_head_coupling', 'wrench_head_indicator']})
        self.assertTrue(any('torque_wrench' in e and 'parts' in e for e in errors))

    def test_parameter_and_group_errors(self):
        """验证区域参数越界、去抖帧数为 0、互斥组未声明与组内条件重复都会报错。"""
        recipe = copy.deepcopy(RECIPE)
        c = checks(recipe)
        c['dip']['recognition']['frame'][0]['inRegion']['region']['rimMargin'] = .9
        c['wet-pad']['recognition']['debounceFrames'] = 0
        c['mark-couplings']['recognition']['frame'] = copy.deepcopy(c['mark-indicator']['recognition']['frame'])
        del recipe['recognitionGroups']['tighten']
        errors, _ = recognition_errors(recipe, BINDING)
        self.assertIn('dip 的区域设置无效（part 为 box／upperHalf，rimMargin 在 0～0.5）', errors)
        self.assertIn('wet-pad 的去抖帧数必须为正整数', errors)
        self.assertIn('互斥组 tighten 未在 recognitionGroups 中声明冲突处理', errors)
        self.assertIn('互斥组 mark 中有逐帧条件完全相同的检查项，无法区分', errors)

    def test_empty_object_lists_are_errors(self):
        """验证 held／contact 条件里的对象列表为空时报错（空列表无法表达任何意思）。"""
        recipe = copy.deepcopy(RECIPE)
        checks(recipe)['wet-pad']['recognition']['frame'] = [{'held': {'anyOf': []}}]
        checks(recipe)['tighten-indicator']['recognition']['frame'][1] = {'contact': {'from': ['indicatorHead'], 'to': []}}
        errors, _ = recognition_errors(recipe, BINDING)
        self.assertIn('wet-pad 的 held 条件需要至少选一个对象', errors)
        self.assertIn('tighten-indicator 的 contact 条件需要至少选一个对象', errors)

    def test_tip_needs_keypoint_model_and_contact_target_needs_identity(self):
        """验证用笔头点必须有绑定的关键点模型；按接触解析目标必须有身份规则。"""
        binding = copy.deepcopy(BINDING)
        del binding['objects']['pen']['keypoints']
        del binding['identity']['coupling']
        errors, _ = recognition_errors(RECIPE, binding)
        self.assertIn('dip 使用笔头点，但对象 pen 没有绑定关键点模型', errors)
        self.assertIn('mark-couplings 按接触解析目标，但被接触的对象没有身份规则', errors)

    def test_accepted_level_needs_matching_fingerprint(self):
        """验证标为已验收要有与当前识别配置及模型指纹一致的验收记录：补齐后通过，换模型指纹又报错。"""
        recipe = copy.deepcopy(RECIPE)
        dip = checks(recipe)['dip']
        dip['recognition']['evidenceLevel'] = 'accepted'
        errors, _ = recognition_errors(recipe, BINDING)
        self.assertIn('dip 标为已验收，但验收记录与当前识别配置或模型指纹不一致', errors)
        dip['recognition']['acceptance'] = {'fingerprint': recognition_fingerprint(dip, BINDING)}
        self.assertEqual(recognition_errors(recipe, BINDING)[0], [])
        binding = copy.deepcopy(BINDING)
        binding['models']['penKeypoints']['sha256'] = 'retrained'
        self.assertIn('dip 标为已验收，但验收记录与当前识别配置或模型指纹不一致', recognition_errors(recipe, binding)[0])


class RecognizeTests(unittest.TestCase):
    """逐帧条件的求值与成段结果：互斥组、蘸漆计数、时序选项与遮挡保持。"""

    def test_conditions_are_an_ordered_and(self):
        """验证逐帧条件按顺序短路：没握住直接 False（还没比对接触），缺数据时给 None。"""
        rec = checks(RECIPE)['tighten-indicator']['recognition']
        head = box('wrench_head_indicator', [180, 130, 210, 160])
        wrench = box('torque_wrench', [100, 100, 200, 140])
        on = [wrench, box('level_indicator', [200, 150, 240, 200])]
        self.assertEqual(frame_state(rec, frame(0, on, [head], [(150, 120)]), .05, .5, {})[0], True)
        # 没握住这一点先判定，根本不看有没有接触。
        self.assertEqual(frame_state(rec, frame(0, on, [head], [(500, 500)]), .05, .5, {})[0], False)
        self.assertIsNone(frame_state(rec, frame(0, on, [head]), .05, .5, {})[0])

    def tighten_frames(self, contact_coupling, contact_indicator):
        """合成一串紧固帧：第 2~4 帧两个目标同时被接触，接触宽度由参数控制。"""
        wrench = box('torque_wrench', [100, 100, 200, 140])
        frames = []
        for k in range(8):
            heads = [box('wrench_head_coupling', [180, 130, 210, 160]), box('wrench_head_indicator', [180, 130, 210, 160])]
            parts = [wrench]
            if 2 <= k < 5:
                parts += [box('nut', [200, 150, 200 + contact_coupling, 200], .8),
                          box('level_indicator', [200, 150, 200 + contact_indicator, 200])]
            else:
                parts += [box('nut', [400, 400, 420, 420]), box('level_indicator', [400, 400, 420, 420])]
            frames.append(frame(k / 10, parts, heads, [(150, 120)]))
        return frames

    def test_exclusive_group_keeps_larger_contact(self):
        """验证互斥组只保留接触面积更大的那一项，且候选证据标为不可信。"""
        observations, _ = recognize(self.tighten_frames(30, 5), RECIPE, BINDING)
        self.assertEqual([o['check'] for o in observations], ['tighten-couplings'])
        o = observations[0]
        self.assertEqual((o['start_s'], o['completed'], o['target'], o['targetOptions'], o['trusted']),
                         (0.2, True, None, ['coupling_A', 'coupling_B'], False))
        observations, _ = recognize(self.tighten_frames(5, 30), RECIPE, BINDING)
        self.assertEqual([(o['check'], o['target']) for o in observations], [('tighten-indicator', 'indicator')])

    def test_dip_counts_units_and_marks_never_complete(self):
        """验证蘸漆按片段累计次数、开发期信任级别生效，而标记类动作不会被判为完成。"""
        can = box('red_paint_can', [100, 100, 200, 200])
        indicator = box('level_indicator', [10, 300, 40, 330])
        near, far = box('coupling_with_plug_and_nut', [30, 250, 60, 280]), box('coupling_with_plug_and_nut', [400, 250, 430, 280])
        hidden = {'cls': 1, 'box_conf': .9, 'tip': [150, 120, .9]}
        outside = {**hidden, 'cls': 0, 'tip': [300, 50, .9]}
        pen_out, pen_on_b = box('paint_pen', [300, 40, 320, 90]), box('paint_pen', [395, 240, 410, 260])
        plan = 'ooiiooiioo' + 'oommmmoo'
        frames = []
        for k, c in enumerate(plan):
            pen_box = pen_on_b if c == 'm' else pen_out
            frames.append(frame(k / 10, [can, indicator, near, far, pen_box], pen=hidden if c == 'i' else outside))
        observations, _ = recognize(frames, RECIPE, BINDING, development_trust=['dip'])
        dips = [o for o in observations if o['check'] == 'dip']
        self.assertEqual([(o['units'], o['completed'], o['target'], o['trusted'], o['status']) for o in dips],
                         [(1, True, 'paint_can', True, 'development'), (2, True, 'paint_can', True, 'development')])
        mark = next(o for o in observations if o['check'] == 'mark-couplings')
        self.assertEqual((mark['target'], mark['completed'], mark['trusted']), ('coupling_B', None, False))

    def test_timing_options_are_validated_and_change_nothing_when_unset(self):
        """验证时序选项的取值校验；离开帧数等于入场去抖时结果与不填一致（即老行为）。"""
        recipe = copy.deepcopy(RECIPE)
        c = checks(recipe)
        c['wet-pad']['recognition'].update(exitDebounceFrames=0, voteFrames=4, holdOccludedFrames=-1)
        errors, _ = recognition_errors(recipe, BINDING)
        for message in ('wet-pad 的离开帧数必须为正整数或不填', 'wet-pad 的投票帧数必须为不小于 3 的奇数或不填',
                        'wet-pad 的被挡保持帧数必须为非负整数或不填'):
            self.assertIn(message, errors)
        frames = self.tighten_frames(30, 5)
        base, _ = recognize(frames, RECIPE, BINDING)
        same = copy.deepcopy(RECIPE)
        checks(same)['tighten-couplings']['recognition']['exitDebounceFrames'] = BINDING['recognitionDefaults']['debounceFrames']
        self.assertEqual(recognize(frames, same, BINDING)[0], base, 'exit debounce equal to the entry one is the old behaviour')

    def test_a_hidden_seal_is_held_while_a_hand_covers_it(self):
        """验证手挡住目标时：默认按 maxUnknownFrames 断开成两次，开了 holdOccludedFrames 才连成一次动作。"""
        seal, pad = box('tank_o_ring', [100, 100, 140, 140]), box('cleaning_pad', [400, 400, 440, 440])
        grip = [(120, 120)]
        plan = 'ss' + 'iiiii' + 'hhhh' + 'iii' + 'ss'   # s：印章在台面上；i：被握着；h：手挡住该位置，检测不到印章
        frames = [frame(k / 10, [pad] + ([] if c == 'h' else [seal]), grips=grip if c in 'ih' else [(600, 600)])
                  for k, c in enumerate(plan)]
        install = lambda recipe: [o for o in recognize(frames, recipe, BINDING)[0] if o['check'] == 'install-seal']  # noqa: E731
        self.assertEqual(len(install(RECIPE)), 1, 'unknown frames neither enter nor leave')
        cut = copy.deepcopy(RECIPE)
        checks(cut)['install-seal']['recognition']['maxUnknownFrames'] = 2
        self.assertEqual(len(install(cut)), 2, 'a hand over the seal for 4 frames splits the action')
        held = copy.deepcopy(cut)
        checks(held)['install-seal']['recognition']['holdOccludedFrames'] = 5
        [whole] = install(held)
        self.assertEqual((whole['start_s'], whole['completed']), (0.2, True), 'held through the hidden frames: one action')

    def test_pen_touching_two_targets_is_unknown(self):
        """验证笔同时碰到两个目标时，两个检查项当帧都无法定论（都是 None）。"""
        indicator, near = box('level_indicator', [35, 270, 60, 300]), box('coupling_with_plug_and_nut', [30, 250, 60, 280])
        both = frame(0, [indicator, near, box('paint_pen', [35, 260, 50, 290])])
        observations, trace = recognize([both], RECIPE, BINDING)
        self.assertEqual((trace['states']['mark-couplings'][0], trace['states']['mark-indicator'][0]), (None, None))



class ResultAndSequenceTests(unittest.TestCase):
    """结果落点（completionAt）、成段合并与最短持续，以及标准顺序对齐。"""

    def test_a_part_gone_from_the_table_completes_when_it_left(self):
        """验证按"物体消失"判定时：两帧空档短于去抖，完成时刻取持续离开那一段的起点。"""
        recipe = copy.deepcopy(RECIPE)
        checks(recipe)['install-seal']['recognition'] = {
            'frame': [{'notSeen': {'objects': ['seal']}}], 'debounceFrames': 5, 'completionAt': 'start',
            'evidenceLevel': 'candidate'}
        seal = box('tank_o_ring', [100, 100, 140, 140])
        plan = 'sssss' + 'gg' + 's' + 'gggggggggg'   # s：印章在台面上；g：印章不见了
        frames = [frame(k / 10, [seal] if c == 's' else []) for k, c in enumerate(plan)]
        [done] = [o for o in recognize(frames, recipe, BINDING)[0] if o['check'] == 'install-seal']
        self.assertEqual((done['start_s'], done['end_s'], done['completed'], done['evidence_s']), (0.8, 0.9, True, 1.0),
                         'a two-frame gap is shorter than the debounce; the completion is the onset of the lasting one')

    def test_merge_gap_and_minimum_duration(self):
        """验证不设参数时各段分开，设了合并间隔与最短持续后并成一段；非法取值在校验时报错。"""
        recipe = copy.deepcopy(RECIPE)
        rec = {'frame': [{'seen': {'objects': ['alcoholBottle']}}], 'debounceFrames': 1, 'evidenceLevel': 'candidate'}
        checks(recipe)['wet-pad']['recognition'] = rec
        bottle = box('alcohol_bottle', [10, 10, 30, 60])
        plan = 'o' + 'bbbbb' + 'oo' + 'bbbbb' + 'oooooo' + 'b' + 'oo'
        frames = [frame(k / 10, [bottle] if c == 'b' else []) for k, c in enumerate(plan)]
        spans = lambda: [(o['start_s'], o['end_s']) for o in recognize(frames, recipe, BINDING)[0]  # noqa: E731
                         if o['check'] == 'wet-pad']
        self.assertEqual(spans(), [(0.1, 0.6), (0.8, 1.3), (1.9, 2.0)])
        rec.update(mergeGapS=0.2, minRunS=0.5)
        self.assertEqual(spans(), [(0.1, 1.3)])
        rec.update(mergeGapS=-1, minRunS=True, completionAt='later')
        errors, _ = recognition_errors(recipe, BINDING)
        for message in ('wet-pad 的合并间隔须在 0～60 秒', 'wet-pad 的最短持续须在 0～60 秒',
                        'wet-pad 的 completionAt 须为 end 或 start'):
            self.assertIn(message, errors)

    def dip_frames(self):
        """合成一串蘸漆帧：先蘸两次（笔尖离开罐口时算一次），再去碰一次接头 B。"""
        can, indicator = box('red_paint_can', [100, 100, 200, 200]), box('level_indicator', [10, 300, 40, 330])
        near, far = box('coupling_with_plug_and_nut', [30, 250, 60, 280]), box('coupling_with_plug_and_nut', [400, 250, 430, 280])
        hidden = {'cls': 1, 'box_conf': .9, 'tip': [150, 120, .9]}
        outside = {**hidden, 'cls': 0, 'tip': [300, 50, .9]}
        pen_out, pen_on_b = box('paint_pen', [300, 40, 320, 90]), box('paint_pen', [395, 240, 410, 260])
        plan = 'oo' + 'i' * 10 + 'oo' + 'i' * 20 + 'oo' + 'm' * 10 + 'oo'
        return [frame(k / 10, [can, indicator, near, far, pen_on_b if c == 'm' else pen_out],
                      pen=hidden if c == 'i' else outside) for k, c in enumerate(plan)]

    def test_completions_outside_the_standard_sequence_become_hints(self):
        """验证设了标准顺序后，多出来的那次蘸漆变成提示而不是观察，符合顺序的观察不受影响。"""
        frames = self.dip_frames()
        plain, trace = recognize(frames, RECIPE, BINDING)
        self.assertEqual(trace['hints'], [])
        self.assertEqual([o['units'] for o in plain if o['check'] == 'dip'], [1, 2])
        recipe = copy.deepcopy(RECIPE)
        recipe['standardSequence'] = {'checks': ['dip', 'mark-couplings']}
        kept, trace = recognize(frames, recipe, BINDING)
        dips = [o for o in kept if o['check'] == 'dip']
        self.assertEqual([(o['start_s'], o['units']) for o in dips], [(1.4, 1)],
                         'one dip slot: the longer dip is kept and counted as the first')
        self.assertEqual([(h['check'], h['start_s'], h['completed'], h['units'], h['hint']) for h in trace['hints']],
                         [('dip', 0.2, None, None, 'outOfSequence')])
        self.assertEqual([o['id'] for o in kept if o['check'] not in ('dip',)],
                         [o['id'] for o in plain if o['check'] not in ('dip',)], 'checks fitting the order are untouched')

    def test_standard_sequence_is_validated_and_part_of_the_fingerprint(self):
        """验证标准顺序的校验（空、引用不存在的检查项、漏含工步的警告），并只影响顺序内检查项的指纹。"""
        recipe = copy.deepcopy(RECIPE)
        recipe['standardSequence'] = {'checks': []}
        self.assertIn('标准顺序至少需要一个检查项（不用时删除标准顺序）', recognition_errors(recipe, BINDING)[0])
        recipe['standardSequence'] = {'checks': ['dip', 'ghost', 'dip']}
        errors, warnings = recognition_errors(recipe, BINDING)
        self.assertIn('标准顺序中的 ghost 不是带识别配置的检查项', errors)
        self.assertTrue(any(w.startswith('标准顺序没有包含 ') and 'install-seal' in w for w in warnings))
        dip = checks(recipe)['dip']
        self.assertNotEqual(recognition_fingerprint(dip, BINDING, recipe), recognition_fingerprint(dip, BINDING))
        wet = checks(recipe)['wet-pad']
        self.assertEqual(recognition_fingerprint(wet, BINDING, recipe), recognition_fingerprint(wet, BINDING),
                         'a check outside the sequence does not depend on it')

if __name__ == '__main__':
    unittest.main()
