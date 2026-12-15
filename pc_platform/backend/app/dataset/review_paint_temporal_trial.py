"""Compare a frozen step-6 prototype with its same-video manual reference."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

from app.analysis.sop_analysis import read_events
from app.training.train_detector_trial import sha256

ROOT=Path(__file__).resolve().parent.parent.parent
NAMES={0:'准备',11:'接头标记',12:'指示器标记',14:'蘸漆',None:'待复核'}
EPISODE_NAMES={'dip_1':'首次蘸漆','mark_A':'接头A标记','dip_2':'第二次蘸漆',
               'mark_indicator':'指示器标记','dip_3':'第三次蘸漆','mark_B':'接头B标记'}


def validate_join(rows,predictions):
    """Join by original frame identity; reject time-only or out-of-order joins."""
    if len(rows)!=len(predictions):raise ValueError('Frame count mismatch')
    previous_index,previous_time=-1,-1.0
    for row,prediction in zip(rows,predictions):
        index=int(row['source_frame_idx']);time=float(row['source_time_s'])
        if (index<=previous_index or time<=previous_time
                or int(prediction['source_frame_idx'])!=index
                or abs(prediction['source_time_s']-time)>1e-6):
            raise ValueError('Prediction/reference frame identity or time mismatch')
        if any(prediction.get(k) is not None for k in ('target_id','completed','completed_units')):
            raise ValueError('Prototype predictions cannot assert target identity or completion')
        if prediction['status'] not in ('predicted','unknown','warming_up'):
            raise ValueError('Prototype predictions are not reviewed events')
        if prediction['label'] not in NAMES:raise ValueError('Unknown action class')
        if (prediction['status']=='predicted')!=(prediction['label'] is not None):
            raise ValueError('Prediction label/status mismatch')
        previous_index,previous_time=index,time


def core_comparison(rows,predictions,episodes):
    validate_join(rows,predictions)
    details=[];summary=[]
    for episode in episodes:
        core_start,core_end=episode['training_core_s']
        subset=[]
        for row,p in zip(rows,predictions):
            if core_start<=float(row['source_time_s'])<=core_end:
                if not row['label'] or int(row['label'])!=episode['label']:
                    raise ValueError('Manual reference core label mismatch')
                detail={'episode_id':episode['id'],'source_frame_idx':int(row['source_frame_idx']),
                        'source_time_s':float(row['source_time_s']),'reference_label':episode['label'],
                        'predicted_label':p['label'],'status':p['status'],'confidence':p['confidence'],
                        'matched':p['label']==episode['label']}
                subset.append(detail);details.append(detail)
        if not subset:raise ValueError('Empty reference core')
        count=Counter(NAMES[p['predicted_label']] for p in subset if not p['matched'])
        summary.append({'episode_id':episode['id'],'label':episode['label'],'core_frames':len(subset),
                        'matched_replay_frames':sum(p['matched'] for p in subset),'other_predictions':dict(count)})
    return summary,details


def draw_timeline(path,reference,events):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.font_manager import FontProperties
    from matplotlib.patches import Patch
    font=FontProperties(fname='C:/Windows/Fonts/msyh.ttc')
    plt.rcParams['font.family']=font.get_name()
    plt.rcParams['axes.unicode_minus']=False
    colors={0:'#65a98e',11:'#9b68b7',12:'#428ac1',14:'#d69b31',None:'#b8bdc4'}
    fig,ax=plt.subplots(figsize=(16,4.2))
    for i,e in enumerate(reference['episodes'],1):
        ax.broken_barh([(e['start_s'],e['end_s']-e['start_s'])],(1.1,.5),facecolors=colors[e['label']])
        ax.text((e['start_s']+e['end_s'])/2,1.7,f'{i} {EPISODE_NAMES[e["id"]]}',ha='center',fontsize=10)
    for e in events:
        ax.broken_barh([(e.start_s,e.end_s-e.start_s)],(.2,.5),facecolors=colors[e.label])
    ax.set_yticks([.45,1.35],['模型候选','人工依据'])
    ax.set_xlim(310,355.1);ax.set_ylim(-.15,2.05)
    ax.set_xticks(range(310,356,5));ax.set_xlabel('原视频时间（秒）')
    ax.grid(axis='x',alpha=.2);ax.set_axisbelow(True)
    ax.spines[['top','right','left']].set_visible(False)
    ax.legend(handles=[Patch(facecolor=colors[k],label=NAMES[k]) for k in [14,11,12,0,None]],
              loc='upper center',bbox_to_anchor=(.5,-.24),ncol=5,frameon=False)
    fig.suptitle('工步6连续回看：主要动作可分，切换延迟和末尾误判仍存在',fontsize=15,x=.5,y=.96)
    fig.text(.5,.01,'同录像调试，包含训练片段；模型候选没有接头A/B身份和完成计数，不代表自动通过。',
             ha='center',fontsize=11,color='#50545b')
    fig.subplots_adjust(left=.09,right=.98,top=.75,bottom=.32)
    fig.savefig(path,dpi=160);plt.close(fig)


def main(args):
    output=args.output.resolve()
    if output.exists():raise FileExistsError('Refusing to overwrite replay review')
    trial=args.trial.resolve();reference_path=args.reference.resolve()
    reference=json.loads(reference_path.read_text(encoding='utf-8'))
    training=json.loads((trial/'summary.json').read_text(encoding='utf-8'))
    if training['reference_sha256']!=sha256(reference_path):raise ValueError('Reference changed after training')
    rows=list(csv.DictReader((reference_path.parent/'action_frame_labels.csv').open(encoding='utf-8-sig',newline='')))
    predictions=[json.loads(line) for line in (trial/'predictions.jsonl').read_text(encoding='utf-8').splitlines()]
    events=read_events(trial/'candidate_events.csv')
    if any(e.status not in ('predicted','unknown','warming_up') or e.target_id is not None
           or e.completed is not None or e.completed_units is not None for e in events):
        raise ValueError('Candidate events cannot assert completion')
    if any(e.source_video!=reference['source_video'] for e in events):raise ValueError('Event source mismatch')
    cores,details=core_comparison(rows,predictions,reference['episodes'])
    boundaries=[]
    for episode in reference['episodes']:
        eligible=[e for e in events if e.label==episode['label']
                  and min(e.end_s,episode['end_s'])>max(e.start_s,episode['start_s'])]
        if eligible:
            best=max(eligible,key=lambda e:min(e.end_s,episode['end_s'])-max(e.start_s,episode['start_s']))
            candidate=[round(best.start_s,1),round(best.end_s,1)]
            offsets=[round(best.start_s-episode['start_s'],1),round(best.end_s-episode['end_s'],1)]
        else:candidate,offsets=None,None
        boundaries.append({'episode_id':episode['id'],'manual_envelope_s':[episode['start_s'],episode['end_s']],
                           'max_overlap_same_label_candidate_s':candidate,'start_end_offset_s':offsets,
                           'target_identity_assigned_to_prediction':False})
    # These full frames were visually reviewed AFTER training, for diagnosis only.
    # Do not turn unassigned gaps into background training labels.
    checks=[]
    for time,activity in [(346,'已移开笔，拿罐盖'),(348,'盖罐并收起笔'),(350,'将罐放回桌面'),
                          (353,'处理另一件零件'),(355,'手持其他工具，未在紧固处标记')]:
        p=min(predictions,key=lambda p:abs(p['source_time_s']-time))
        row=min(rows,key=lambda r:abs(float(r['source_time_s'])-time))
        if abs(p['source_time_s']-time)>1e-6:raise ValueError('Missing diagnostic checkpoint')
        if sha256(Path(row['image']))!=row['image_sha256']:raise ValueError('Diagnostic frame changed')
        checks.append({'time_s':time,'manual_activity':activity,'manual_expected_step6_active':False,
                       'predicted_label':p['label'],'predicted_name':NAMES[p['label']],
                       'confidence':p['confidence'],'false_active_candidate':p['label'] in (11,12,14),
                       'source_image':row['image'],'source_image_sha256':row['image_sha256'],
                       'annotation_role':'post_training_same_video_diagnostic_only'})
    output.mkdir(parents=True)
    result={'role':'continuous_same_video_training_replay_diagnostic','independent_accuracy':None,
            'sop_completion_inferred':False,'automatic_target_identity':False,
            'model_sha256':sha256(trial/'paint_action_lstm.pt'),
            'predictions_sha256':sha256(trial/'predictions.jsonl'),
            'reference_sha256':sha256(reference_path),'cores':cores,'boundaries':boundaries,
            'post_training_negative_checkpoints':checks,
            'note':'同类模型候选按最大重叠配对，仅比较边界；不建立物理身份，不按区间数量推断蘸漆次数。'}
    (output/'comparison.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    with (output/'core_frame_comparison.csv').open('w',encoding='utf-8-sig',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=list(details[0]));writer.writeheader();writer.writerows(details)
    draw_timeline(output/'timeline.png',reference,events)
    lines=['# 工步6连续回看问题核对','',
           '**主要动作类别能够输出候选，但动作边界有延迟，收尾动作仍被高置信度误判。当前不能自动判定三处完成。**','',
           '这是同录像回看，核心画面参与了训练，所有窗口高度重叠；没有独立准确率。模型训练窗口只选15帧同类核心，因此训练窗口匹配不能代表跨动作切换的实际效果。','',
           '![人工依据与模型候选](timeline.png)','',
           '| 人工核对动作 | 核心帧 | 连续回看同类帧 | 其他候选 |','|---|---:|---:|---|']
    for c in cores:
        other='、'.join(f'{k} {v}帧' for k,v in c['other_predictions'].items()) or '无'
        lines.append(f'| {EPISODE_NAMES[c["episode_id"]]} | {c["core_frames"]} | {c["matched_replay_frames"]} | {other} |')
    lines+=['','核心逐帧对照保留在 [core_frame_comparison.csv](core_frame_comparison.csv)。未赋动作的过渡段仍留空，未纳入上述分母。','',
            '| 人工动作 | 人工包络（秒） | 最大重叠同类候选（秒） | 起点／终点偏移（秒） |',
            '|---|---|---|---|']
    for b in boundaries:
        envelope='～'.join(f'{t:.1f}' for t in b['manual_envelope_s'])
        interval='～'.join(f'{t:.1f}' for t in b['max_overlap_same_label_candidate_s']) if b['max_overlap_same_label_candidate_s'] else '缺失'
        offset='／'.join(f'{t:+.1f}' for t in b['start_end_offset_s']) if b['start_end_offset_s'] else '—'
        lines.append(f'| {EPISODE_NAMES[b["episode_id"]]} | {envelope} | {interval} | {offset} |')
    lines+=['','这只是同类候选与人工包络的时间重叠比较，接头A/B名称来自人工依据，没有赋给模型预测。正偏移表示模型晚于人工包络；人工边界自身约有0.1～0.4秒不确定范围。','',
            '| 收尾诊断点 | 人工看到的动作 | 模型候选 | 结果 |','|---|---|---|---|']
    for c in checks:
        verdict='误报工步6动作' if c['false_active_candidate'] else '未误报工步6动作'
        lines.append(f'| {c["time_s"]}秒 | {c["manual_activity"]} | {c["predicted_name"]} | {verdict} |')
    lines+=['','以上5张原图在训练后逐图查看，用于定位问题，不是独立测试，也不推断其间所有帧都属于背景。当前准备类只覆盖短准备段，尚未学到收罐、移笔、处理其他零件等更多非标记动作。高置信度仍会误判，不能只用提高阈值解决。','',
            '下一步需要补充已确认的非标记片段和短笔段／笔头样本，再建立连续目标身份与接触证据，并用另一轮录像检查。候选分类、真实蘸漆完成和三个位置完成是分别需要核实的证据。','',
            '[训练记录](../report.md) · [完整诊断数据](comparison.json)','']
    (output/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'core_frames':len(details),'same_class_replay_frames':sum(d['matched'] for d in details),
                      'negative_checkpoints_false_active':sum(c['false_active_candidate'] for c in checks),
                      'independent_accuracy':None,'report':str(output/'report.md')}))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trial',type=Path,default=ROOT/'outputs/paint_temporal_trial_20261014_01')
    parser.add_argument('--reference',type=Path,default=ROOT/'outputs/paint_action_review_20261014_01/reference/action_reference.json')
    parser.add_argument('--output',type=Path,required=True)
    main(parser.parse_args())
