"""从边缘端拉取工位录像进“待标注收件箱”，人指定用途后再登记进录像登记表。

数据飞轮的 PC 一侧：边缘端的视频流服务（../orin_video）在取流的同时按墙钟切段录像，
录像段、段索引与 /recordings 接口都在视频流服务上（默认同主机 8781 端口，见 video_base）；
检测服务（8780）只负责轮记录。这里按轮结果挑出值得标的轮，只下载覆盖这些轮的录像段，
存进收件箱；人在收件箱里看过、指定训练／调参／测试用途后，才调用 video_registry.register
正式登记——登记表要求每段录像都有用途，收件箱就是“还没定用途”的地方。

挑哪些轮由调用方给出的 policy 决定：哪些结果全要（如 ng、review），ok 轮抽多少比例。
页面与命令行的缺省值见 app/station/recording.py 的 PULL_DEFAULTS（NG、待复核全要，OK 抽 10%，前后各留 5 秒）。
抽样按轮编号的哈希决定，同一轮重复拉取结果不变。

收件箱布局（platform_data/recordings_inbox/<工位>/）：
  <段文件名>.mkv、<段文件名>.frames.csv   从边缘端原样下载，不重新编码
  inbox.jsonl   只追加：type=segment 一段拉到了（指纹、墙钟起止、覆盖的轮及其在录像内的时间窗）；
                type=registered 这段已登记（用途、登记人）
录像内时间：第 n 帧的播放时间是 n / nominalFps，墙钟是 frames.csv 第 n 行（见边缘端录像模块说明）。
"""
import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
import urllib.error
import urllib.request

from app import protocol
from app.storage import DATA
from app.video import video_registry

INBOX = DATA / 'recordings_inbox'
MANIFEST = 'inbox.jsonl'
RESULTS = ('ok', 'ng', 'review')
SAFE_NAME = re.compile(r'[A-Za-z0-9_.-]+')
FRAME_LINE = re.compile(r'(\d+),(\d+\.\d{3})')
CHUNK = 1 << 20
# 视频流服务端口：与检测服务的 8780 同主机，部署时固定 8781；现场改过端口时用 ORIN_VIDEO_PORT 覆盖
VIDEO_PORT = int(os.environ.get('ORIN_VIDEO_PORT', '8781'))


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


# 挑轮与对段（纯函数） ---------------------------------------------------------
def check_policy(policy):
    """policy = {'results': 全要的结果列表, 'okFraction': ok 轮抽取比例 0~1}；不合法抛 ValueError。"""
    if not isinstance(policy, dict):
        raise ValueError('挑选规则必须是对象')
    results = policy.get('results')
    if not isinstance(results, (list, tuple)) or any(r not in RESULTS for r in results):
        raise ValueError(f'results 必须是 {RESULTS} 中的若干项')
    fraction = policy.get('okFraction')
    if fraction is None:
        raise ValueError('请填写 ok 轮的抽取比例 okFraction（0~1）')
    if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
        raise ValueError('okFraction 必须在 0 到 1 之间')
    return {'results': tuple(results), 'okFraction': float(fraction)}


def sampled(cycle_id, fraction):
    """按轮编号的哈希抽样：同一轮无论拉几次，抽中与否都一样。"""
    digest = hashlib.sha256(cycle_id.encode('utf-8')).digest()
    return int.from_bytes(digest[:8], 'big') / 2 ** 64 < fraction


def select_cycles(cycles, policy):
    """按规则挑轮：results 里的结果全要；ok 轮且不在 results 里时按 okFraction 抽。"""
    policy = check_policy(policy)
    chosen = []
    for cycle in cycles:
        result = cycle.get('result')
        if result in policy['results'] or (result == 'ok' and sampled(cycle['id'], policy['okFraction'])):
            chosen.append(cycle)
    return chosen


def wall(iso_text):
    return datetime.datetime.fromisoformat(iso_text).timestamp()


def cycle_window(cycle, margin_s):
    """轮的墙钟时间窗，前后各加 margin_s 秒（startedAt 只精确到秒，余量也盖住这点误差）。"""
    return wall(cycle['startedAt']) - margin_s, wall(cycle['endedAt']) + margin_s


