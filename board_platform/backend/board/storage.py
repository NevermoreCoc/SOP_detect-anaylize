"""看板数据在磁盘上的位置与读取工具（不入库）。

Layout under platform_data/:
  stations/<station>/   轮记录与关键帧（见 board/records/cycles.py）
"""
import json
import time
from pathlib import Path

from board.core.paths import ROOT

DATA = ROOT / 'platform_data'


def windows_retry(action, attempts=50, pause=0.01):
    """Run action, retrying briefly on PermissionError: on Windows a file being replaced
    cannot be opened, and a file open for reading cannot be replaced, for a moment."""
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(pause)


def read_json(path):
    return json.loads(windows_retry(lambda: Path(path).read_text(encoding='utf-8')))


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    text = windows_retry(lambda: path.read_text(encoding='utf-8'))
    return [json.loads(line) for line in text.splitlines() if line.strip()]
