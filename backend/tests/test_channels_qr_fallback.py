"""回归测试：无 qrcode 第三方包时，纯 Python 内置二维码回退可在全平台正常出码。"""

from __future__ import annotations

import base64
import sys

from mica.channels.base import qr_svg_data_url


def test_qr_svg_data_url_pure_python_fallback_without_qrcode_pkg(monkeypatch):
    monkeypatch.setitem(sys.modules, "qrcode", None)
    monkeypatch.setitem(sys.modules, "qrcode.image.svg", None)

    samples = [
        "https://work.weixin.qq.com/ai/qc/auth?scode=abcdef1234567890&source=wecom-cli",
        "https://accounts.feishu.cn/oauth/v1/app/registration?device_code=dev_1234567890abcdef&from=mica&lang=zh-CN",
        "https://oapi.dingtalk.com/app/registration/verify?user_code=ABCD-EFGH&source=DING_DSH&sig=" + "x" * 90,
        "https://ilinkai.weixin.qq.com/qr?token=" + "a1b2c3d4" * 24,
    ]
    for url in samples:
        data_url = qr_svg_data_url(url)
        assert data_url.startswith("data:image/svg+xml;base64,"), f"empty or invalid QR for {url}"
        svg_text = base64.b64decode(data_url.split(",", 1)[1]).decode("ascii")
        assert svg_text.startswith("<svg ") and "<path " in svg_text and "</svg>" in svg_text
