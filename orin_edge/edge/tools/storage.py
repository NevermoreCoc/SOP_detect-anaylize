"""platform_data/ 下的运营数据读写（不进 git）：轮记录、部署登记、工单、模型转换与关键帧。

目录布局见 edge/records/cycles.py。本模块只提供时间戳、JSON / JSONL 的读写，以及 Windows 上
文件被短暂占用时的重试，不含任何业务判断与统计。

判定结论只由 edge/judging/kernel.py 产生，这里只负责落盘与读回；配置、视频与历史登记
的真实来源在 config/ 与 examples/，不写这里。
"""
import datetime
import json
import time
from pathlib import Path

from edge.tools.paths import ROOT
from edge.tools.settings import SETTINGS

DATA = ROOT / 'platform_data'


def now():
    """当前墙上时间，带时区的 ISO 字符串（秒精度），作为各类记录的时间戳。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def windows_retry(action, attempts=None, pause=None):
    """执行 action，遇到 PermissionError 时短暂退避后重试。

    Windows 上“正在被替换的文件无法打开、正在被打开的文件无法替换”，这类占用通常只持续
    几毫秒（杀毒、索引、另一个进程刚读完），所以这里用重试代替直接失败。本机调试也允许
    用 Windows 路径跑测试，逻辑一视同仁。

    action 是无参可调用对象；attempts / pause 缺省取 config/local/.env 的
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
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    # 用 open 而不是 Path.write_text(newline=...)：Orin 上是 Python 3.8，write_text 还不支持 newline 参数
    with open(tmp, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    windows_retry(lambda: tmp.replace(path))


def read_json(path):
    """读回一个 JSON 文件。

    文件不存在抛 FileNotFoundError，内容不是合法 JSON 抛 json.JSONDecodeError；
    都不在这里吞掉，由调用方决定是报错还是按缺省值处理。
    """
    return json.loads(windows_retry(lambda: Path(path).read_text(encoding='utf-8')))


def append_line(path, record):
    """把一条记录追加成一行 JSON（LF 结尾）；父目录不存在就建。

    文件末尾是断电留下的半行时先补换行，避免新记录与残行粘在一起。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    broken = False
    if path.exists() and path.stat().st_size:
        with open(path, 'rb') as handle:
            handle.seek(-1, 2)
            broken = handle.read(1) != b'\n'
    with open(path, 'a', encoding='utf-8', newline='\n') as handle:
        handle.write(('\n' if broken else '') + json.dumps(record, ensure_ascii=False) + '\n')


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
