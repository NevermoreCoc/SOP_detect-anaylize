"""platform_data/ 下的运营数据读写（不进 git）：轮记录、部署登记、工单、模型转换与关键帧。

目录布局见 edge/records/cycles.py。本模块只提供 JSON / JSONL 的读写，以及 Windows 上
文件被短暂占用时的重试，不含任何业务判断与统计。

判定结论只由 edge/core/kernel.py 产生，这里只负责落盘与读回；配置、视频与历史登记
的真实来源在 config/、examples/ 与 data/，不写这里。
"""
import json
import time
from pathlib import Path

from edge.core.paths import ROOT
from edge.settings import SETTINGS

DATA = ROOT / 'platform_data'


def windows_retry(action, attempts=None, pause=None):
    """执行 action，遇到 PermissionError 时短暂退避后重试。

    Windows 上“正在被替换的文件无法打开、正在被打开的文件无法替换”，这类占用通常只持续
    几毫秒（杀毒、索引、另一个进程刚读完），所以这里用重试代替直接失败。本机调试也允许
    用 Windows 路径跑测试，逻辑一视同仁。

    action 是无参可调用对象；attempts / pause 缺省取 config/settings.json 的
    storage.retryAttempts 与 storage.retryPauseS（缺项用默认值）。
    返回 action 的返回值；最后一次仍失败则重新抛出 PermissionError，
    其他异常不重试、直接向上抛。
    """
    tuning = SETTINGS['storage']
    attempts = tuning['retryAttempts'] if attempts is None else attempts
    pause = tuning['retryPauseS'] if pause is None else pause
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(pause)


def write_json(path, data):
    """把 data 以 UTF-8、两空格缩进、LF 行尾写成 JSON，返回 None。

    先写同名 .tmp 再原子替换：这样读方永远看不到写了一半的文件，进程被中断也不会
    留下半个 JSON。替换那一步交给 windows_retry，规避 Windows 上的短暂占用。
    data 无法被 json 序列化时抛 TypeError；文件一直被占用则抛 PermissionError。
    """
    tmp = Path(path).with_suffix(Path(path).suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    windows_retry(lambda: tmp.replace(path))


def read_json(path):
    """读回一个 JSON 文件。

    文件不存在抛 FileNotFoundError，内容不是合法 JSON 抛 json.JSONDecodeError；
    都不在这里吞掉，由调用方决定是报错还是按缺省值处理。
    """
    return json.loads(windows_retry(lambda: Path(path).read_text(encoding='utf-8')))


def read_jsonl(path):
    """逐行读 JSONL，返回字典列表。

    文件不存在时返回空列表（历史登记可能还没建）；空行跳过；
    任意一行不是合法 JSON 就抛 json.JSONDecodeError，不静默丢行。
    """
    path = Path(path)
    if not path.exists():
        return []
    text = windows_retry(lambda: path.read_text(encoding='utf-8'))
    return [json.loads(line) for line in text.splitlines() if line.strip()]