def plan(cycles, segments, margin_s):
    """把挑中的轮对到录像段：返回 [{'segment': 段, 'cycles': [(轮, 墙钟窗)]}]，按段开始时间排序。

    一轮跨两段时两段都要；没有任何段覆盖的轮放进 missing（录像没开、被配额删了或段还没收尾）。
    """
    by_file, missing = {}, []
    for cycle in cycles:
        start, end = cycle_window(cycle, margin_s)
        hit = [s for s in segments if s['endWall'] >= start and s['startWall'] <= end]
        if not hit:
            missing.append(cycle)
        for segment in hit:
            by_file.setdefault(segment['file'], {'segment': segment, 'cycles': []})['cycles'].append((cycle, (start, end)))
    ordered = sorted(by_file.values(), key=lambda item: item['segment']['startWall'])
    return ordered, missing


def read_frames(text):
    """解析 frames.csv 文本 → [(帧号, 墙钟)]；格式不完整的行（断电截断）丢掉。"""
    rows = []
    for line in text.splitlines()[1:]:
        matched = FRAME_LINE.fullmatch(line)
        if matched:
            rows.append((int(matched.group(1)), float(matched.group(2))))
    return rows


def video_window(rows, nominal_fps, start_wall, end_wall):
    """墙钟窗 → 录像内的播放时间窗 [start_s, end_s]（按帧号 / nominalFps）；窗与本段不重叠返回 None。"""
    inside = [n for n, t in rows if start_wall <= t <= end_wall]
    if not inside:
        return None
    return [round(inside[0] / nominal_fps, 3), round(inside[-1] / nominal_fps, 3)]


# 网络 ---------------------------------------------------------------------
def edge_url(edge, station_id, suffix=''):
    return f'{edge.rstrip("/")}/api/edge/stations/{quote(station_id, safe="")}{suffix}'


def video_base(edge, port=None):
    """录像接口所在视频流服务地址：同主机、端口 8781（ORIN_VIDEO_PORT 或入参可覆盖）。"""
    parts = urlsplit(edge if '://' in edge else f'http://{edge}')
    host = parts.hostname or edge
    netloc = host if ':' not in host else f'[{host}]'      # IPv6 加方括号
    return f'{parts.scheme or "http"}://{netloc}:{int(port or VIDEO_PORT)}'


def video_url(video, station_id, suffix=''):
    return f'{video.rstrip("/")}/api/video/stations/{quote(station_id, safe="")}{suffix}'


def fetch_cycles(edge, station_id, since, until, token=None, get=protocol.get, page=500):
    """从边缘端取 [since, until] 内开始的实时轮记录（边缘端按新到旧分页，翻到早于 since 为止）。"""
    found, offset = [], 0
    while True:
        query = urlencode({'sources': 'live', 'limit': page, 'offset': offset})
        data = get(edge_url(edge, station_id, f'/cycles?{query}'), token=token)
        batch = data.get('cycles', [])
        for cycle in batch:
            started = wall(cycle['startedAt'])
            if (since is None or started >= since) and (until is None or started <= until):
                found.append(cycle)
        offset += len(batch)
        if not batch or offset >= data.get('total', 0) or (since is not None and wall(batch[-1]['startedAt']) < since):
            return list(reversed(found))


def fetch_segments(video, station_id, start, end, token=None, get=protocol.get):
    """从视频流服务取录像段索引；video 是视频流服务地址（见 video_base）。"""
    query = urlencode({k: v for k, v in (('start', start), ('end', end)) if v is not None})
    return get(video_url(video, station_id, f'/recordings?{query}'), token=token)['segments']


