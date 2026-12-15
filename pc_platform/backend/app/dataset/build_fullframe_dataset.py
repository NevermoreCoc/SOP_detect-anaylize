"""Export manually reviewed full-frame labels, keeping pending frames and diagnostics out of training."""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

from app.dataset.detect_object_review import load_frames
from app.training.train_detector_trial import sha256

ROOT = Path(__file__).resolve().parent.parent.parent
COLORS = ['#ef4444', '#2563eb', '#059669', '#a855f7', '#d97706', '#0891b2']


def validate_records(records, classes, reserved):
    times = set()
    for record in records:
        time = record['time']
        if time in times:
            raise ValueError('画面时间重复')
        times.add(time)
        if record['role'] not in ('train_candidate', 'reserved_diagnostic'):
            raise ValueError('未知画面用途')
        if (time in reserved) != (record['role'] == 'reserved_diagnostic'):
            raise ValueError('保留诊断帧不能进入训练候选')
        if record['status'] not in ('reviewed', 'pending_identity', 'rejected_quality'):
            raise ValueError('未知核对状态')
        if record.get('pending_regions') and record['status'] == 'reviewed':
            raise ValueError('待确认区域尚未解决，整帧不能视为完整标签')
        for class_id, box in record['objects']:
            if type(class_id) is not int or not 0 <= class_id < len(classes):
                raise ValueError('未知对象类别')
            if len(box) != 4 or not all(math.isfinite(v) for v in box):
                raise ValueError('标注坐标格式无效')
            x1, y1, x2, y2 = box
            if not (0 <= x1 < x2 <= 544 and 0 <= y1 < y2 <= 960):
                raise ValueError(f'{time}秒标注框超出画面：{box}')
        for context in record.get('context_objects', []):
            if context['export_detection_box']:
                raise ValueError('包装内身份记录不能作为可见检测框导出')
            if not 0 <= context['class_id'] < len(classes):
                raise ValueError('包装内对象类别无效')
        allowed_metadata = {'annotation_origin', 'annotation_source_xml', 'annotation_source_sha256',
                            'source_xml_object_index', 'occlusion_origin', 'occlusion_reason'}
        for index, extra in record.get('object_metadata', {}).items():
            if not index.isdigit() or not 1 <= int(index) <= len(record['objects']):
                raise ValueError('对象来源元数据必须指向有效对象序号')
            if not set(extra).issubset(allowed_metadata):
                raise ValueError('对象来源元数据不能覆盖类别、坐标或遮挡状态')
        scope = record.get('diagnostic_class_scope')
        if scope is not None:
            if (record['role'] != 'reserved_diagnostic' or not scope or
                    len(set(scope)) != len(scope) or any(type(c) is not int or not 0 <= c < len(classes) for c in scope)
                    or any(c not in scope for c, _ in record['objects'])):
                raise ValueError('诊断类别范围必须有效且覆盖已标对象；不能用于训练候选')
    if set(reserved) - times:
        raise ValueError('保留诊断帧记录不完整')


