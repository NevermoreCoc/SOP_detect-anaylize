"""视频管理：可复用的相机源清单（供工位下发时选择）。

存 platform_data/cameras.json（不入库），每条记录只描述一路相机源：
id、名称、备注与一份与工位 source 完全一致的 source 段。工位第 2 步从这份清单里
选一路相机源，直接写回该工位的 source；校验口径复用 stations.source_errors，
保证选出来的源与边缘端端接受的一致。
"""
import json
import re
import threading
from pathlib import Path

import app.configs
from app.station import stations

LOCK = threading.RLock()
SLUG = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
KINDS = ('rtsp', 'mvs', 'usb', 'file')
CONNECTION_KEYS = ('protocol', 'host', 'port', 'channel', 'stream', 'username', 'transport', 'decoder', 'codec',
                   'credentials', 'url', 'video', 'serial', 'device', 'width', 'height', 'fps', 'exposureUs',
                   'gain', 'exposureAuto', 'gainAuto', 'fourcc')


def _read(path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def _clean_source(source):
    """只保留非空字段，与工位 source 的落盘口径一致。"""
    if not isinstance(source, dict):
        raise ValueError('source 必须是对象')
    return {k: v for k, v in source.items() if v is not None and v != ''}


def _clean_connection(connection):
    """连接信息只保存页面回填用的字段；密码永远不写进 cameras.json。"""
    if not isinstance(connection, dict):
        return None
    cleaned = {}
    for key in CONNECTION_KEYS:
        value = connection.get(key)
        if value is None or value == '' or not isinstance(value, (str, int, float, bool)):
            continue
        cleaned[key] = value.strip() if isinstance(value, str) else value
    return cleaned or None


def _next_id(existing):
    for n in range(1, 10000):
        found = f'camera-{n}'
        if found not in existing:
            return found
    raise ValueError('相机源太多，无法生成编号')


class CameraCatalog:
    """相机源清单：按 id 增删改查。"""

    def __init__(self, path):
        self.path = Path(path)
        self.secrets_path = self.path.parent / 'camera_secrets.json'
        self.lock = threading.RLock()

    def records(self):
        found = _read(self.path).get('cameras')
        return found if isinstance(found, list) else []

    def _secrets(self):
        found = _read(self.secrets_path).get('secrets')
        return found if isinstance(found, dict) else {}

    def secret(self, camera_id):
        """本机保存的相机密码（只在 PC 预览时使用，不写进 source、不返回页面）。"""
        found = self._secrets().get(camera_id)
        return found if isinstance(found, dict) else None

    def _decorate(self, record, secrets=None):
        secrets = self._secrets() if secrets is None else secrets
        found = secrets.get(record.get('id')) or {}
        return {**record, 'hasPassword': bool(found.get('password'))}

    def list(self):
        secrets = self._secrets()
        found = sorted(self.records(), key=lambda r: (r.get('name') or '', r.get('id') or ''))
        return [self._decorate(r, secrets) for r in found]

    def get(self, camera_id):
        record = next((r for r in self.records() if r.get('id') == camera_id), None)
        return self._decorate(record) if record else None

    def save(self, data):
        """新增或按 id 更新一条相机源；返回保存后的记录。"""
        data = dict(data or {})
        name = str(data.get('name') or '').strip()
        if not name:
            raise ValueError('请填写相机源名称')
        source = _clean_source(data.get('source'))
        if source.get('kind') not in KINDS:
            raise ValueError(f'相机源类型必须是 {KINDS} 之一')
        problems = stations.source_errors(source)
        if problems:
            raise ValueError('；'.join(problems))
        note = str(data.get('note') or '').strip()
        with self.lock:
            document = _read(self.path)
            entries = document.get('cameras') if isinstance(document.get('cameras'), list) else []
            camera_id = str(data.get('id') or '').strip()
            if camera_id and not SLUG.fullmatch(camera_id):
                raise ValueError('相机源编号只能含字母、数字、- 和 _')
            if not camera_id:
                camera_id = _next_id({r.get('id') for r in entries})
            existing = next((r for r in entries if r.get('id') == camera_id), None)
            record = {'id': camera_id, 'name': name, 'note': note, 'source': source}
            connection = _clean_connection(data.get('connection')) if 'connection' in data else \
                (existing or {}).get('connection')
            if connection:
                record['connection'] = connection
            replaced = False
            for index, entry in enumerate(entries):
                if entry.get('id') == camera_id:
                    entries[index] = record
                    replaced = True
                    break
            if not replaced:
                entries.append(record)
            document['cameras'] = entries
            _write(self.path, document)
            self._save_secret(camera_id, data)
        return self._decorate(record)

    def _save_secret(self, camera_id, data):
        """密码单独存 camera_secrets.json；编辑时留空表示保持原密码，clearPassword 清除。"""
        secrets = self._secrets()
        password = data.get('password')
        changed = False
        if isinstance(password, str) and password != '':
            secrets[camera_id] = {'password': password}
            changed = True
        elif data.get('clearPassword') and camera_id in secrets:
            secrets.pop(camera_id, None)
            changed = True
        if changed:
            _write(self.secrets_path, {'secrets': secrets})

    def delete(self, camera_id):
        with self.lock:
            document = _read(self.path)
            entries = document.get('cameras') if isinstance(document.get('cameras'), list) else []
            kept = [r for r in entries if r.get('id') != camera_id]
            if len(kept) == len(entries):
                raise KeyError(f'相机源 {camera_id}')
            document['cameras'] = kept
            _write(self.path, document)
            secrets = self._secrets()
            if camera_id in secrets:
                secrets.pop(camera_id, None)
                _write(self.secrets_path, {'secrets': secrets})
