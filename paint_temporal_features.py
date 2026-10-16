"""Feature contract and clean-label windows for the step-6 temporal trial."""
import math

FEATURE_VERSION='paint_hand_object168_v1_unmirrored_no_clock_feature'
OBJECT_SLOTS=[(0,0),(13,0),(14,0),(10,0),(2,0),(2,1)]
FEATURE_SIZE=168


def scene_vector(hand_pose,hand_metadata,predictions,width=544,height=960):
    pose=hand_pose if hand_pose is not None else [0.0]*126
    if len(pose)!=126:raise ValueError('Wrong hand feature dimension')
    values=list(pose)
    for side in ('left','right'):
        present=hand_metadata[f'{side}_present']
        values += [float(present),float(hand_metadata[f'{side}_wrist_x'] or 0),
                   float(hand_metadata[f'{side}_wrist_y'] or 0)]
    for class_id,slot in OBJECT_SLOTS:
        objects=sorted([p for p in predictions if p['class_id']==class_id],key=lambda p:p['confidence'],reverse=True)
        if len(objects)<=slot:values += [0.0]*6
        else:
            p=objects[slot];x1,y1,x2,y2=p['bbox_xyxy']
            values += [1.0,(x1+x2)/2/width,(y1+y2)/2/height,(x2-x1)/width,(y2-y1)/height,p['confidence']]
    if len(values)!=FEATURE_SIZE or not all(math.isfinite(v) for v in values):
        raise ValueError('Invalid temporal feature vector')
    return values


def clean_window_endpoints(times,labels,length=15,max_gap=.15):
    """Unknown labels/gaps break windows; no compressing time or crossing phases."""
    if len(times)!=len(labels) or length<1:raise ValueError('Invalid window inputs')
    endpoints=[]
    for end in range(length-1,len(times)):
        start=end-length+1
        block=labels[start:end+1]
        if block[-1] is None or any(label!=block[-1] for label in block):continue
        if any(not 0<times[i+1]-times[i]<=max_gap+1e-6 for i in range(start,end)):continue
        endpoints.append(end)
    return endpoints
