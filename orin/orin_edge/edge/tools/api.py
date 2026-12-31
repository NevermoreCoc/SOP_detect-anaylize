"""Orin 工位端接口（/api/edge/...）：工位、轮记录、工单、操作员、模型、控制与实时数据。

挂在边缘服务里，只对外提供本机自己产出的东西：工位状态、本地轮记录（供 PC 断网回填）、
工单与操作员、模型下发、控制指令、MJPEG 画面与结构化实时结果，以及工位录像（供 PC 拉取标注）。

约定：路由抛 ValueError 表示参数或配置不合法（应用层映射成 400），抛 KeyError 表示工位、
轮记录、关键帧之类找不到（映射成 404）。判定结论来自 edge/judging/kernel.py，本模块只读不判；
人工复核、合规统计与看板页面属于 PC / 看板端，不在这里。
"""
import asyncio
import datetime
import hashlib
import json
import logging
import os
import re
from pathlib import Path

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response, StreamingResponse

import edge.tools.config
from edge.tools.paths import ROOT
from edge.records.cycles import SOURCES
from edge.tools.settings import SETTINGS
from edge.station import model_library, models, stations, workorders
from edge.station.deploy import receive

DEFAULT_SOURCES = ('live',)
VERSION_FILE = 'VERSION.json'
VIDEO_SHA = re.compile(r'^[0-9a-f]{64}$')
log = logging.getLogger('edge.tools.api')


def code_version(root=ROOT):
    """本机代码的发布版本：读 <root>/VERSION.json（edge/tools/apply_update.py 写入），去掉文件清单。

    返回 {"commit", "subject", "committedAt", "builtAt", "deployedAt", ...}；没有经发布脚本部署过
    （手工拷贝、开发机）时返回 {"commit": None}，文件损坏时额外带 error，不抛异常。
    """
    path = Path(root) / VERSION_FILE
    if not path.exists():
        return {'commit': None}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return {'commit': None, 'error': f'{VERSION_FILE} 读取失败：{exc}'}
    return {key: value for key, value in data.items() if key != 'files'}


def notice(live, station_id, kind, message, **fields):
    """PC / 看板下发类操作的结果通知：写日志，并发布到该工位的事件总线。

    事件会同时到达本机 SSE / WebSocket 与看板上报，PC 侧不必轮询就能看到
    “谁在什么时候做了什么、结果如何”。live 为 None（只读落盘数据的场景）时只写日志。
    通知在操作成功之后调用，失败不影响已经生效的结果。
    """
    log.info('%s %s%s：%s', station_id, kind, f'（{fields["by"]}）' if fields.get('by') else '', message)
    if live is None:
        return
    live.hub(station_id).publish({'type': kind, 'station': station_id, 'message': message, **fields})   # 不指定 sources 时只给实时识别产出的轮记录，不含回放来源


def parse_sources(value):
    """把 sources 查询参数解析成来源元组。

    value 是逗号分隔的来源名，合法取值见 edge.records.cycles.SOURCES；缺省或空串时取
    DEFAULT_SOURCES。返回保持书写顺序的来源元组。

    来源为空或含未知名称时抛 ValueError（应用层映射成 400）——宁可报错，也不要拼错后
    静默返回空数据，让 PC 误以为该工位没有轮记录。
    """
    chosen = tuple(s for s in (value or ','.join(DEFAULT_SOURCES)).split(',') if s)
    unknown = [s for s in chosen if s not in SOURCES]
    if unknown or not chosen:
        raise ValueError(f'sources 只能是 {SOURCES} 的组合')
    return chosen


