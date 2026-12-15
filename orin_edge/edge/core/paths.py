"""项目路径：仓库根目录与常用子目录，所有模块统一从这里取路径。

职责：给出仓库内唯一的路径基准，避免各模块自行拼 `__file__` 或用相对路径。
输入输出：无入参；导出 `ROOT`（本文件往上三级，即仓库根目录）与 `DATA_DIR`（`ROOT/data`）。
边界：只做路径计算，不读文件、不建目录、不校验是否存在，也不含任何业务配置；
需要目录存在的地方由调用方自己判断。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / 'data'