def write_voc(entry, path):
    root = ET.Element('annotation')
    ET.SubElement(root, 'filename').text = Path(entry['image']).name
    size = ET.SubElement(root, 'size')
    for key, value in (('width', entry['width']), ('height', entry['height']), ('depth', 3)):
        ET.SubElement(size, key).text = str(value)
    ET.SubElement(root, 'annotation_origin').text = entry.get('annotation_origin', 'assistant_manual_visual_review')
    ET.SubElement(root, 'review_status').text = entry['status']
    ET.SubElement(root, 'role').text = entry['role']
    for obj in entry['objects']:
        node = ET.SubElement(root, 'object')
        ET.SubElement(node, 'name').text = obj['source_name']
        ET.SubElement(node, 'pose').text = 'Unspecified'
        ET.SubElement(node, 'truncated').text = str(int(obj['truncated']))
        ET.SubElement(node, 'occluded').text = str(int(obj['occluded']))
        ET.SubElement(node, 'difficult').text = '0'
        for key in ('annotation_origin', 'annotation_source_xml', 'annotation_source_sha256',
                    'source_xml_object_index', 'occlusion_origin', 'occlusion_reason'):
            if key in obj:
                ET.SubElement(node, key).text = str(obj[key])
        bounds = ET.SubElement(node, 'bndbox')
        for key, value in zip(('xmin', 'ymin', 'xmax', 'ymax'), obj['bbox_xyxy']):
            ET.SubElement(bounds, key).text = str(value)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def render(entry, path):
    original = Image.open(entry['image']).convert('RGB')
    font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 18)
    small = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 16)
    canvas = Image.new('RGB', (974, max(1045, 230+48*len(entry['objects']))), '#f7f9fc')
    canvas.paste(original, (0, 85))
    draw = ImageDraw.Draw(canvas)
    captions = {'reviewed': '助手已逐图核对', 'pending_identity': '待确认：整帧未导出训练标签',
                'rejected_quality': '画面质量不合格：仅保留草稿'}
    draw.text((14, 8), f'{entry["source_time_seconds"]}秒 · {entry["phase"]}', fill='#17243b', font=font)
    draw.text((14, 38), captions[entry['status']], fill='#50617b', font=small)
    for index, obj in enumerate(entry['objects'], 1):
        color = COLORS[obj['class_id'] % len(COLORS)]
        x1, y1, x2, y2 = obj['bbox_xyxy']
        draw.rectangle((x1, y1+85, x2, y2+85), outline=color, width=2)
        draw.text((x1, max(85, y1+65)), str(index), fill=color, font=small)
        flags = (' · 遮挡' if obj['occluded'] else '') + (' · 截断' if obj['truncated'] else '')
        draw.text((561, 97+(index-1)*48), f'{index} {obj["source_name"]}', fill=color, font=font)
        draw.text((561, 119+(index-1)*48), flags or '边界可见', fill='#50617b', font=small)
    for region in entry.get('pending_regions', []):
        x1, y1, x2, y2 = region['bbox']
        draw.rectangle((x1, y1+85, x2, y2+85), outline='#f59e0b', width=4)
        draw.text((x1, max(85, y1+60)), '待确认', fill='#f59e0b', font=font)
    for context in entry.get('context_objects', []):
        x1, y1, x2, y2 = context['region_bbox']
        draw.rectangle((x1, y1+85, x2, y2+85), outline='#64748b', width=2)
        draw.text((max(0,x1-100), max(85,y1+61)), '包装内指示器（非检测框）', fill='#64748b', font=small)
    canvas.save(path, quality=94)


def write_gallery(output, payload):
    data = json.dumps(payload, ensure_ascii=False).replace('<', '\\u003c')
    document = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>油箱零件完整画面标注核对</title>
