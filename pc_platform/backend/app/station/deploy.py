"""把 PC 上已发布的工艺、工位绑定和换型结果下发到工位与看板。

PC 负责工序编排与换型配置：草稿校验、成对发布、在回归集上做影子对比；
Orin 负责采集、推理与判定。下发只传已发布版本的内容与工位模板，不传录像、
权重和相机账号；Orin 缺少该工位时按模板自动创建，已有工位只更新上线版本。
同一份内容也送到看板，看板据此列出工位、显示 Orin 实际上线的版本；看板失败
只记一条异常，不回滚已经成功的 Orin 下发。
断网时 Orin 按本地已发布版本继续判定，PC 恢复后再下发即可。

下发由 PC 工程端的“更多 → 工位、工单与模型下发”页触发（`POST /api/stations/<id>/push`）；
Orin 地址与看板地址只在 PC 上维护（启动参数 --edge、--board，或页面上保存）。
"""
from urllib.parse import quote

import app.configs
from app.station import connections, stations
from app.protocol import post


def parse_edges(entries):
    """--edge 工位=URL 列表 → {工位: URL}。"""
    found = {}
    for entry in entries or ():
        station_id, separator, url = str(entry).partition('=')
        if not separator or not app.configs.SAFE_ID.fullmatch(station_id) \
                or not url.startswith(('http://', 'https://')):
            raise ValueError(f'Orin 地址须写成 工位=http://主机:端口：{entry}')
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
    # 工位模板只用于 Orin 上首次自动创建；已有工位的现场视频源与运行参数不被覆盖。
    template = {k: v for k, v in station.items() if k != 'deploy'}
    return {'recipe': recipe, 'binding': binding, 'station': template, 'by': by, 'note': note}


def push(configs, edges, station_id, by, note='', token=None, poster=None, timeout=30, target=None,
         board=None, board_poster=None):
    """把指定（或当前上线）的工艺与绑定下发到 Orin，并同步一份到看板。

    Orin 失败直接抛错（整次下发失败）；看板失败只返回 boardError，不影响 Orin 的结果。
    """
    by = str(by or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写，或用 --edge {station_id}=http://主机:端口')
    station = stations.load(station_id, configs)
    body = payload(station, configs, by, note, target)
    result = (poster or post)(f'{base}/api/edge/stations/{quote(station_id, safe="")}/config',
                              token=token, payload=body, timeout=timeout)
    target = {k: {'id': body[k]['id'], 'version': body[k]['version']} for k in ('recipe', 'binding')}
    if station['deploy'] != target:
        stations.save({**station, 'deploy': target}, configs)
    board_result, board_error = None, None
    if board:
        try:
            board_result = connections.push(board, station_id, body, poster=board_poster or poster, timeout=timeout)
        except ValueError as error:
            board_error = str(error)
    return {'pushed': target, 'edge': result, 'board': board_result, 'boardError': board_error}
