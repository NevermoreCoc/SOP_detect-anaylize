"""Diagnostic crop inference near the confirmed indicator mark; no auto completion."""
import json
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from train_detector_trial import sha256

ROOT=Path(__file__).resolve().parent


def main():
    output=ROOT/'outputs/paint_tip_roi_trial_20261014_01'
    if output.exists():raise FileExistsError('Refusing to overwrite diagnostic')
    output.mkdir()
    (output/'runtime_settings/Ultralytics').mkdir(parents=True)
    os.environ['YOLO_CONFIG_DIR']=str((output/'runtime_settings').resolve())
    os.environ['YOLO_AUTOINSTALL']='false'
    import torch
    torch.set_num_threads(4)
    from ultralytics import YOLO,settings
    settings.update({'sync':False})
    weight=ROOT/'outputs/detector_paint_20261014_01/fit/weights/last.pt'
    model=YOLO(str(weight))
    if model.names[14]!='paint_pen':raise ValueError('Wrong pen class')
    raw={round(e['source_time_s'],1):e for e in map(json.loads,(ROOT/'outputs/paint_action_review_20261014_01/detections/detections.jsonl').read_text(encoding='utf-8').splitlines())}
    roi=[300,285,435,395]
    font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc',17)
    canvas=Image.new('RGB',(7*270,360),'white');ink=ImageDraw.Draw(canvas)
    records=[]
    for i,(t,expected) in enumerate([(331.5,True),(334.5,True),(335.0,True),(336.0,True),(336.2,True),(336.8,False),(339.0,True)]):
        source=ROOT/f'outputs/paint_action_review_20261014_01/frames/frame_{t:07.2f}.jpg'
        crop=Image.open(source).convert('RGB').crop(roi)
        crop.save(output/f'crop_{t:.1f}.png')
        prediction=model.predict(crop,device='cpu',imgsz=640,conf=.25,iou=.5,max_det=50,save=False,verbose=False)[0]
        pens=[{'class_id':14,'confidence':float(b.conf.item()),'bbox_in_crop':b.xyxy[0].tolist(),
               'bbox_in_source':[float(v)+roi[j%2] for j,v in enumerate(b.xyxy[0].tolist())]}
              for b in prediction.boxes if int(b.cls.item())==14]
        display=crop.resize((270,220))
        d=ImageDraw.Draw(display)
        for p in pens:
            d.rectangle(tuple(v*2 for v in p['bbox_in_crop']),outline='red',width=2)
        canvas.paste(display,(i*270,85))
        ink.text((i*270+8,8),f'{t:.1f}s',font=font,fill='#17243b')
        caption='笔杆经过，笔头在罐里' if t==339.0 else '有短笔段' if expected else '笔已离开此区域'
        ink.text((i*270+8,34),caption,font=font,fill='#17243b')
        ink.text((i*270+8,59),f'局部笔框：{len(pens)}',font=font,fill='#17243b')
        records.append({'time_s':t,'source_image':str(source),'source_image_sha256':sha256(source),
                        'roi':roi,'crop':f'crop_{t:.1f}.png','manual_expected_pen_in_roi':expected,
                        'manual_expected_working_tip_in_roi':t not in (336.8,339.0),
                        'full_frame_pen_boxes':sum(o['class_id']==14 for o in raw[t]['predictions']),
                        'crop_pen_predictions':pens})
    canvas.save(output/'comparison.jpg',quality=95)
    report={'role':'same_recording_manual_roi_diagnostic','model_sha256':sha256(weight),
            'scope':'当前指示器标记姿态的局部诊断，未部署固定ROI到整轮',
            'independent_accuracy':None,'automatic_action_recognition':False,
            'note':'看到局部笔框不等于框正确；必须人工核对指向笔段还是脸、手或零件。', 'images':records}
    (output/'diagnostic.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'images':7,'crop_pen_counts':[len(r['crop_pen_predictions']) for r in records],
                      'reference_points_not_trained':True,'report':str(output/'diagnostic.json')}))


if __name__=='__main__':main()