def download(url, dest, expected_bytes, token=None, opener=urllib.request.urlopen, timeout=60):
    """下载到 dest：先写 dest.part，断了下次从已下的位置用 Range 续传；大小对上边缘端索引才改名。"""
    dest = Path(dest)
    part = dest.with_name(dest.name + '.part')
    have = part.stat().st_size if part.exists() else 0
    if have > expected_bytes:
        part.unlink()
        have = 0
    if have < expected_bytes:
        headers = {'Range': f'bytes={have}-'} if have else {}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        request = urllib.request.Request(url, headers=headers)
        try:
            with opener(request, timeout=timeout) as response:
                if have and getattr(response, 'status', 206) != 206:
                    have = 0                      # 对端不支持续传：从头来
                with part.open('ab' if have else 'wb') as handle:
                    for chunk in iter(lambda: response.read(CHUNK), b''):
                        handle.write(chunk)
        except urllib.error.HTTPError as error:
            raise ValueError(f'下载 {dest.name} 失败：边缘端返回 {error.code}') from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ValueError(f'下载 {dest.name} 中断（已下 {part.stat().st_size if part.exists() else 0} 字节，'
                             f'再拉一次会续传）：{getattr(error, "reason", error)}') from error
    size = part.stat().st_size
    if size != expected_bytes:
        raise ValueError(f'{dest.name} 大小 {size} 与边缘端索引的 {expected_bytes} 不符，再拉一次会续传')
    part.replace(dest)
    return dest


# 收件箱 -------------------------------------------------------------------
def inbox_dir(station_id, root=INBOX):
    if not SAFE_NAME.fullmatch(station_id or ''):
        raise ValueError('无效的工位标识')
    return Path(root) / station_id


def read_manifest(folder):
    path = Path(folder) / MANIFEST
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def append_manifest(folder, record):
    with (Path(folder) / MANIFEST).open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + '\n')


def inbox(station_id, root=INBOX):
    """收件箱里的段（拉到的顺序），带 registered（已登记的那条记录或 None）。"""
    records = read_manifest(inbox_dir(station_id, root))
    registered = {r['file']: r for r in records if r.get('type') == 'registered'}
    return [{**r, 'registered': registered.get(r['file'])} for r in records if r.get('type') == 'segment']


def pull(edge, station_id, policy, margin_s, since=None, until=None, token=None, root=INBOX,
         get=protocol.get, opener=urllib.request.urlopen, video=None):
    """按规则从边缘端拉录像进收件箱，返回 {'pulled', 'skipped', 'missing', 'cycles'} 摘要。

    参数：edge 检测服务地址（取轮记录）；video 视频流服务地址（取录像与段索引），空则按
    edge 主机 + 8781 推导；policy 见 check_policy；margin_s 每轮前后多留的秒数；since/until 只看
    这段时间内开始的轮（Unix 秒，可空）；token 边缘端的 SOP_EDGE_TOKEN；get/opener 可注入测试。
    已在收件箱里的段跳过；下载失败抛 ValueError，已下完的段保留，再拉一次只补缺的。
    """
    policy = check_policy(policy)
    if type(margin_s) not in (int, float) or margin_s < 0:
        raise ValueError('margin_s 必须是非负数（秒）')
    video = (video or video_base(edge)).rstrip('/')
    folder = inbox_dir(station_id, root)
    folder.mkdir(parents=True, exist_ok=True)
    cycles = select_cycles(fetch_cycles(edge, station_id, since, until, token, get), policy)
    if not cycles:
        return {'pulled': [], 'skipped': [], 'missing': [], 'cycles': 0}
    start = min(cycle_window(c, margin_s)[0] for c in cycles)
    end = max(cycle_window(c, margin_s)[1] for c in cycles)
    work, missing = plan(cycles, fetch_segments(video, station_id, start, end, token, get), margin_s)
    have = {r['file'] for r in read_manifest(folder) if r.get('type') == 'segment'}
    pulled, skipped = [], []
    for item in work:
        segment = item['segment']
        if not (SAFE_NAME.fullmatch(segment['file']) and SAFE_NAME.fullmatch(segment['frames'])):
            raise ValueError(f'边缘端给出的段文件名不合法：{segment["file"]}')
        if segment['file'] in have:
            skipped.append(segment['file'])
            continue
        frames_path = folder / segment['frames']
        frames_text = None
        frames_url = video_url(video, station_id, f'/recordings/{quote(segment["frames"])}')
        request_headers = {'Authorization': f'Bearer {token}'} if token else {}
        try:
            with opener(urllib.request.Request(frames_url, headers=request_headers), timeout=60) as response:
                frames_text = response.read().decode('utf-8')
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ValueError(f'取 {segment["frames"]} 失败：{getattr(error, "reason", error)}') from error
        frames_path.write_bytes(frames_text.encode('utf-8'))
        download(video_url(video, station_id, f'/recordings/{quote(segment["file"])}'),
                 folder / segment['file'], segment['bytes'], token, opener)
        rows = read_frames(frames_text)
        covered = []
        for cycle, (w0, w1) in item['cycles']:
            covered.append({'id': cycle['id'], 'result': cycle.get('result'), 'endReason': cycle.get('endReason'),
                            'startedAt': cycle['startedAt'], 'endedAt': cycle['endedAt'],
                            'videoWindow': video_window(rows, segment['nominalFps'], w0, w1)})
        record = {'type': 'segment', 'station': station_id, 'edge': edge.rstrip('/'), 'video': video,
                  'file': segment['file'],
                  'frames': segment['frames'], 'sha256': video_registry.file_sha256(folder / segment['file']),
                  'bytes': segment['bytes'],
                  'startWall': segment['startWall'], 'endWall': segment['endWall'], 'start': segment.get('start'),
                  'end': segment.get('end'), 'nominalFps': segment['nominalFps'], 'size': segment.get('size'),
                  'cycles': covered, 'policy': {**policy, 'results': list(policy['results']), 'marginS': margin_s},
                  'pulledAt': now()}
        append_manifest(folder, record)
        pulled.append(segment['file'])
    return {'pulled': pulled, 'skipped': skipped, 'missing': [c['id'] for c in missing], 'cycles': len(cycles)}