def edge_router(cycle_store, configs=edge.tools.config.CONFIG_ROOT, live=None, code_root=ROOT,
                video_store=None, video_registry=None):
    """构造 /api/edge 路由并返回 APIRouter。

    cycle_store 提供轮记录与部署登记的读写；configs 是已发布配置的根目录；live 是实时
    运行时（LiveManager），不传时只暴露“看已落盘数据”的路由，离线查看与测试走这条路。
    code_root 是读取 VERSION.json 的代码根目录（构造路由时读一次），测试时可换成临时目录。
    录像文件与录像列表已归视频流服务（../orin_video），本服务不再提供 /recordings。

    函数自身不抛异常，问题都留到请求期抛出，再由应用层统一映射成 400 / 404。
    """
    router = APIRouter(prefix='/api/edge')

    async def body(request):
        """读取请求体并确认是 JSON 对象，返回 dict。

        PC 与看板都可能发出空体、非 JSON 或数组，这里统一抛中文的 ValueError（→ 400），
        后面每个路由就不用各自再写一遍解析与判类型。
        """
        try:
            data = await request.json()
        except Exception:
            raise ValueError('请求内容不是有效的 JSON')
        if not isinstance(data, dict):
            raise ValueError('请求内容必须是对象')
        return data

    def station_view(station_id):
        """组装工位视图：配置本身 + 校验问题 + 最近一次部署，live 存在时再附加实时状态。

        工位不存在抛 KeyError（→ 404），标识或文件内容不合法抛 ValueError（→ 400），
        都来自 stations.load / stations.errors。
        """
        station = stations.load(station_id, configs)
        deployments = cycle_store.deployments(station_id)
        # 配置文件里的 _comments 是给人看的注释，不进接口返回（看板与 PC 不需要）
        view = {key: value for key, value in station.items() if not key.startswith('_')}
        view.update({'errors': stations.errors(station, configs),
                     'lastDeployment': deployments[-1] if deployments else None})
        if live is not None:
            view['live'] = live.status(station_id)
        return view

    def merged(station_id, sources):
        """先确认工位存在（否则 KeyError → 404），再按来源合并轮记录，按开始时间升序返回。"""
        stations.load(station_id, configs)
        return cycle_store.cycles(station_id, sources)

    # 进程启动时读一次：报的是“正在运行的代码”的版本。发布脚本先换文件再重启，
    # 若每次请求现读，旧进程也会报新提交号，健康检查就分不出是否真的重启成功
    running_version = code_version(code_root)

    @router.get('/version')
    def version():
        """GET /api/edge/version：正在运行的代码的发布版本（提交号、部署时间），远程更新后的健康检查看它。"""
        return running_version

    @router.get('/stations')
    def list_stations():
        """GET /api/edge/stations：全部工位的视图，返回 {"stations": [...]}。"""
        return {'stations': [station_view(s) for s in stations.list_ids(configs)]}

    @router.get('/stations/{station_id}')
    def get_station(station_id: str):
        """GET /api/edge/stations/{station_id}：单个工位视图；工位不存在抛 KeyError → 404。"""
        return station_view(station_id)

    @router.put('/stations/{station_id}/deploy')
    async def deploy(station_id: str, request: Request):
        """PUT /api/edge/stations/{station_id}/deploy：本机直接切换上线版本并热重载运行时。

        请求体需 recipe、binding 各带 id 与 version，另需 by（操作人，不能为空），可选 note。
        先按改后的配置整体校验，有问题就整条拒绝（ValueError → 400），不做部分生效——
        半套版本上线会让轮记录的追溯对不上。通过后写工位文件、追加一条部署登记，
        再在后台线程里重载该工位运行时。返回刷新后的工位视图。
        """
        data = await body(request)
        station = stations.load(station_id, configs)
        try:
            target = {k: {'id': str(data[k]['id']), 'version': int(data[k]['version'])} for k in ('recipe', 'binding')}
        except (KeyError, TypeError, ValueError):
            raise ValueError('需要 recipe 与 binding 的 id 和 version')
        if not str(data.get('by') or '').strip():
            raise ValueError('请填写操作人')
        changed = {**station, 'deploy': target}
        problems = stations.errors(changed, configs)
        if problems:
            raise ValueError('；'.join(problems))
        stations.save(changed, configs)
        cycle_store.add_deployment(station_id, 'deploy', target, data['by'].strip(), data.get('note', ''))
        if live is not None:
            await run_in_threadpool(live.reload, station_id)
        message = (f"已上线：工艺 {target['recipe']['id']} v{target['recipe']['version']}，"
                   f"绑定 {target['binding']['id']} v{target['binding']['version']}")
        notice(live, station_id, 'deploy_changed', message, by=data['by'].strip(), **target)
        return {**station_view(station_id), 'message': message}

    @router.post('/stations/{station_id}/config')
    async def receive_config(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/config：接收 PC 编排、换型的结果。

        请求体是 PC 下发的工艺与绑定内容，落地后直接上线（版本只增不改，同版本不同内容
        会被拒）。落地与校验在 edge/station/deploy.py 里做，放到线程池执行以免阻塞事件循环。
        返回工位视图，并附 written（写入了哪些版本）与 created（新建了哪些版本）。
        """
        data = await body(request)
        received = await run_in_threadpool(receive, cycle_store, station_id, data, configs, live)
        deployed = received['station']['deploy']
        written = sum(1 for item in received['written'] if item['written'])
        updated = received.get('updated') or []
        message = (f"已接收 PC 下发并上线：工艺 {deployed['recipe']['id']} v{deployed['recipe']['version']}，"
                   f"绑定 {deployed['binding']['id']} v{deployed['binding']['version']}；"
                   f"新写入 {written} 个版本文件"
                   + (f"；更新工位配置 {', '.join(updated)}" if updated else ''))
        notice(live, station_id, 'config_received', message, by=str(data.get('by') or ''),
               written=received['written'], created=received['created'], deploy=deployed, updated=updated)
        return {**station_view(station_id), 'written': received['written'], 'created': received['created'],
                'updated': updated, 'message': message}

    @router.get('/stations/{station_id}/deployments')
    def deployments(station_id: str):
        """GET /api/edge/stations/{station_id}/deployments：部署与启动登记，按时间升序。"""
        stations.load(station_id, configs)
        return {'deployments': cycle_store.deployments(station_id)}

    @router.get('/stations/{station_id}/cycles')
    def list_cycles(station_id: str, sources: str = None, limit: int = 200, offset: int = 0):
        """GET /api/edge/stations/{station_id}/cycles：本地轮记录，新的在前。

        这就是边缘侧给 PC 的离线缓存：PC 断网期间产生的轮记录先落本机，恢复后再回填。
        查询参数：sources（逗号分隔来源，见 parse_sources）、limit（默认 200，夹在 1~2000）、
        offset（默认 0，负数按 0）。返回 {"total": 过滤后总条数, "cycles": 本页记录}。
        来源非法抛 ValueError → 400，工位不存在抛 KeyError → 404。
        """
        chosen = merged(station_id, parse_sources(sources))
        chosen.reverse()   # cycle_store 按开始时间升序返回，PC 侧要“最新的在前”
        return {'total': len(chosen), 'cycles': chosen[max(offset, 0):max(offset, 0) + max(min(limit, 2000), 1)]}

    @router.get('/stations/{station_id}/cycles/{cycle_id}')
    def get_cycle(station_id: str, cycle_id: str):
        """GET /api/edge/stations/{station_id}/cycles/{cycle_id}：按 id 取一条轮记录。

        工位不存在或轮记录找不到都抛 KeyError → 404。
        """
        stations.load(station_id, configs)
        return cycle_store.find(station_id, cycle_id)

    @router.get('/stations/{station_id}/workorder')
    def get_workorder(station_id: str, limit: int = 50):
        """GET /api/edge/stations/{station_id}/workorder：当前工单、历史工单与操作员。

        查询参数 limit 为历史条数（默认 50，夹在 1~1000）。
        """
        stations.load(station_id, configs)
        return {'current': workorders.current(cycle_store, station_id),
                'history': workorders.history(cycle_store, station_id, max(min(limit, 1000), 1)),
                'operator': workorders.operator(cycle_store, station_id)}

    @router.post('/stations/{station_id}/workorder')
    async def activate_workorder(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/workorder：接收 PC 下发的工单。

        只切换本机已发布的工艺／模型版本（没给版本就沿用当前上线版本），这样断网时也能
        继续按本地版本判定；请求体不合法或版本不存在抛 ValueError → 400。
        返回新工单记录与刷新后的工位视图。
        """
        record = await run_in_threadpool(workorders.activate, cycle_store, station_id, await body(request), configs,
                                         live)
        message = (f"工单 {record['number']} 已生效：工艺 {record['recipe']['id']} v{record['recipe']['version']}，"
                   f"绑定 {record['binding']['id']} v{record['binding']['version']}")
        notice(live, station_id, 'workorder_activated', message, by=record['by'], number=record['number'],
               product=record.get('product'), batch=record.get('batch'), recipe=record['recipe'],
               binding=record['binding'])
        return {'workorder': record, 'station': station_view(station_id), 'message': message}

    @router.get('/workorders')
    def list_workorders():
        """GET /api/edge/workorders：全部工位的当前工单。"""
        return {'workorders': [{'station': station_id, 'current': workorders.current(cycle_store, station_id)}
                               for station_id in stations.list_ids(configs)]}

    @router.get('/stations/{station_id}/operator')
    def get_operator(station_id: str):
        """GET /api/edge/stations/{station_id}/operator：当前操作员。"""
        stations.load(station_id, configs)
        return {'operator': workorders.operator(cycle_store, station_id)}

    @router.post('/stations/{station_id}/operator')
    async def set_operator(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/operator：设置当前操作员。

        请求体不合法抛 ValueError → 400；返回操作员记录与刷新后的工位视图。
        """
        record = await run_in_threadpool(workorders.set_operator, cycle_store, station_id, await body(request), configs)
        message = f"操作员已设为 {record['id']}" + (f"（{record['name']}）" if record.get('name') else '')
        notice(live, station_id, 'operator_changed', message, by=record.get('by'), operator=record)
        return {'operator': record, 'station': station_view(station_id), 'message': message}

    @router.get('/stations/{station_id}/models/conversion')
    def model_conversion(station_id: str):
        """GET /api/edge/stations/{station_id}/models/conversion：当前模型转换任务与最近 20 条历史。"""
        stations.load(station_id, configs)
        return {'conversion': models.current(cycle_store, station_id),
                'history': models.history(cycle_store, station_id, 20)}

    @router.get('/models')
    def library_models():
        """GET /api/edge/models：独立模型库里每条权重的任务、来源与 engine 转换状态。

        PC 的“模型管理”上传后轮询这里：state 为 done 且 engines 里有对应输入尺寸，
        说明本机已经能在工位绑定引用该指纹时直接复用，不必再下发一次权重。
        """
        return {'models': model_library.status()}

    @router.get('/models/{sha}')
    def library_model(sha: str):
        """GET /api/edge/models/{sha}：单个指纹在模型库里的记录；没有收到过抛 KeyError → 404。"""
        if not model_library.SHA256.fullmatch(sha.lower()):
            raise ValueError('sha256 必须是 64 位十六进制')
        info = model_library.load(sha.lower())
        if info is None:
            raise KeyError(sha)
        return {'model': info}

    @router.post('/models')
    async def receive_library_model(request: Request):
        """POST /api/edge/models：把 PC 上传的 .pt（base64）存进独立模型库并导出 engine。

        不需要工位绑定先引用这个指纹：模型库只负责把权重转成本机可用的 engine，
        之后哪个工位用它由 PC 下发的绑定决定。指纹、文件名或内容不合法抛 ValueError → 400。
        """
        data = await body(request)
        info = await run_in_threadpool(model_library.receive, data, root=ROOT)
        message = f"模型 {info['filename']} 已收到，engine 转换任务 {info['job']}：{info['state']}"
        log.info(message)
        return {'model': info, 'message': message}

    @router.post('/models/convert')
    async def convert_library_model(request: Request):
        """POST /api/edge/models/convert：对模型库里已有的权重（含手动拷贝的 pt）触发一次转换。

        参数：sha256（.pt 指纹）、可选 name/onnxSha256（匹配手动拷贝的文件，例如只拷了 onnx 时按名称找）；
        没有 manifest 的手动文件会先补登记再转换。返回 {'model': 转换记录, 'message'}。
        异常：找不到文件、或只有 ONNX 缺少 .pt 时抛 ValueError → 400。
        """
        data = await body(request)
        record = model_library.locate(data.get('sha256') or '', data.get('name') or '',
                                      data.get('onnxSha256') or '', root=ROOT)
        if record is None:
            raise ValueError('模型库里没有找到这个模型的文件，请先把 .pt 或 .onnx 拷贝到 Orin')
        if not (record.get('files') or {}).get('pt'):
            raise ValueError('这个模型在 Orin 上只有 ONNX，缺少 .pt 权重，无法转换；请把 .pt 一起拷过来')
        info = await run_in_threadpool(model_library.start_convert, record['sha256'], root=ROOT)
        message = f"模型 {info.get('filename') or info.get('name')} 已开始转换：{info.get('state')}"
        log.info(message)
        return {'model': info, 'message': message}

    @router.delete('/models/{sha}')
    def delete_library_model(sha: str):
        """DELETE /api/edge/models/{sha}：删掉模型库里的权重与 engine。

        仍被已发布工位绑定引用时拒绝（400）：engine 可能正被工位使用，要先在 PC 里解除
        对象占用并下发新版本；模型库里没有这个指纹时按幂等处理，返回空 removed。
        """
        result = model_library.delete(sha)
        log.info('模型库删除 %s：%s', sha[:12], '、'.join(result['removed']) or '（本来就没有）')
        return result

    @router.post('/stations/{station_id}/models')
    async def receive_model(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/models：接收 PC 下发的 .pt（base64）与 sha256。

        sha256 必须与工位绑定登记的指纹一致（所以引用它的绑定要先下发），engine 在本机
        生成；转换失败时保留旧 engine，任务只记失败回执，避免换模型打断产线。
        参数缺失、指纹不符或转换失败抛 ValueError → 400。返回转换任务。
        """
        data = await body(request)
        job = await run_in_threadpool(models.receive, cycle_store, station_id, data, configs=configs, live=live)
        message = (f"模型 {job['models'][0] if job.get('models') else job['file']} 已接收，"
                   f"转换任务 {job['id']}：{job['state']}（进度与失败原因见 /models/conversion）")
        notice(live, station_id, 'model_received', message, by=job.get('by'), job=job['id'], sha256=job['sha256'],
               filename=job['file'])
        return {'conversion': job, 'message': message}

    @router.get('/stations/{station_id}/cycles/{cycle_id}/keyframes/{name}')
    def keyframe(station_id: str, cycle_id: str, name: str):
        """GET .../cycles/{cycle_id}/keyframes/{name}：取一张关键帧 JPEG。

        只接受 .jpg、不含路径分隔符、不以点开头的文件名，并交给 keyframe_dir 再校验轮编号，
        挡住目录穿越（不合法抛 ValueError → 400）；文件不存在抛 KeyError → 404。
        """
        if not name.endswith('.jpg') or '/' in name or '\\' in name or name.startswith('.'):
            raise ValueError('无效的关键帧名')
        path = Path(cycle_store.keyframe_dir(station_id, cycle_id)) / name
        if not path.exists():
            raise KeyError(name)
        return FileResponse(path, media_type='image/jpeg')

    def video_path_of(sha):
        return Path(video_store) / f'{sha}.video' if video_store is not None else None

    @router.head('/videos/{sha}')
    def video_exists(sha: str):
        """HEAD /api/edge/videos/{sha}：本机是否已有该指纹的录像（PC 下发前先问，避免重复传）。"""
        path = video_path_of(sha) if VIDEO_SHA.match(sha) else None
        return Response(status_code=200 if path is not None and path.is_file() else 404)

    @router.post('/videos/{sha}')
    async def upload_video(sha: str, request: Request, source: str = '', by: str = '', note: str = ''):
        """POST /api/edge/videos/{sha}：PC 把离线录像流式传到 Orin 本机并写入录像登记表。

        校验流内容的 sha256 与路径一致；登记表里没有该指纹时追加一条绝对路径条目，供回放源直接读取。
        """
        if not VIDEO_SHA.match(sha):
            raise ValueError('录像指纹须是 64 位小写十六进制')
        if video_store is None:
            raise ValueError('本机没有配置录像存储目录')
        folder = Path(video_store)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f'upload-{sha[:12]}-{os.getpid()}.tmp'
        digest, size = hashlib.sha256(), 0
        try:
            with tmp.open('wb') as handle:
                async for chunk in request.stream():
                    if chunk:
                        handle.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            if size <= 0:
                raise ValueError('录像文件为空')
            if digest.hexdigest() != sha:
                raise ValueError('录像内容与指纹不一致')
            final = folder / f'{sha}.video'
            tmp.replace(final)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        if video_registry is not None:
            try:
                registry = Path(video_registry)
                data = json.loads(registry.read_text(encoding='utf-8')) if registry.is_file() else \
                    {'schemaVersion': 'sop.video_registry.v1', 'videos': []}
                videos = data.setdefault('videos', [])
                if not any(v.get('sha256') == sha for v in videos):
                    videos.append({'sha256': sha, 'path': str(final), 'source': source or 'pushed',
                                   'registeredBy': by or 'PC', 'registeredAt': datetime.date.today().isoformat(),
                                   'note': note or 'PC 下发录像'})
                    tmp_reg = registry.with_suffix('.json.tmp')
                    with tmp_reg.open('w', encoding='utf-8', newline='\n') as handle:
                        json.dump(data, handle, ensure_ascii=False, indent=2)
                        handle.write('\n')
                    tmp_reg.replace(registry)
            except (OSError, ValueError) as error:
                log.warning('录像 %s 已上传，但写登记表失败：%s', sha, error)
        return {'sha': sha, 'exists': True, 'bytes': size}

    if live is not None:
        live_routes(router, live, configs)
    return router


def live_routes(router, live, configs):
    """在已建好的 router 上追加实时运行时路由（只有传入 live 时才调用）。

    这些路由依赖进程内的实时状态（取流、采样、判定、画面），单独拆出来是为了让
    “只看落盘数据”的场景不必持有运行时。
    """
    @router.get('/stations/{station_id}/live')
    def live_status(station_id: str):
        """GET /api/edge/stations/{station_id}/live：实时状态快照；工位不存在抛 KeyError → 404。"""
        stations.load(station_id, configs)
        return live.status(station_id)

    @router.post('/stations/{station_id}/live/start')
    async def live_start(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/live/start：开始实时识别。

        请求体可省略；给了就取 by 作为发起人，缺省记作“看板”。启动失败时抛
        KeyError（工位不存在 → 404）或 ValueError（配置或视频源有问题 → 400）。
        """
        data = await request.json() if await request.body() else {}
        by = (data or {}).get('by', '看板')
        status = await run_in_threadpool(live.start, station_id, by)
        message = f'实时识别已启动（发起人：{by}）'
        notice(live, station_id, 'live_action', message, action='start', by=by)
        return {**status, 'message': message}

    @router.post('/stations/{station_id}/live/stop')
    def live_stop(station_id: str):
        """POST /api/edge/stations/{station_id}/live/stop：停止实时识别，取流与预览一并停止。"""
        result = live.stop(station_id)
        message = '实时识别已停止'
        notice(live, station_id, 'live_action', message, action='stop')
        return {**result, 'message': message}

    @router.post('/stations/{station_id}/live/reload')
    def live_reload(station_id: str):
        """POST /api/edge/stations/{station_id}/live/reload：重新读工位配置并重建运行时。

        换版本、改视频源之后调用；工位不存在抛 KeyError → 404。
        """
        result = live.reload(station_id)
        message = '运行时已重载（重新读取工位配置与已发布版本）'
        notice(live, station_id, 'live_action', message, action='reload')
        return {**result, 'message': message}

    @router.post('/stations/{station_id}/cycle')
    async def cycle_action(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/cycle：把请求体里的 action 转给运行时的轮次操作。

        请求体必须是 JSON（解析失败由 FastAPI 直接拒绝）。
        """
        data = await request.json()
        action = (data or {}).get('action')
        result = await run_in_threadpool(live.request, station_id, action)
        message = f'轮次操作 {action} 已生效'
        notice(live, station_id, 'cycle_action', message, action=action)
        return {**(result or {}), 'message': message}

    @router.post('/stations/{station_id}/control')
    async def control_action(station_id: str, request: Request):
        """POST /api/edge/stations/{station_id}/control：人工控制指令。

        请求体需 action，取值 start（开始一轮）/ pause / resume / reset / skip / capture /
        clear_cache，各自语义见 StationRuntime.control——暂停只停采样与判定、reset 丢弃
        未结束轮不写记录、skip 按人工观察注入等，具体口径由工位与工艺配置决定。
        缺 action 抛 ValueError → 400。
        """
        data = await request.json() if await request.body() else {}
        action = str((data or {}).get('action') or '').strip()
        if not action:
            raise ValueError('请指明 action')
        result = await run_in_threadpool(live.control, station_id, action, data or {})
        message = f'控制指令 {action} 已执行'
        notice(live, station_id, 'control', message, action=action, by=(data or {}).get('by'))
        return {**(result or {}), 'message': message}

    @router.get('/stations/{station_id}/events')
    async def events(station_id: str, request: Request):
        """GET /api/edge/stations/{station_id}/events：SSE 事件流。

        先补发最近一次状态（看板刚连上就有画面可显示），之后持续推送事件总线里的事件。
        超过 api.eventTimeoutS 没有事件就发一行注释作为保活，避免代理把空闲连接掐掉。
        返回 text/event-stream 流式响应；工位不存在抛 KeyError → 404。
        """
        stations.load(station_id, configs)
        hub = live.hub(station_id)
        entry = hub.subscribe()

        async def stream():
            try:
                if hub.last_state:
                    yield sse(hub.last_state)
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(entry[1].get(), timeout=SETTINGS['api']['eventTimeoutS'])
                    except asyncio.TimeoutError:
                        yield ': keepalive\n\n'
                        continue
                    yield sse(event)
            finally:
                # 断线（或生成器被关掉）必须摘掉订阅，否则事件队列会一直堆积
                hub.unsubscribe(entry)
        return StreamingResponse(stream(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @router.websocket('/stations/{station_id}/ws')
    async def ws_events(websocket: WebSocket, station_id: str):
        """WebSocket /api/edge/stations/{station_id}/ws：结构化结果链路（设计.md 4.3）。

        与 SSE 同一事件源；看板断线重连后先收到当前状态。工位不存在时先回一条 error
        再以 1008 关闭（此时已 accept，不能靠 HTTP 状态码表达失败）。
        """
        await websocket.accept()
        try:
            stations.load(station_id, configs)
        except (KeyError, ValueError) as error:
            await websocket.send_json({'type': 'error', 'error': str(error)})
            await websocket.close(code=1008)
            return
        hub = live.hub(station_id)
        entry = hub.subscribe()
        try:
            if hub.last_state:
                await websocket.send_json(hub.last_state)
            while True:
                try:
                    event = await asyncio.wait_for(entry[1].get(), timeout=SETTINGS['api']['eventTimeoutS'])
                except asyncio.TimeoutError:
                    await websocket.send_json({'type': 'keepalive'})
                    continue
                await websocket.send_json(event)
        except WebSocketDisconnect:   # 看板断开不影响判定，运行时照常产出
            pass
        finally:
            hub.unsubscribe(entry)

    @router.get('/stations/{station_id}/preview.jpg')
    def preview_jpg(station_id: str):
        """GET .../stations/{station_id}/preview.jpg：最近一帧 JPEG 快照。

        给不想维持长连接的看板刷新用；还没出画面时抛 KeyError → 404。
        加 no-store 是为了让浏览器每次都真去取，不缓存旧帧。
        """
        hub = live.hub(station_id)
        if hub.jpeg is None:
            raise KeyError('还没有实时画面')
        return Response(hub.jpeg, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    @router.get('/stations/{station_id}/preview.mjpg')
    async def preview_mjpg(station_id: str, request: Request):
        """GET .../stations/{station_id}/preview.mjpg：MJPEG 连续画面。

        只在帧序号变化时推一帧：运行时按自己的节奏产帧，这里轮询共享内存里的最新图，
        重复发送同一帧只会白占带宽。工位不存在抛 KeyError → 404。
        """
        stations.load(station_id, configs)
        hub = live.hub(station_id)

        async def stream():
            seq = -1
            while not await request.is_disconnected():
                if hub.jpeg is not None and hub.jpeg_seq != seq:
                    seq, data = hub.jpeg_seq, hub.jpeg
                    yield mjpeg_part(data)
                await asyncio.sleep(0.005)
        return StreamingResponse(stream(), media_type='multipart/x-mixed-replace; boundary=frame',
                                 headers={'Cache-Control': 'no-store'})


def sse(event):
    """把事件 dict 编成一帧 SSE 文本（`data: <json>` 后接空行）；中文原样输出不转义。"""
    return f'data: {json.dumps(event, ensure_ascii=False)}\n\n'


def mjpeg_part(data):
    """把一帧 JPEG 字节包成 multipart 分片，boundary 与 preview_mjpg 的声明保持一致。"""
    return b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(data)).encode() + b'\r\n\r\n' + \
        data + b'\r\n'