<style>body{margin:0;font:15px 'Microsoft YaHei',sans-serif;background:#f4f7fb;color:#17243b}header{padding:20px 26px;background:#fff;border-bottom:1px solid #d9e1ec}h1{font-size:23px;margin:0 0 10px}main{display:grid;grid-template-columns:260px minmax(500px,1fr) 340px;gap:16px;padding:20px}nav{height:85vh;overflow:auto}button,select{font:inherit;padding:9px;border:1px solid #d9e1ec;border-radius:7px;background:white}nav button{display:block;width:100%;text-align:left;margin:6px 0}button.active{border-color:#2563eb;background:#eef4ff}.viewer{position:relative;max-width:650px;margin:auto}img{width:100%;display:block}svg{position:absolute;inset:0;width:100%;height:100%}aside{background:white;padding:16px;align-self:start;border-radius:10px}li{margin-bottom:10px}.hint{color:#50617b;font-size:13px;line-height:1.7}.pending{color:#b45309}#caption{margin:0 0 10px}a{color:#2563eb}@media(max-width:1100px){main{grid-template-columns:210px 1fr}aside{grid-column:2}}</style>
<header><h1>油箱零件完整画面标注核对</h1><div id="summary"></div><p class="hint">原视频真实比例；框来自逐图人工核对。诊断画面单独保留，待确认或质量不合格的画面不导出训练标签。原3张用户标注保持不变。</p><select id="filter"><option value="all">全部画面</option><option value="train">训练候选已核对</option><option value="reserved">保留诊断画面</option><option value="pending">待确认</option><option value="rejected">质量不合格</option></select> <label><input id="boxes" type="checkbox" checked>显示标注框</label></header>
<main><nav id="list"></nav><section><h3 id="caption"></h3><div class="viewer"><img id="frame"><svg id="overlay" viewBox="0 0 544 960"></svg></div></section><aside id="detail"></aside></main>
<script type="application/json" id="data">PAYLOAD</script><script>
const data=JSON.parse(document.getElementById('data').textContent);const entries=data.frames;let selected=entries[0];
const status={reviewed:'已核对',pending_identity:'待确认',rejected_quality:'质量不合格'};const colors=['#ef4444','#2563eb','#059669','#a855f7','#d97706','#0891b2'];
document.getElementById('summary').textContent=`${entries.length}张已查看画面 · ${data.counts.ready_train}张训练候选已核对 · ${data.counts.reserved}张保留诊断 · ${data.counts.pending}张待确认 · ${data.counts.rejected}张质量不合格`;
function show(e){selected=e;document.getElementById('caption').textContent=e.source_time_seconds+'秒 · '+e.phase;document.getElementById('frame').src='images/'+e.name;
document.getElementById('overlay').innerHTML=e.objects.map((o,i)=>{let [x,y,x2,y2]=o.bbox_xyxy;let c=colors[o.class_id%colors.length];return `<g><rect x="${x}" y="${y}" width="${x2-x}" height="${y2-y}" fill="none" stroke="${c}" stroke-width="2"><title>${i+1} ${o.source_name}</title></rect><text x="${x}" y="${Math.max(17,y-3)}" fill="${c}" font-size="18">${i+1}</text></g>`}).join('');
const d=document.getElementById('detail');d.replaceChildren();let p=document.createElement('p');p.textContent=status[e.status]+' · '+(e.role==='reserved_diagnostic'?'保留诊断，不能混入训练':'训练候选');d.append(p);if(e.note){p=document.createElement('p');p.className='hint';p.textContent=e.note;d.append(p)};let ol=document.createElement('ol');e.objects.forEach(o=>{let li=document.createElement('li');li.textContent=o.source_name+(o.occluded?' · 遮挡':'')+(o.truncated?' · 截断':'');ol.append(li)});d.append(ol);(e.pending_regions||[]).forEach(r=>{let p=document.createElement('p');p.className='pending';p.textContent='待确认：'+r.reason;d.append(p)});let a=document.createElement('a');a.href='previews/'+e.name.replace('.jpg','.jpg');a.textContent='打开带类别说明的核对图';d.append(a);list();}
function list(){let v=document.getElementById('filter').value;let visible=entries.filter(e=>v==='all'||v==='train'&&e.status==='reviewed'&&e.role==='train_candidate'||v==='reserved'&&e.role==='reserved_diagnostic'||v==='pending'&&e.status==='pending_identity'||v==='rejected'&&e.status==='rejected_quality');let l=document.getElementById('list');l.replaceChildren();visible.forEach(e=>{let b=document.createElement('button');b.textContent=e.source_time_seconds+'秒 · '+status[e.status];if(e===selected)b.className='active';b.onclick=()=>show(e);l.append(b)});}
document.getElementById('filter').onchange=list;document.getElementById('boxes').onchange=e=>document.getElementById('overlay').style.display=e.target.checked?'block':'none';show(selected);
</script></html>'''
    (output / '标注复核.html').write_text(document.replace('PAYLOAD', data), encoding='utf-8')


def write_contact_sheets(output, payload):
    directory = output / 'contact_sheets'
    directory.mkdir(exist_ok=True)
    font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 14)
    groups = [('train','训练候选', [e for e in payload['frames'] if e['role']=='train_candidate' and e['status']=='reviewed']),
              ('reserved','保留诊断', [e for e in payload['frames'] if e['role']=='reserved_diagnostic']),
              ('excluded','未进入训练', [e for e in payload['frames'] if e['status']!='reviewed'])]
    pages = []
    for prefix, caption, entries in groups:
        for start in range(0, len(entries), 9):
            subset = entries[start:start+9]
            canvas = Image.new('RGB', (816,180+514*((len(subset)+2)//3)), '#f7f9fc')
            draw = ImageDraw.Draw(canvas)
            draw.text((12,8), caption+' · 完整画面人工标注复核 · 数字表示类别编号', fill='#17243b', font=font)
            for index, category in enumerate(payload['classes']):
                draw.text((12+(index%3)*272,35+(index//3)*26), f'{category["id"]} {category["display_name"]}',
                          fill=COLORS[category['id']%len(COLORS)], font=font)
            for index, entry in enumerate(subset):
                tile = Image.new('RGB', (272,514), '#f7f9fc')
                image = Image.open(entry['image']).convert('RGB').resize((272,480))
                tile.paste(image,(0,34))
                ink = ImageDraw.Draw(tile)
                ink.text((6,6), f'{entry["source_time_seconds"]}秒 · {len(entry["objects"])}个参考框', fill='#17243b', font=font)
                for obj in entry['objects']:
                    x1,y1,x2,y2 = obj['bbox_xyxy']
                    color = COLORS[obj['class_id']%len(COLORS)]
                    ink.rectangle((x1/2,y1/2+34,x2/2,y2/2+34),outline=color,width=1)
                    ink.text((x1/2,max(34,y1/2+19)),str(obj['class_id']),fill=color,font=font)
                canvas.paste(tile,((index%3)*272,180+(index//3)*514))
            name = f'{prefix}_{start//9+1:02d}.jpg'
            canvas.save(directory/name,quality=94)
            pages.append({'caption':caption,'path':'contact_sheets/'+name})
    return pages


def build(config_path, output):
    if output.exists():
        raise ValueError('输出目录已存在，请保留历史版本并选择新目录')
    config = json.loads(config_path.read_text(encoding='utf-8'))
    reference = ROOT / config['reference_manifest']
    classes = json.loads(reference.read_text(encoding='utf-8'))['classes']
    validate_records(config['frames'], classes, config['reserved_source_times'])
    source_folder = ROOT / config['source_review_frames']
    metadata, rows = load_frames(source_folder)
    by_time = {float(row['time_s']): row for row in rows}
    for directory in ('images', 'annotations_voc', 'previews', 'training_ready/images', 'training_ready/labels',
                      'reserved_diagnostics/images', 'reserved_diagnostics/labels'):
        (output / directory).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(config_path, output / 'source_review_config.json')
    entries, accepted, diagnostic = [], [], []
    for record in sorted(config['frames'], key=lambda r: r['time']):
        if record['time'] not in by_time:
            raise ValueError('选定画面没有可信时间记录')
        row = by_time[record['time']]
        source = source_folder / row['image']
        with Image.open(source) as image:
            if image.size != (544, 960):
                raise ValueError('画面尺寸已变化，不能复用像素标注')
        image_path = output / 'images' / source.name
        shutil.copyfile(source, image_path)
        objects = []
        for index, (class_id, box) in enumerate(record['objects'], 1):
            x1, y1, x2, y2 = box
            objects.append({'source_object_index': index, 'class_id': class_id,
                            'class_name': classes[class_id]['name'], 'source_name': classes[class_id]['display_name'],
                            'bbox_xyxy': box, 'yolo_xywh': [(x1+x2)/1088, (y1+y2)/1920, (x2-x1)/544, (y2-y1)/960],
                            'occluded': class_id in record.get('occluded_classes', []),
                            'truncated': x1 == 0 or y1 == 0 or x2 == 544 or y2 == 960,
                            'annotation_origin': 'user_state_confirmed_assistant_box' if index in record.get('user_confirmed_objects', []) else 'assistant_manual_visual_review',
                            'component_state': 'plug_preassembled' if class_id == 1 else 'plug_and_nut_present' if class_id == 2 else None})
            objects[-1].update(record.get('object_metadata', {}).get(str(index), {}))
        entry = {'name': source.name, 'image': str(image_path.resolve()), 'image_sha256': sha256(source),
                 'source_frame': str(source.resolve()), 'source_frame_sha256': sha256(source),
                 'source_time_seconds': float(row['actual_time_s']), 'source_frame_idx': int(row['frame_idx']),
                 'width': 544, 'height': 960, 'phase': record['phase'], 'status': record['status'],
                 'role': record['role'], 'objects': objects, 'pending_regions': record.get('pending_regions', []),
                 'note': record.get('note', ''), 'context_objects': record.get('context_objects', []),
                 'held_objects': [], 'full_frame_coverage_reviewed': record['status'] == 'reviewed'}
        if any(o['annotation_origin'] == 'user_box' for o in objects):
            entry['annotation_origin'] = 'user_boxes_and_assistant_manual_review'
        if record.get('diagnostic_class_scope') is not None:
            entry['diagnostic_class_scope'] = record['diagnostic_class_scope']
            entry['full_frame_coverage_reviewed'] = len(record['diagnostic_class_scope']) == len(classes)
        entries.append(entry)
        render(entry, output / 'previews' / source.name)
        if entry['status'] != 'reviewed':
            continue
        write_voc(entry, output / 'annotations_voc' / (source.stem+'.xml'))
        subset = 'training_ready' if entry['role'] == 'train_candidate' else 'reserved_diagnostics'
        shutil.copyfile(source, output / subset / 'images' / source.name)
        lines = ''.join(str(obj['class_id'])+' '+' '.join(f'{v:.10f}' for v in obj['yolo_xywh'])+'\n' for obj in objects)
        (output / subset / 'labels' / (source.stem+'.txt')).write_text(lines, encoding='utf-8')
        if subset == 'training_ready':
            training_entry = dict(entry, image=str((output / subset / 'images' / source.name).resolve()))
            accepted.append(training_entry)
        else:
            diagnostic.append({'image': entry['image'], 'image_sha256': entry['image_sha256'],
                               'source_time_seconds': entry['source_time_seconds'],
                               'class_scope': record.get('diagnostic_class_scope', list(range(len(classes)))),
                               'objects': objects, 'note': record.get('diagnostic_note', '完整画面逐图核对；同录像且根据已知问题选择，不是独立测试集。')})
    counts = {'ready_train': len(accepted), 'reserved': len(diagnostic),
              'pending': sum(e['status'] == 'pending_identity' for e in entries),
              'rejected': sum(e['status'] == 'rejected_quality' for e in entries)}
    payload = {'schema_version': 1, 'source_video': metadata['source_video'], 'source_metadata': metadata,
               'annotation_config_sha256': sha256(config_path), 'reference_manifest_sha256': sha256(reference),
               'source_frames_csv_sha256': sha256(source_folder / 'frames.csv'), 'coordinate_policy': config['coordinate_policy'],
               'classes': classes, 'counts': counts, 'frames': entries, 'user_confirmations': config['user_confirmations'],
               'independent_test': False, 'sop_completion_inferred': False}
    (output / 'annotations.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    training = {'classes': classes, 'accepted': accepted, 'held': [], 'held_object_count': 0,
                'training_note': '完整画面标注候选；已人工核对，不含3张保留诊断、待确认或质量不合格画面；尚未以本批次训练。',
                'annotation_source_manifest': str((output / 'annotations.json').resolve()),
                'excluded_frames': [{'time': e['source_time_seconds'], 'status': e['status'], 'role': e['role']}
                                    for e in entries if not (e['status'] == 'reviewed' and e['role'] == 'train_candidate')]}
    (output / 'training_ready/manifest.json').write_text(json.dumps(training, ensure_ascii=False, indent=2), encoding='utf-8')
    (output / 'fullframe_diagnostics.json').write_text(json.dumps({'classes': classes, 'images': diagnostic,
        'role': 'same_recording_class_scoped_diagnostic', 'independent_test': False,
        'selection_note': '同录像、已知问题调试画面，之前反复用于模型比较，不能当独立验收。'}, ensure_ascii=False, indent=2), encoding='utf-8')
    with (output / 'index.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=['time_s','frame_idx','phase','role','status','boxes','image','xml'])
        writer.writeheader()
        for e in entries:
            writer.writerow({'time_s': e['source_time_seconds'], 'frame_idx': e['source_frame_idx'], 'phase': e['phase'],
                             'role': e['role'], 'status': e['status'], 'boxes': len(e['objects']), 'image': 'images/'+e['name'],
                             'xml': 'annotations_voc/'+Path(e['name']).stem+'.xml' if e['status'] == 'reviewed' else ''})
    write_gallery(output, payload)
    contact_pages = write_contact_sheets(output, payload)
    totals = Counter(obj['source_name'] for pair in accepted for obj in pair['objects'])
    lines = ['# 油箱完整画面标注', '',
             f'已逐图查看{len(entries)}张原画面；{counts["ready_train"]}张训练候选已完成标注，{counts["reserved"]}张诊断画面单独保留，{counts["pending"]}张待确认，{counts["rejected"]}张因工具严重模糊未进入训练。', '',
             '[打开可切换画面的标注核对页](标注复核.html) · [逐图索引](index.csv)', '',
             '保留原图比例，不使用局部裁剪放大或灰色遮盖。原3张用户图片与XML保持不变，只作为类别身份参考。新增框由助手逐图核对，用户已确认234秒前侧组件为接头＋堵头、尚未装螺母。264秒包装内为油位指示器，记录内部身份；不把包装袋当百洁布或当作指示器可见检测框。', '',
             '## 训练候选类别覆盖', '', '| 对象 | 标注框 |', '|---|---:|']
    for category in classes:
        lines.append(f'| {category["display_name"]} | {totals[category["display_name"]]} |')
    lines += ['', '## 全部标注缩略图', '']
    lines += [f'- [{page["caption"]} · 第{index}页]({page["path"]})' for index,page in enumerate(contact_pages,1)]
    lines += ['', '## 文件用途', '',
              '- `images`：全部原尺寸复核图片；`previews`：编号与中文类别核对图。',
              '- `annotations_voc`：仅已核对画面导出VOC XML，文件名与图片一一对应。',
              '- `training_ready`：仅已核对训练候选的原图、YOLO标签和清单；未启动本批训练。',
              '- `reserved_diagnostics`：186、248、334秒三张原图及诊断标签；核对范围以fullframe_diagnostics.json中的class_scope为准，不能混入训练。',
              '- `annotations.json`：所有框、核对状态、遮挡／截断标记、原时间与文件指纹；包含未导出的草稿。', '',
              '## 尚待确认及不合格画面', '']
    for e in entries:
        if e['status'] != 'reviewed':
            lines.append(f'- [{e["source_time_seconds"]}秒](previews/{e["name"]})：{e["note"]}')
    lines += ['', f'这批数据仍来自同一轮录像。目标类别共{len(classes)}类，以本版本类别清单为准；完全遮住或无法辨认的部件不凭工序顺序推断；帽子、平整工艺纸及普通开口扳手不属于目标类别。',
              '物体标注不证明工步完成、圈数或扭矩；正式验收仍需要另一轮完整录像。', '']
    (output / 'README.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'output': str(output.resolve()), 'counts': counts, 'train_boxes': sum(totals.values())}, ensure_ascii=False))
    return payload


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'config/object_fullframe_v1.json')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build(args.config, args.output)