def register(station_id, file, purpose, by, source, lineage=(), root=INBOX, registry=video_registry.REGISTRY,
             project_root=None):
    """把收件箱里的一段登记进录像登记表（用途必填），并在收件箱记一笔；返回登记表条目。

    source 是工位绑定里的视频源 id（如 station40-camera）。测试用途受训练谱系约束（见 video_registry）。
    """
    folder = inbox_dir(station_id, root)
    entry = next((r for r in inbox(station_id, root) if r['file'] == file), None)
    if entry is None:
        raise KeyError(file)
    if entry['registered']:
        raise ValueError(f'{file} 已登记为{video_registry.PURPOSES.get(entry["registered"]["purpose"])}')
    cycles = '、'.join(f"{c['id']}({c['result']})" for c in entry['cycles'])
    note = f'边缘端录像 {entry["station"]} {entry["start"]} 至 {entry["end"]}；覆盖轮：{cycles}'
    kwargs = {'path': registry} if project_root is None else {'path': registry, 'root': project_root}
    registered = video_registry.register(folder / file, source, by, note=note, purpose=purpose, lineage=lineage,
                                         **kwargs)
    append_manifest(folder, {'type': 'registered', 'file': file, 'sha256': registered['sha256'], 'purpose': purpose,
                             'by': by.strip(), 'at': now()})
    return registered


def main(argv=None):
    """命令行：python -m app.video.edge_recordings pull --edge http://<边缘端>:8780 --station station40 ..."""
    import argparse
    import os
    from app.station.recording import PULL_DEFAULTS
    parser = argparse.ArgumentParser(description='从边缘端拉取工位录像进待标注收件箱')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('pull', help='按轮结果挑段下载')
    p.add_argument('--edge', required=True, help='检测服务地址，如 http://192.168.1.20:8780')
    p.add_argument('--video', help='视频流服务地址（录像所在），默认 --edge 同主机 8781 端口')
    p.add_argument('--station', required=True)
    p.add_argument('--results', default=','.join(PULL_DEFAULTS['results']), help='全要的轮结果，逗号分隔（ok/ng/review）')
    p.add_argument('--ok-fraction', type=float, default=PULL_DEFAULTS['okFraction'], help='ok 轮抽取比例 0~1')
    p.add_argument('--margin', type=float, default=PULL_DEFAULTS['marginS'], help='每轮前后多留的秒数')
    p.add_argument('--since', help='只看这之后开始的轮（ISO 时间，如 2026-12-15T08:00:00+08:00）')
    p.add_argument('--until', help='只看这之前开始的轮（ISO 时间）')
    p.add_argument('--root', type=Path, default=INBOX)
    args = parser.parse_args(argv)
    summary = pull(args.edge, args.station,
                   {'results': [r for r in args.results.split(',') if r], 'okFraction': args.ok_fraction},
                   args.margin, wall(args.since) if args.since else None, wall(args.until) if args.until else None,
                   os.environ.get('SOP_EDGE_TOKEN') or None, args.root, video=args.video)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
