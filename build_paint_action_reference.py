"""Export traced action references and conservative frame-level training cores."""
import csv
import json
from pathlib import Path

from detect_object_review import load_frames
from paint_step6_review import review_step6
from sop_analysis import Event, write_events
from train_detector_trial import sha256

ROOT=Path(__file__).resolve().parent


def main():
    config_path=ROOT/'config/paint_action_reference_v1.json'
    reference=json.loads(config_path.read_text(encoding='utf-8'))
    output=ROOT/'outputs/paint_action_review_20261014_01/reference'
    if output.exists():
        raise FileExistsError('Refusing to overwrite reviewed references')
    frame_map={}
    for folder in reference['source_frames']:
        _,rows=load_frames(ROOT/folder)
        for row in rows:
            t=float(row['time_s'])
            path=ROOT/folder/row['image']
            entry={**row,'image':str(path.resolve()),'image_sha256':sha256(path)}
            if t in frame_map:
                old=frame_map[t]
                if old['frame_idx']!=entry['frame_idx'] or old['image_sha256']!=entry['image_sha256']:
                    raise ValueError('Repeated time has different source frame or image')
            frame_map[t]=entry
    source=str(Path(reference['source_video']).resolve())
    events=[]
    for episode in reference['episodes']:
        for t in episode['evidence_times_s']:
            if t not in frame_map:
                raise ValueError('Evidence frame missing')
        core_start,core_end=episode['training_core_s']
        if not episode['start_s']<=core_start<core_end<=episode['end_s']:
            raise ValueError('Training core must lie strictly within reviewed action')
        episode['evidence_frames']=[frame_map[t] for t in episode['evidence_times_s']]
        events.append(Event(source,episode['start_s'],episode['end_s'],episode['label'],
                            status='manual',target_id=episode['target_id'],
                            completed_units=episode['completed_units'],completed=episode['completed']))
    result=review_step6(events,reference['review_range']['start_s'],reference['review_range']['end_s'])
    truncated=review_step6(events,reference['review_range']['start_s'],345)
    if not result['marking_conditions_confirmed'] or truncated['marking_conditions_confirmed']:
        raise ValueError('Full and clipped reference results disagree with observed last mark')
    output.mkdir()
    reference.update(source_video_sha256=sha256(Path(source)),
                     reference_config_sha256=sha256(config_path),
                     review_result=result,clipped_at_original_estimate_result=truncated)
    (output/'action_reference.json').write_text(json.dumps(reference,ensure_ascii=False,indent=2),encoding='utf-8')
    write_events(output/'reviewed_events.csv',events)
    # Frame/time/index join keys are preserved. Unknown margins are never labelled
    # idle, and no hand-model feature contract is silently assumed here.
    fields=['source_video','source_frame_idx','source_time_s','image','image_sha256',
            'label','target_id','episode_id','annotation_role','source_method']
    with (output/'action_frame_labels.csv').open('w',encoding='utf-8-sig',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=fields);writer.writeheader()
        for t,frame in sorted(frame_map.items()):
            active=[e for e in reference['episodes'] if e['training_core_s'][0]<=t<=e['training_core_s'][1]]
            if len(active)>1:raise ValueError('Overlapping action cores')
            e=active[0] if active else None
            writer.writerow(dict(source_video=source,source_frame_idx=frame['frame_idx'],
                source_time_s=frame['actual_time_s'],image=frame['image'],image_sha256=frame['image_sha256'],
                label=e['label'] if e else '',target_id=e['target_id'] or '' if e else '',
                episode_id=e['id'] if e else '',annotation_role='reviewed_core' if e else 'unassigned',
                source_method=reference['annotation_origin']))
    detections=ROOT/'outputs/paint_action_review_20261014_01/detections/detections.jsonl'
    predicted={round(e['source_time_s'],1):e for e in map(json.loads,detections.read_text(encoding='utf-8').splitlines())}
    visibility=[]
    for episode in reference['episodes']:
        rows=[(t,predicted[t]) for t in sorted(predicted) if episode['training_core_s'][0]<=t<=episode['training_core_s'][1]]
        missing=[t for t,r in rows if not any(o['class_id']==14 for o in r['predictions'])]
        visibility.append({'episode_id':episode['id'],'evaluated_core_frames':len(rows),
                           'frames_without_pen_detection':len(missing),'missing_times_s':missing,
                           'note':'检测未出现笔框不等于真实动作缺失；用于挑选补标和追踪样本'})
    (output/'pen_visibility_audit.json').write_text(json.dumps(visibility,ensure_ascii=False,indent=2),encoding='utf-8')
    names={14:'蘸漆',11:'接头作标记',12:'油位指示器作标记'}
    lines=['# 工步6：人工动作依据与规则核对','',
           '**用户已确认三个位置身份；人工连续画面核对显示标记前已有蘸漆，三个位置均有做标记动作。此结果不是模型自动识别通过，也未核实更早紧固的前置证据。**','',
           '| 动作 | 包络起止（原视频秒） | 目标 | 训练核心区间 |','|---|---|---|---|']
    for e in reference['episodes']:
        lines.append(f'| {names[e["label"]]} | {e["start_s"]}～{e["end_s"]} | {e["target_id"] or "油漆罐"} | {e["training_core_s"][0]}～{e["training_core_s"][1]} |')
    lines+=['','用户确认：324秒接头A、334秒油位指示器、344秒接头B。A/B仅为本轮标记中的两个接头身份，未自动绑定此前安装、紧固片段。',
            '观察到至少三段完整蘸漆过程；首次蘸漆先于首次标记。工艺仅要求首次标记前至少一次，未新增每处重新蘸漆的要求。',
            '最后一处在345.2～345.3秒间离笔，动作完成包络按345.3秒记录。只截到原估计345秒时，接头B动作不完整，规则核对保持待复核。','',
            '[用户确认的位置对照图](../positions_confirmed.jpg) · [蘸漆边界对照](../dip_boundaries.jpg) · [标记边界对照](../mark_boundaries.jpg)','',
            '## 检测薄弱处','', '| 动作 | 已检查核心帧 | 没有笔框的帧 |','|---|---:|---:|']
    for v in visibility:lines.append(f'| {v["episode_id"]} | {v["evaluated_core_frames"]} | {v["frames_without_pen_detection"]} |')
    lines+=['','这里只统计模型是否输出笔框，不声称输出的框都正确。指示器标记时笔严重遮挡，检测缺帧仍需补短笔样本和连续追踪。尾部345秒以后的动作依据来自追加顺序解码画面，不假称已做尾部模型检测。','',
            '## 导出文件','',
            '- [动作及证据图指纹](action_reference.json)：人工来源、用户确认、边界不确定范围与规则结果。',
            '- [已核对动作事件](reviewed_events.csv)：可供后续工序程序读取，来源为manual。',
            '- [逐帧动作核心标注](action_frame_labels.csv)：451张顺序画面；边界、准备、移动等未确认帧留空，不当作背景训练。',
            '- [笔框缺失时间](pen_visibility_audit.json)：后续补样本的定位依据。','',
            '下一阶段先补第二处标记的短笔段，再训练或验证笔头与罐口、紧固位置的连续关系。当前尚未训练实际动作模型，也未判定整轮所有工步完成。','']
    (output/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'review_status':result['review_status'],'targets':result['marked_targets'],
                      'completion_time_s':result['completion_time_s'],'automatic_action_recognition':False,
                      'frame_references':len(frame_map),'report':str(output/'report.md')}))


if __name__=='__main__':main()
