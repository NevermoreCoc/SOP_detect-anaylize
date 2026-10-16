"""Train a scoped hand/object LSTM prototype; predictions never certify completion."""
import argparse
from collections import Counter
import csv
from datetime import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from object_detection_postprocess import suppress_pen_fragments
from paint_temporal_features import FEATURE_SIZE,FEATURE_VERSION,scene_vector,clean_window_endpoints
from sop_analysis import Event,write_events
from train_detector_trial import sha256

ROOT=Path(__file__).resolve().parent
LABELS=[0,11,12,14]
NAMES=['本工步准备','接头标记','油位指示器标记','蘸漆']


def main(args):
    output=args.output.resolve()
    if output.exists():raise FileExistsError('Refusing to overwrite temporal trial')
    output.mkdir(parents=True)
    (output/'runtime_settings/Ultralytics').mkdir(parents=True)
    os.environ['YOLO_CONFIG_DIR']=str(output/'runtime_settings')
    os.environ['YOLO_AUTOINSTALL']='false'
    os.environ['OMP_NUM_THREADS']='4'
    os.environ['MKL_NUM_THREADS']='4'
    import numpy as np
    import cv2
    import torch
    torch.set_num_threads(4);torch.set_num_interop_threads(1);torch.manual_seed(42)
    from ultralytics import YOLO,settings
    from utils import HandProcessor
    from lstm_model import LSTMModel
    settings.update({'sync':False})
    reference_path=ROOT/'outputs/paint_action_review_20261014_01/reference/action_reference.json'
    reference=json.loads(reference_path.read_text(encoding='utf-8'))
    rows=list(csv.DictReader((reference_path.parent/'action_frame_labels.csv').open(encoding='utf-8-sig',newline='')))
    detection_path=ROOT/'outputs/paint_action_review_20261014_01/detections/detections.jsonl'
    detected={e['source_frame_idx']:e for e in map(json.loads,detection_path.read_text(encoding='utf-8').splitlines())}
    weight=ROOT/'outputs/detector_paint_20261014_01/fit/weights/last.pt'
    cache_summary=json.loads((detection_path.parent/'summary.json').read_text(encoding='utf-8'))
    if cache_summary['model_sha256']!=sha256(weight):raise ValueError('Cached detections use a different model')
    if (cache_summary['confidence_threshold']!=.25 or cache_summary['nms_iou_threshold']!=.5
            or cache_summary['suppress_pen_fragments'] is not True):
        raise ValueError('Cached detections use a different inference profile')
    detector=YOLO(str(weight))
    if detector.names[14]!='paint_pen':raise ValueError('Unexpected detector class map')
    hand=HandProcessor()
    features,times,targets,hand_valid,tail=[],[],[],[],[]
    try:
        for i,row in enumerate(rows):
            path=Path(row['image'])
            if sha256(path)!=row['image_sha256']:raise ValueError('Reference image changed')
            frame=cv2.imdecode(np.fromfile(str(path),dtype=np.uint8),cv2.IMREAD_COLOR)
            result=hand.process_frame(frame)
            metadata=hand.detection_metadata(result)
            frame_idx=int(row['source_frame_idx']);timestamp=float(row['source_time_s'])
            if frame_idx in detected:
                old=detected[frame_idx]
                if old['image_sha256']!=row['image_sha256']:raise ValueError('Detection/image mismatch')
                predictions=old['predictions']
            else:
                pred=detector.predict(frame,device='cpu',imgsz=640,conf=.25,iou=.5,max_det=50,save=False,verbose=False)[0]
                raw=[{'class_id':int(b.cls.item()),'confidence':float(b.conf.item()),'bbox_xyxy':b.xyxy[0].tolist()} for b in pred.boxes]
                predictions,removed=suppress_pen_fragments(raw)
                tail.append({'source_frame_idx':frame_idx,'source_time_s':timestamp,'image_sha256':row['image_sha256'],
                             'predictions':predictions,'raw_predictions':raw,'removed_pen_fragments':removed})
            features.append(scene_vector(hand.extract_features(result),metadata,predictions,
                                         width=frame.shape[1],height=frame.shape[0]))
            times.append(timestamp);hand_valid.append(metadata['valid'])
            label=int(row['label']) if row['label'] else None
            # Only this visually reviewed, pre-dip preparation core adds label0.
            # All other unassigned frames keep None and cannot train as idle.
            if 310.1<=timestamp<=312.8:label=0
            targets.append(label)
            if i%50==0:
                (output/'progress.json').write_text(json.dumps({'stage':'extracting_features','frames':i+1,'total':len(rows)}),encoding='utf-8')
    finally:hand.close()
    array=np.asarray(features,dtype=np.float32)
    np.savez_compressed(output/'features.npz',features=array,times_s=np.asarray(times),
                        labels=np.asarray([-1 if x is None else x for x in targets],dtype=np.int16),
                        source_frame_indices=np.asarray([int(r['source_frame_idx']) for r in rows]),hand_valid=np.asarray(hand_valid))
    (output/'tail_detections.jsonl').write_text('\n'.join(json.dumps(e,ensure_ascii=False) for e in tail)+'\n',encoding='utf-8')
    ends=clean_window_endpoints(times,targets,length=15)
    counts=Counter(targets[end] for end in ends)
    if set(counts)!=set(LABELS):raise ValueError('Some local action classes have no clean 15-frame windows')
    X=torch.tensor(np.stack([array[end-14:end+1] for end in ends]))
    y=torch.tensor([LABELS.index(targets[end]) for end in ends],dtype=torch.long)
    model=LSTMModel(input_size=FEATURE_SIZE,hidden_size=64,num_layers=1,num_classes=4)
    optimizer=torch.optim.AdamW(model.parameters(),lr=.003,weight_decay=.001)
    class_weights=torch.tensor([len(ends)/(4*counts[label]) for label in LABELS],dtype=torch.float32)
    loss_fn=torch.nn.CrossEntropyLoss(weight=class_weights)
    losses=[]
    for epoch in range(args.epochs):
        model.train();order=torch.randperm(len(X));total=0.0
        for batch in order.split(16):
            optimizer.zero_grad();loss=loss_fn(model(X[batch]),y[batch]);loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),1.0);optimizer.step()
            total += loss.item()*len(batch)
        losses.append(total/len(X))
        (output/'progress.json').write_text(json.dumps({'stage':'training','epoch':epoch+1,'epochs':args.epochs,'loss':losses[-1]}),encoding='utf-8')
    checkpoint={'state_dict':model.state_dict(),'input_size':FEATURE_SIZE,'hidden_size':64,'num_layers':1,
                'labels':LABELS,'label_names':NAMES,'feature_version':FEATURE_VERSION,'sequence_length':15,
                'sample_interval_s':.1,'scope':'step6_only_trial','detector_sha256':sha256(weight)}
    torch.save(checkpoint,output/'paint_action_lstm.pt')
    model.eval()
    with torch.no_grad():fit=model(X).argmax(1)
    matched=int((fit==y).sum());per_class=[]
    for idx,label in enumerate(LABELS):
        mask=y==idx;per_class.append({'label':label,'name':NAMES[idx],'train_windows':int(mask.sum()),
                                   'matched_replay_windows':int(((fit==y)&mask).sum())})
    predictions=[]
    for i,row in enumerate(rows):
        label,confidence,status=None,None,'warming_up'
        if i>=14 and max(times[k+1]-times[k] for k in range(i-14,i))<=.15+1e-6:
            with torch.no_grad():probs=model(torch.tensor(array[i-14:i+1]).unsqueeze(0)).softmax(1)[0]
            confidence=float(probs.max());label=LABELS[int(probs.argmax())] if confidence>=.7 else None
            status='predicted' if label is not None else 'unknown'
        predictions.append({'source_frame_idx':row['source_frame_idx'],'source_time_s':times[i],
                            'label':label,'confidence':confidence,'status':status,
                            'target_id':None,'completed':None,'completed_units':None})
    (output/'predictions.jsonl').write_text('\n'.join(json.dumps(p) for p in predictions)+'\n',encoding='utf-8')
    groups=[];active=[]
    for p in predictions:
        if active and (p['label'],p['status'])!=(active[-1]['label'],active[-1]['status']):
            groups.append(active);active=[]
        active.append(p)
    if active:groups.append(active)
    events=[]
    for group in groups:
        scores=[p['confidence'] for p in group if p['confidence'] is not None]
        events.append(Event(reference['source_video'],group[0]['source_time_s'],group[-1]['source_time_s']+.1,
                            group[0]['label'],sum(scores)/len(scores) if scores else None,status=group[0]['status']))
    write_events(output/'candidate_events.csv',events)
    summary={'role':'step6_temporal_prototype_training_replay_only','completed_at':datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
             'frames':len(rows),'feature_size':FEATURE_SIZE,'feature_version':FEATURE_VERSION,
             'hand_present_frames':sum(hand_valid),'epochs':args.epochs,'train_windows':len(ends),
             'matched_replay_windows':matched,'per_class':per_class,'losses':losses,
             'reference_sha256':sha256(reference_path),'object_detector_sha256':sha256(weight),
             'source_video_sha256':reference['source_video_sha256'],
             'independent_accuracy':None,'validation_role':'training_replay_only',
             'production_ready':False,'automatic_target_identity':False,'sop_completion_inferred':False,
             'preparation_label0_scope':'仅人工确认的310.1～312.8秒准备段，不代表可识别其他工步或全部背景',
             'clock_used_as_feature':False,'model':str(output/'paint_action_lstm.pt')}
    (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['# 工步6：首版手部与物体时序动作试训','',
           '**已训练动作候选模型。使用同一录像的人工核心标注回看，不是独立新视频验证。位置覆盖与蘸漆次数尚未由预测自动确认。**','',
           f'输入为连续15帧（约1.5秒）的手部姿态和腕部位置、油箱／罐／笔／指示器／接头的检测位置；共168维。未将原视频秒数作为模型特征。训练{args.epochs}轮，特征帧{len(rows)}张，有手部检测{sum(hand_valid)}张。',
           '未标动作的帧留空，不压缩时间，不把它们当背景。只额外加入人工核对的310.1～312.8秒准备段；局部分类器不识别此前全部工步。','',
           '| 动作类别 | 训练窗口 | 同窗口回看匹配 |','|---|---:|---:|']
    for c in per_class:lines.append(f'| {c["name"]} | {c["train_windows"]} | {c["matched_replay_windows"]} |')
    lines+=['','窗口高度重叠并且都来自一轮，以上匹配不是泛化准确率。手握笔、帽子遮挡等问题尚需更多轮次及笔头样本验证。','',
            '[逐帧动作候选](predictions.jsonl) · [候选动作区间](candidate_events.csv) · [本轮模型](paint_action_lstm.pt) · [特征与数据约定](summary.json)','',
            '候选事件保持predicted／unknown／warming_up状态，target_id、completed、completed_units均留空。即使预测出两段接头标记，也不能据此声称两个不同接头均完成；仍需物理位置持续身份和笔头接触证据。当前模型没有替换原手部模型，也没有宣布整轮通过。','']
    (output/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    (output/'progress.json').write_text(json.dumps({'finished':True,'stage':'trial_complete','report':str(output/'report.md')}),encoding='utf-8')
    print(json.dumps({'train_windows':len(ends),'matched_training_replay':matched,
                      'independent_accuracy':None,'report':str(output/'report.md')}))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--epochs',type=int,default=50)
    main(parser.parse_args())
