"""看板本机录像库：PC 下发时上传离线录像，看板独立播放，不依赖 PC 与 Orin 在线。"""
import re
from pathlib import Path

SAFE_SHA = re.compile(r'^[0-9a-fA-F]{8,64}$')


class VideoStore:
    def __init__(self, data_root):
        self.root = Path(data_root) / 'videos'

    def safe_sha(self, sha):
        text = str(sha or '')
        if not SAFE_SHA.fullmatch(text):
            raise ValueError('录像指纹不合法')
        return text.lower()

    def path(self, sha):
        return self.root / f'{self.safe_sha(sha)}.video'

    def list(self):
        """本机已有的录像：指纹、大小、存入时间，新的在前。"""
        found = [(p, p.stat()) for p in self.root.glob('*.video') if SAFE_SHA.fullmatch(p.stem)]
        return [{'sha': p.stem, 'bytes': s.st_size, 'savedAt': int(s.st_mtime)}
                for p, s in sorted(found, key=lambda x: -x[1].st_mtime) if s.st_size > 0]

    def has(self, sha):
        try:
            path = self.path(sha)
        except ValueError:
            return False
        return path.is_file() and path.stat().st_size > 0
