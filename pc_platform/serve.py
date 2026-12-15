"""SOP PC 管理平台：工序编排与发布、工程离线验证、工单与模型下发、异常记录与报表。

模型训练、工序编排全部在这里完成；Orin 只做模型部署、TensorRT 转换、实时推理与本地
判定；看板只显示 Orin 上报的结果。下发入口是本服务的 `/api/stations/<id>/...`，
Orin 地址由 `--edge 工位=http://主机:端口` 指定；下发工位时同一份内容也发到看板，
看板地址由 `--board http://主机:端口` 指定（也可在页面上保存）。

    python serve.py --host 0.0.0.0 --edge station40=http://192.168.1.20:8780 --board http://192.168.1.10:8766
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'backend'))

from app.api import main  # noqa: E402

if __name__ == '__main__':
    main()
