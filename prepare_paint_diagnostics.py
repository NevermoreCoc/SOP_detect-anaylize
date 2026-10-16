"""Freeze manually reviewed, class-scoped paint diagnostics before inference."""
import json
from pathlib import Path

from compare_detector_trials import validate_diagnostics
from train_detector_trial import sha256

ROOT = Path(__file__).resolve().parent
# Native-image boxes from manual review. No detector predictions used.
BOXES = {
    316: [(13, [213, 333, 337, 514]), (14, [252, 186, 330, 362])],
    322: [(13, [247, 305, 376, 480]), (14, [310, 168, 414, 326])],
    326: [(13, [184, 364, 314, 547]), (14, [342, 268, 427, 322])],
    328: [(13, [195, 366, 326, 533]), (14, [323, 143, 443, 321])],
    332: [(13, [247, 386, 379, 564]), (14, [343, 237, 438, 391])],
    336: [(13, [248, 402, 387, 594]), (14, [335, 324, 387, 353])],
    340: [(13, [268, 417, 402, 618]), (14, [314, 260, 362, 445])],
    342: [(13, [228, 427, 364, 617])],
}


def main():
    training_path = ROOT / 'data/object_fullframe_v3/training_ready/manifest.json'
    training = json.loads(training_path.read_text(encoding='utf-8'))
    classes = training['classes']
    entries = []
    for time, boxes in BOXES.items():
        path = ROOT / f'outputs/oil_tank_review/detail/frame_{time:07.2f}.jpg'
        objects = []
        for class_id, box in boxes:
            x1, y1, x2, y2 = box
            if not 0 <= x1 < x2 <= 544 or not 0 <= y1 < y2 <= 960:
                raise ValueError('Invalid manual diagnostic box')
            objects.append({'class_id': class_id, 'class_name': classes[class_id]['name'],
                            'source_name': classes[class_id]['display_name'], 'bbox_xyxy': box,
                            'annotation_origin': 'assistant_manual_review_before_model_inference'})
        note = '两种工具的人工框；其余类别不计分；同录像相邻时刻，不属于独立验收。'
        if time == 336:
            note += ' 笔仅短段可辨认，按可见部分画框，用于检查严重遮挡下的漏检和定位。'
        if time == 342:
            note += ' 笔运动模糊、边界不可靠，暂只评估罐；笔预测不计分。'
        entries.append({'image': str(path), 'image_sha256': sha256(path), 'source_time_seconds': time,
                        'class_scope': [13] if time == 342 else [13,14], 'objects': objects, 'note': note})
    receipt = json.loads((ROOT / 'data/object_paint_seed_v1/manifest.json').read_text(encoding='utf-8'))
    pair = next(p for p in receipt['accepted'] if Path(p['image']).stem == 'paint_0334.00')
    entries.append({'image': pair['image'], 'image_sha256': pair['image_sha256'], 'source_time_seconds': 334,
                    'class_scope': [13], 'objects': pair['objects'],
                    'note': '用户只标油漆罐；笔未标，继续排除笔的统计。原图未进入训练。'})
    diagnostic = {'classes': classes, 'images': sorted(entries, key=lambda e:e['source_time_seconds']),
                  'role': 'same_recording_class_scoped_diagnostic', 'independent_test': False,
                  'selection_note': '训练外的同录像相邻画面；人工标注后冻结，不由模型预测生成参考框，不作独立验收。',
                  'training_manifest_sha256': sha256(training_path),
                  'excluded_pen_evaluation_times': [334,342]}
    validate_diagnostics(diagnostic, training)
    path = ROOT / 'data/object_fullframe_v3/paint_diagnostics.json'
    if path.exists():
        raise FileExistsError('Refusing to change frozen diagnostics')
    path.write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'diagnostic_images':len(entries), 'paint_can_boxes':9, 'paint_pen_boxes':7,
                      'training_disjoint': True, 'independent_test':False}))


if __name__ == '__main__':
    main()
