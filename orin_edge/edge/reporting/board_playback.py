"""读取看板当前录像回放进度，让 Orin 录像识别从看板正在播的位置开始并跟随快进。"""
import json
import urllib.request
from urllib.parse import quote


class BoardPlayback:
    def __init__(self, board_url, timeout=1.0):
        self.base = board_url.rstrip('/') if board_url else None
        self.timeout = timeout

    def state(self, station_id):
        """返回看板回放状态；看板不可达或返回异常时返回 None（调用方按默认从头播）。"""
        if not self.base:
            return None
        url = f'{self.base}/api/board/stations/{quote(station_id, safe="")}/playback'
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:
                data = json.loads(response.read().decode('utf-8'))
        except Exception:
            return None
        return data if isinstance(data, dict) else None
