"""Preserve user VOC boxes, add confirmed occlusion, and merge complete frames."""
import copy
import json
from pathlib import Path
import shutil

from build_fullframe_dataset import build, write_voc
from import_object_annotations import digest

ROOT = Path(__file__).resolve().parent


def integrate():
    package = ROOT / '图像标注_紧固标识'
    receipt_dir = ROOT / 'data/object_paint_seed_v1'
    receipt_path = receipt_dir / 'manifest.json'
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    scope = json.loads((package / 'annotation_scope.json').read_text(encoding='utf-8'))
    prior = json.loads((ROOT / 'data/object_fullframe_v2/annotations.json').read_text(encoding='utf-8'))
    config = json.loads((ROOT / 'config/object_fullframe_v1.json').read_text(encoding='utf-8'))
    config_path = ROOT / 'config/object_fullframe_paint_v1.json'
    output = ROOT / 'data/object_fullframe_v3'
    if config_path.exists() or output.exists() or (receipt_dir / 'source_xml').exists():
        raise FileExistsError('Refusing to overwrite a reviewed dataset')
    if receipt['held'] or len(receipt['accepted']) != 8:
        raise ValueError('Expected eight valid user pairs')
    if receipt['classes'][:len(prior['classes'])] != prior['classes']:
        raise ValueError('Existing class IDs changed')
    expected = {Path(row['image']).name: row for row in scope['images']}
    previous = {int(row['source_time_seconds']): row for row in prior['frames']}
    for pair in receipt['accepted']:
        source = expected[Path(pair['image']).name]
        if pair['image_sha256'] != source['sha256'] or digest(Path(pair['annotation'])) != pair['annotation_sha256']:
            raise ValueError('Source annotations/images changed since import')
        time = source['time_s']
        if time in previous and previous[time]['image_sha256'] != pair['image_sha256']:
            raise ValueError('Cannot merge boxes from different image contents')
        if any(o['class_id'] not in (13, 14) for o in pair['objects']):
            raise ValueError('This batch must contain only the two paint-tool classes')
    (receipt_dir / 'source_xml').mkdir()
    (receipt_dir / 'annotations_voc').mkdir()
    rows = {row['time']: row for row in config['frames']}
    # This new image has no earlier labels: visually reviewed the six other
    # identifiable target objects at native size. Covered coupling is not guessed.
    new_frame = {'time': 320, 'phase': '蘸漆／油箱及台面工具', 'role': 'train_candidate',
                 'status': 'reviewed', 'occluded_classes': [0, 5],
                 'note': '用户提供罐、笔框；其他六个可辨识对象由助手逐图补齐。手和罐遮住的接头不推断装配状态。',
                 'objects': [[0, [160, 164, 416, 333]], [5, [334, 138, 495, 169]],
                             [11, [301, 144, 344, 175]], [6, [202, 0, 263, 82]],
                             [8, [177, 61, 211, 106]], [7, [87, 126, 191, 183]]]}
    config['frames'].append(new_frame)
    rows[320] = new_frame
    for pair in receipt['accepted']:
        name = Path(pair['image']).name
        time = expected[name]['time_s']
        record = rows[time]
        shutil.copyfile(pair['annotation'], receipt_dir / 'source_xml' / Path(pair['annotation']).name)
        for obj in pair['objects']:
            is_pen = obj['class_id'] == 14
            is_confirmed_clear_can = not is_pen and time in (324, 338, 344)
            obj['occluded'] = is_pen or not is_confirmed_clear_can
            obj['occlusion_origin'] = 'user_confirmed' if is_pen or is_confirmed_clear_can else 'assistant_visual_review'
            obj['occlusion_reason'] = '手攥住笔杆，遮挡部分笔身' if is_pen else (
                '用户明确说明该帧油漆罐无遮挡' if is_confirmed_clear_can else '画面中手遮挡罐体')
            obj['annotation_origin'] = 'user_box'
            obj['annotation_source_xml'] = pair['annotation']
            obj['annotation_source_sha256'] = pair['annotation_sha256']
            obj['source_xml_object_index'] = obj['source_object_index']
            record['objects'].append([obj['class_id'], obj['bbox_xyxy']])
            if obj['occluded']:
                record.setdefault('occluded_classes', []).append(obj['class_id'])
            record.setdefault('object_metadata', {})[str(len(record['objects']))] = {
                key: obj[key] for key in ('annotation_origin', 'annotation_source_xml', 'annotation_source_sha256',
                                         'source_xml_object_index', 'occlusion_origin', 'occlusion_reason')}
        record['occluded_classes'] = sorted(set(record.get('occluded_classes', [])))
        normalized = dict(pair, role='reserved_diagnostic' if time == 334 else 'train_candidate',
                          status='reviewed', annotation_origin='user_box_with_confirmed_occlusion')
        write_voc(normalized, receipt_dir / 'annotations_voc' / Path(pair['annotation']).name)
        if time == 334:
            record['diagnostic_class_scope'] = list(range(14))
            record['diagnostic_note'] = '用户只标罐、未标笔；评估旧13类及罐，暂不评估笔。原图继续单独保留，不用于训练，不推断笔是否完全遮挡。'
            record['note'] = record.get('note', '') + ' 0334的笔未标注，诊断范围暂排除笔类别。'
    receipt['user_occlusion_confirmation'] = {
        'unoccluded_paint_can_times': [324, 338, 344],
        'paint_pen_occluded_by_hand': True,
        'source_tool': 'makesense_without_occluded_field',
        'note': '未设置occluded不代表无遮挡；遮挡是对象仍可辨认的训练条件，不是删除框的理由。'}
    receipt['annotation_status'] = 'accepted_with_occlusion_and_partial_scope'
    receipt['missing_pen_label_times'] = [334]
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    config['reference_manifest'] = 'data/object_paint_seed_v1/manifest.json'
    config['annotation_origin'] = 'user_paint_boxes_and_assistant_fullframe_review'
    config['user_confirmations'].append(copy.deepcopy(receipt['user_occlusion_confirmation']))
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    payload = build(config_path, output)
    report = ['# 紧固标识工具标注接收与合并', '',
              '已接收8组图片/XML、15个框：8个红色油漆罐、7个油漆笔。原图与原XML未改动；派生XML已补遮挡信息。', '',
              '- 0324、0338、0344油漆罐：无遮挡，依据用户说明。',
              '- 其余5个罐框：手部遮挡，依据逐图核对。',
              '- 7个笔框：手攥笔杆造成部分遮挡，依据用户说明。保留原框用于学习手持工具。',
              '- 0334只有罐框，未推断笔的可见状态。该图继续保留作诊断，评估范围暂排除笔。',
              '- 0320为新增原图，已人工补齐其余6个可辨识对象；其他图片合并原有零件框。', '',
              f'新版本共有{payload["counts"]["ready_train"]}张训练候选、15类、'
              f'{sum(len(e["objects"]) for e in payload["frames"] if e["role"] == "train_candidate" and e["status"] == "reviewed")}个框；3张诊断图保持隔离。', '',
              '[查看合并后的全部标注](../object_fullframe_v3/标注复核.html) · [合并数据说明](../object_fullframe_v3/README.md)', '',
              '这批只完成接收、复核和数据准备，未启动15类模型训练。遮挡标记用于记录样本条件；YOLO检测训练实际使用类别和框坐标，遮挡不会作为独立输入。蘸漆次数和三个位置标记仍需连续视频动作证据。', '']
    (receipt_dir / 'report.md').write_text('\n'.join(report), encoding='utf-8')
    with (output / 'README.md').open('a', encoding='utf-8') as handle:
        handle.write('\n## 油漆工具补充来源\n\n' + '\n'.join(report[2:]) + '\n')
    print(json.dumps({'receipt_boxes': 15, 'train_images': payload['counts']['ready_train'],
                      'classes': len(payload['classes']), 'new_model_trained': False}))


if __name__ == '__main__':
    integrate()
