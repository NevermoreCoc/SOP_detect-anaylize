"""Record the completed small-data experiments and their observed limitations."""
import json
from pathlib import Path

from train_detector_trial import sha256

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / 'outputs/detector_expansion_20261013'


def main():
    OUTPUT.mkdir(exist_ok=True)
    experiments = []
    for trial, comparison, description in (
            ('03', '01', '7张图片，普通扩充，60轮'),
            ('04', '02', '9张图片，追加姿态与增强，80轮'),
            ('05', '03', '9张图片，保留原图尺度并增强，80轮')):
        path = ROOT / f'outputs/detector_trial_20261013_{trial}'
        diagnostic_path = ROOT / f'outputs/detector_comparison_20261013_{comparison}'
        review = json.loads((path / 'detection_review.json').read_text(encoding='utf-8'))
        diagnostic = json.loads((diagnostic_path / 'comparison.json').read_text(encoding='utf-8'))
        experiments.append({'trial': trial, 'description': description,
                            'training_boxes': review['ground_truth_boxes'],
                            'training_matches': review['matched_training_boxes'],
                            'diagnostic_counts': {item['source_time_seconds']: item['models']['expanded']['counts']
                                                  for item in diagnostic['images']},
                            'training_report': str(path / 'report.md'),
                            'diagnostic_report': str(diagnostic_path / 'report.md'),
                            'weight_sha256': sha256(path / 'fit/weights/last.pt')})
    observations = [
        {'time_s': 234, 'finding': '03号试验权重把桌上横放的扳手误标为油箱。',
         'preview': '../oil_tank_detection_20261013_02/sheet_04.jpg'},
        {'time_s': 344, 'finding': '03号试验权重未检出画面中可见的油箱；存在头部遮挡。',
         'preview': '../oil_tank_detection_20261013_02/sheet_09.jpg'},
    ]
    summary = {'experiments': experiments, 'independent_accuracy': None,
               'production_model_selected': False,
               'review_reference_trial': '03', 'review_reference_reason':
               '作为普通扩充试验的复核参照；并不表示其整轮识别效果合格或优于所有版本。',
               'diagnostic_protocol': '同录像、针对已知问题挑选并反复用于试验比较，不能当无偏独立测试集。',
               'manual_observations': observations,
               'sop_action_model_trained': False, 'sop_completion_inferred': False}
    (OUTPUT / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 油箱零件识别：追加训练与整轮复核', '',
             '**已完成增样、3组追加训练和整轮98张抽帧检测；识别效果仍未达到工序验收条件。**', '',
             '原3张用户标注图片及27个框保持不变。新增样本由助手对照原画面逐图核对，最大版本共9张图片、47个框、13类对象，包含手持工具、倒置／截断酒精瓶和帽子背景。来源时间、图片指纹与裁剪处理均有记录。', '',
             '## 追加试验结果', '',
             '训练框匹配为训练图片回看。三张诊断原图没有进入训练，但针对已知问题选择自同一录像，并反复用于模型比较；不属于独立测试集。', '',
             '| 版本 | 数据与训练 | 训练框匹配 | 248秒竖直扳手 | 186秒边缘酒精瓶 | 334秒油箱／帽子问题 |',
             '|---|---|---:|---|---|---|']
    for experiment in experiments:
        counts = experiment['diagnostic_counts']
        wrench = '漏检' if counts[248]['extra_predictions'] == 0 else '有框，但定位未匹配'
        tank = '真实油箱匹配，帽子误检消失' if counts[334]['matched'] == 1 and counts[334]['extra_predictions'] == 0 else '定位未匹配，仍有多余框'
        lines.append(f'| [试验{experiment["trial"]}](../detector_trial_20261013_{experiment["trial"]}/report.md) | '
                     f'{experiment["description"]} | {experiment["training_matches"]}/{experiment["training_boxes"]} | '
                     f'{wrench} | 漏检 | {tank} |')
    lines += ['', '匹配条件：置信度≥0.25、同类别且框IoU≥0.5，一对一匹配。框架训练目录同时作为val回看，其指标不作为独立准确率。',
              '', '追加姿态、增强和尺度调整没有在这组诊断中带来稳定改善，05号版本还出现退步。训练图片能拟合，新增画面仍失效，说明现阶段仍需更多真实姿态和遮挡样本；单靠增加轮数不能证明可用。',
              '', '## 整轮检测图', '',
              '[打开2:30–5:45整轮98张检测画面及原始记录](../oil_tank_detection_20261013_02/report.md)。',
              '使用03号试验权重作为复核参照；各版本均未选为生产模型。检测画面包含训练来源，并非独立视频验收。', '']
    for observation in observations:
        lines.append(f'- [{observation["time_s"]}秒所在检测页]({observation["preview"]})：{observation["finding"]}')
    lines += ['', '逐帧记录保留原视频时间、帧编号、类别、分数和框；没有把预测框数换算成安装件数或完成次数。',
              '', '## 当前项目状态', '',
              '工序前置关系、可换序、重复操作和全部必做项完成的检查逻辑已实现。零件检测仍是试验阶段；实际工步动作LSTM尚未训练，当前不能自动确认绕行两圈、三个紧固位置、清洁完整性或整轮完成。',
              '下一阶段需要把工具及安装后状态的真实样本做得更充分，同时核对连续视频中的工步起止区间，再训练动作识别并与这些流程规则连接。', '',
              '## 可追溯文件', '',
              '- [新增样本及人工标注预览](../../data/object_expanded_v2/README.md)。',
              '- [普通扩充对比](../detector_comparison_20261013_01/report.md)、[姿态增强对比](../detector_comparison_20261013_02/report.md)、[尺度调整对比](../detector_comparison_20261013_03/report.md)。',
              '- [试验与人工复核记录](summary.json)。', '']
    (OUTPUT / 'report.md').write_text('\n'.join(lines), encoding='utf-8')


if __name__ == '__main__':
    main()
