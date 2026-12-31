"""把 PC 上已发布的工艺、工位绑定和换型结果下发到工位与看板。

PC 负责工序编排与换型配置：草稿校验、成对发布、在回归集上做影子对比；
边缘端负责采集、推理与判定。下发只传已发布版本的内容与工位模板，不传录像、
权重和相机账号；边缘端缺少该工位时按模板自动创建，已有工位只更新上线版本。
同一份内容也送到看板，看板据此列出工位、显示边缘端实际上线的版本；看板失败
只记一条异常，不回滚已经成功的边缘端下发。
断网时边缘端按本地已发布版本继续判定，PC 恢复后再下发即可。

下发由 PC 工程端的“更多 → 工位、工单与模型下发”页触发（`POST /api/stations/<id>/push`）；
边缘端地址与看板地址只在 PC 上维护（启动参数 --edge、--board，或页面上保存）。
"""
from urllib.parse import quote

import app.configs
from app.station import connections, stations
from app.protocol import get as protocol_get, post
from app.video import video_registry


def parse_edges(entries):
    """--edge 工位=URL 列表 → {工位: URL}。"""
    found = {}
    for entry in entries or ():
        station_id, separator, url = str(entry).partition('=')
        if not separator or not app.configs.SAFE_ID.fullmatch(station_id) \
                or not url.startswith(('http://', 'https://')):
            raise ValueError(f'边缘端地址须写成 工位=http://主机:端口：{entry}')
        found[station_id] = url.rstrip('/')
    return found


def payload(station, configs=app.configs.CONFIG_ROOT, by='', note='', target=None):
    """要下发的版本内容，加上人与说明；看板可指定目标，缺省用 PC 工位当前指针。"""
    if target is not None:
        try:
            target = {k: {'id': str(target[k]['id']), 'version': int(target[k]['version'])}
                      for k in ('recipe', 'binding')}
        except (KeyError, TypeError, ValueError):
            raise ValueError('下发目标需要 recipe 与 binding 的 id 和 version')
        station = {**station, 'deploy': target}
        problems = stations.errors(station, configs)
        if problems:
            raise ValueError('不能下发：' + '；'.join(problems))
    recipe, binding = stations.published(station, configs)
    # 工位模板只用于边缘端上首次自动创建；已有工位的现场视频源与运行参数不被覆盖。
    template = {k: v for k, v in station.items() if k != 'deploy'}
    return {'recipe': recipe, 'binding': binding, 'station': template, 'by': by, 'note': note}


def video_path(source):
    """录像源在 PC 本机的文件路径；不是录像源、未登记或文件不在本机时返回 None。"""
    if not isinstance(source, dict) or source.get('kind') != 'file' or not source.get('video'):
        return None
    try:
        entry = video_registry.find(source['video'])
        path = video_registry.video_file(entry) if entry is not None else None
    except (OSError, ValueError, KeyError):
        return None
    return path.resolve() if path is not None and path.is_file() else None


def with_video_path(body):
    """给下发副本的录像源附带 PC 本机路径；看板离线兜底与同机边缘端回放可直接使用。"""
    station = body.get('station') or {}
    path = video_path(station.get('source'))
    if path is None:
        return body
    return {**body, 'station': {**station, 'source': {**station['source'], 'videoPath': str(path)}}}


def board_payload(body):
    """给看板的副本：录像源附带 PC 本机路径，看板离线兜底时优先直接播放。"""
    return with_video_path(body)


def push(configs, edges, station_id, by, note='', token=None, poster=None, timeout=30, target=None,
         board=None, board_poster=None):
    """把指定（或当前上线）的工艺与绑定下发到边缘端，并同步一份到看板。

    边缘端失败不移动 PC 上线指针，但仍把工位配置与录像同步到看板（保证看板回放不受边缘端
    异常影响），随后抛错并注明是否已同步看板；看板失败只返回 boardError，不影响边缘端的结果。
    """
    by = str(by or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置边缘端地址，可在“工位、工单与模型下发”页填写，或用 --edge {station_id}=http://主机:端口')
    station = stations.load(station_id, configs)
    body = payload(station, configs, by, note, target)
    source = station.get('source') or {}
    path = video_path(source)
    edge_body = body
    if path is not None:
        try:
            connections.upload_edge_video(base, source['video'], path, token=token, timeout=timeout,
                                          source=f'station:{station_id}', by=by)
        except (ValueError, OSError):
            # 旧版边缘端没有录像上传接口或上传中断：保留其正在运行的原有录像源，
            # 避免下发新指纹后回放源找不到文件报错；看板仍使用本次选中的新录像
            try:
                current = protocol_get(f'{base}/api/edge/stations/{quote(station_id, safe="")}',
                                       token=token, timeout=timeout)
                old_source = current.get('source') if isinstance(current, dict) else None
                live_state = ((current.get('live') or {}).get('state') if isinstance(current, dict) else None)
                # 只有边缘端当前回放源是正常运行的才保留；若已在报错，发送新源让操作员选回可播录像
                if isinstance(old_source, dict) and old_source.get('kind') == 'file' \
                        and old_source.get('video') and live_state != 'error':
                    edge_body = {**body, 'station': {**body['station'], 'source': old_source}}
            except (ValueError, OSError):
                pass
    edge_error, result = None, None
    try:
        result = (poster or post)(f'{base}/api/edge/stations/{quote(station_id, safe="")}/config',
                                  token=token, payload=with_video_path(edge_body), timeout=timeout)
    except ValueError as error:
        edge_error = str(error)
    target = {k: {'id': body[k]['id'], 'version': body[k]['version']} for k in ('recipe', 'binding')}
    if edge_error is None and station['deploy'] != target:
        stations.save({**station, 'deploy': target}, configs)
    board_result, board_error = None, None
    if board:
        try:
            board_result = connections.push(board, station_id, board_payload(body),
                                            poster=board_poster or poster, timeout=timeout)
            source = station.get('source') or {}
            path = video_path(source)
            if path is not None:
                try:
                    video = connections.upload_video(board, source['video'], path)
                    board_result = {**(board_result or {}), 'video': video}
                except (OSError, ValueError, KeyError) as error:
                    board_error = f'录像上传看板失败：{error}'
        except ValueError as error:
            board_error = str(error)
    if edge_error is not None:
        suffix = '（已同步看板）' if board_result and not board_error else ''
        hint = ''
        if '已存在且内容不同' in edge_error:
            hint = '；边缘端上已有同版本号但内容不同（可能从别处同步过），请在 PC 发布下一个版本后再下发'
        raise ValueError(f'{edge_error}{suffix}{hint}')
    return {'pushed': target, 'edge': result, 'board': board_result, 'boardError': board_error}
