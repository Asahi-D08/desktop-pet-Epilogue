from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

try:
    from PIL import Image, ImageFilter
except ImportError:  # 旧版便携包没带 Pillow 时退回 Qt 自带缩放
    Image = None  # type: ignore[assignment]


@lru_cache(maxsize=32)
def load_scaled_image(path: str, max_width: int, max_height: int) -> QImage:
    """按物理像素等比缩放立绘。Qt 的平滑缩放接近面积平均，大倍率缩小时线稿会发虚，
    这里用 Lanczos，缩小较多时再轻微锐化。"""
    if Image is None:
        return QImage(path).scaled(
            max_width, max_height, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
    with Image.open(path) as source:
        image = source.convert("RGBA")
    scale = min(max_width / image.width, max_height / image.height)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    if scale < 0.75:
        # 在预乘 alpha 下锐化，否则透明边缘外的颜色会被拉进来，轮廓多一圈亮边。
        image = image.convert("RGBa").filter(ImageFilter.UnsharpMask(radius=0.8, percent=60, threshold=1)).convert("RGBA")
    data = image.tobytes("raw", "RGBA")
    return QImage(data, image.width, image.height, image.width * 4, QImage.Format.Format_RGBA8888).copy()
