"""本机屏幕/窗口自动化底层（仅标准库 + xdotool/scrot，可选 tesseract）。

不依赖 PIL / numpy / cv2：
- ``read_png`` / ``write_png`` 纯 Python 解码/编码 8 位 RGB/RGBA PNG；
- ``pixel_stats`` 计算相对区域内按钮的颜色统计（灰度/彩色/绿色占比），用于无 OCR 时的状态识别；
- ``find_window`` / ``activate_and_maximize`` / ``screenshot`` / ``click_relative`` 封装 xdotool、scrot；
- ``TesseractOcr`` 在系统装有 tesseract 时启用，缺失时返回 None 由调用方回退像素识别。

只操作已登录客户端自身的界面（复用现有登录态），不读取、不复制任何 cookie/token/凭据文件。
"""
from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DISPLAY = ":1"

# 子进程超时（秒）：xdotool/scrot/xprop 单次命令、截图、OCR。慢机器可用环境变量
# AICH_COMMAND_TIMEOUT / AICH_SCREENSHOT_TIMEOUT / AICH_OCR_TIMEOUT 覆盖（非法取值回退默认）。
COMMAND_TIMEOUT = 10.0
SCREENSHOT_TIMEOUT = 15.0
OCR_TIMEOUT = 20.0


def _timeout(name: str, default: float) -> float:
    raw = os.environ.get(f"AICH_{name}_TIMEOUT")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


_LAST_ERROR = threading.local()


def last_error() -> str | None:
    """本线程最近一次 ``_run`` 的失败原因：``timeout`` / ``spawn_failed``；成功或正常非零退出为 None。"""
    return getattr(_LAST_ERROR, "value", None)


def clear_last_error() -> None:
    _LAST_ERROR.value = None


# ---- PNG 读写（纯标准库） ----------------------------------------------------
@dataclass
class PngImage:
    width: int
    height: int
    pixels: bytearray  # RGB, 每像素 3 字节

    def crop(self, box: tuple[int, int, int, int]) -> "PngImage":
        """按像素裁剪 (x1, y1, x2, y2)，自动夹紧到图像范围内。"""
        x1, y1, x2, y2 = box
        x1 = max(0, min(self.width, int(x1)))
        y1 = max(0, min(self.height, int(y1)))
        x2 = max(x1, min(self.width, int(x2)))
        y2 = max(y1, min(self.height, int(y2)))
        out = bytearray()
        stride = self.width * 3
        for y in range(y1, y2):
            start = y * stride + x1 * 3
            out.extend(self.pixels[start : start + (x2 - x1) * 3])
        return PngImage(x2 - x1, y2 - y1, out)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def read_png(path: str | os.PathLike[str]) -> PngImage:
    """读取非隔行 8 位 RGB/RGBA PNG（scrot 截图即此格式）。损坏或不支持时抛 ValueError。"""
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"不是 PNG 文件：{path}")
    pos = 8
    width = height = 0
    color_type = -1
    idat = bytearray()
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                raise ValueError(f"仅支持 8 位非隔行 RGB/RGBA PNG（bit_depth={bit_depth}, color_type={color_type}）")
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if not width or not height:
        raise ValueError(f"PNG 缺少 IHDR：{path}")
    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    raw = zlib.decompress(bytes(idat))
    if len(raw) < (stride + 1) * height:
        raise ValueError("PNG 数据不完整")
    prev = bytearray(stride)
    pixels = bytearray(width * height * 3)
    out_pos = 0
    for y in range(height):
        row_start = y * (stride + 1)
        filt = raw[row_start]
        line = bytearray(raw[row_start + 1 : row_start + 1 + stride])
        if filt == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, up, up_left)) & 0xFF
        elif filt != 0:
            raise ValueError(f"不支持的 PNG 过滤器：{filt}")
        if bpp == 3:
            pixels[out_pos : out_pos + stride] = line
            out_pos += stride
        else:
            for x in range(width):
                # 保留 RGB，丢弃 alpha（界面截图均为不透明）
                pixels[out_pos : out_pos + 3] = line[x * 4 : x * 4 + 3]
                out_pos += 3
        prev = line
    return PngImage(width, height, pixels)


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)


def write_png(path: str | os.PathLike[str], image: PngImage) -> Path:
    """写出无过滤 RGB PNG，供 tesseract 裁剪识别或测试使用。"""
    stride = image.width * 3
    raw = bytearray()
    for y in range(image.height):
        raw.append(0)
        raw.extend(image.pixels[y * stride : (y + 1) * stride])
    payload = b"\x89PNG\r\n\x1a\n"
    payload += _chunk(b"IHDR", struct.pack(">IIBBBBB", image.width, image.height, 8, 2, 0, 0, 0))
    payload += _chunk(b"IDAT", zlib.compress(bytes(raw), 6))
    payload += _chunk(b"IEND", b"")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return target


def _clamp_box(box: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = box
    return (max(0, min(width, x1)), max(0, min(height, y1)), max(0, min(width, x2)), max(0, min(height, y2)))


def relative_box(region: Iterable[float], width: int, height: int) -> tuple[int, int, int, int]:
    """把相对比例区域 (x1, y1, x2, y2) 换算成像素盒子，夹紧到图像范围。"""
    x1, y1, x2, y2 = [float(v) for v in region]
    return _clamp_box((round(x1 * width), round(y1 * height), round(x2 * width), round(y2 * height)), width, height)


def resolve_box(region: Any, width: int, height: int) -> tuple[int, int, int, int]:
    """解析区域：比例列表 (x1, y1, x2, y2)，或锚定像素盒子
    ``{"anchor": "top-center", "box": [x1, y1, x2, y2]}``（box 为相对锚点的像素偏移）。
    用于侧栏/居中弹窗/右上角卡片等固定像素布局，窗口宽度变化时仍能命中。
    """
    if isinstance(region, dict):
        anchor = str(region.get("anchor", "top-left"))
        box = region.get("box")
        origins = {
            "top-left": (0.0, 0.0),
            "top-center": (width / 2.0, 0.0),
            "top-right": (float(width), 0.0),
            "center-left": (0.0, height / 2.0),
            "center": (width / 2.0, height / 2.0),
            "center-right": (float(width), height / 2.0),
            "bottom-left": (0.0, float(height)),
            "bottom-center": (width / 2.0, float(height)),
            "bottom-right": (float(width), float(height)),
        }
        if anchor not in origins or not isinstance(box, (list, tuple)) or len(box) != 4:
            raise ValueError(f"无效的锚定区域：{region!r}")
        ox, oy = origins[anchor]
        x1, y1, x2, y2 = [float(v) for v in box]
        return _clamp_box((round(ox + x1), round(oy + y1), round(ox + x2), round(oy + y2)), width, height)
    return relative_box(region, width, height)


def pixel_stats(image: PngImage, region: Any) -> dict[str, float]:
    """计算区域内颜色统计：饱和度/亮度均值、亮度标准差、彩色/绿色/暗/亮占比、平均 RGB。"""
    x1, y1, x2, y2 = resolve_box(region, image.width, image.height)
    if x2 <= x1 or y2 <= y1:
        return {
            "count": 0.0,
            "mean_saturation": 0.0,
            "mean_luminance": 0.0,
            "luminance_std": 0.0,
            "color_ratio": 0.0,
            "green_ratio": 0.0,
            "dark_ratio": 0.0,
            "bright_ratio": 0.0,
            "mean_r": 0.0,
            "mean_g": 0.0,
            "mean_b": 0.0,
        }
    stride = image.width * 3
    total = 0
    sat_sum = lum_sum = lum_sq_sum = color = green = dark = bright = 0.0
    r_sum = g_sum = b_sum = 0.0
    for y in range(y1, y2):
        row = y * stride
        for x in range(x1, x2):
            p = row + x * 3
            r = image.pixels[p]
            g = image.pixels[p + 1]
            b = image.pixels[p + 2]
            mx = max(r, g, b)
            mn = min(r, g, b)
            sat = (mx - mn) / mx if mx > 0 else 0.0
            sat_sum += sat
            if sat >= 0.18:
                color += 1
            if g - r >= 20 and g - b >= 20 and g >= 60:
                green += 1
            lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
            lum_sum += lum
            lum_sq_sum += lum * lum
            if lum < 0.35:
                dark += 1
            if lum > 0.85:
                bright += 1
            r_sum += r
            g_sum += g
            b_sum += b
            total += 1
    mean_lum = lum_sum / total
    variance = max(0.0, lum_sq_sum / total - mean_lum * mean_lum)
    return {
        "count": float(total),
        "mean_saturation": sat_sum / total,
        "mean_luminance": mean_lum,
        "luminance_std": variance ** 0.5,
        "color_ratio": color / total,
        "green_ratio": green / total,
        "dark_ratio": dark / total,
        "bright_ratio": bright / total,
        "mean_r": r_sum / total,
        "mean_g": g_sum / total,
        "mean_b": b_sum / total,
    }


# ---- OCR（可选 tesseract） -----------------------------------------------------
class TesseractOcr:
    name = "tesseract"

    def __init__(self, binary: str = "tesseract") -> None:
        self.binary = binary

    @classmethod
    def detect(cls) -> "TesseractOcr | None":
        binary = shutil.which("tesseract")
        if not binary:
            return None
        return cls(binary)

    def recognize(self, image_path: str | os.PathLike[str], langs: str = "eng") -> str | None:
        """识别图片文本；失败/timeout 返回 None（调用方回退像素规则）。"""
        try:
            proc = subprocess.run(
                [self.binary, str(image_path), "stdout", "-l", langs, "--psm", "6"],
                capture_output=True,
                text=True,
                timeout=_timeout("OCR", OCR_TIMEOUT),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout or ""


# ---- 窗口 / 截图 / 点击（xdotool + scrot） -------------------------------------
@dataclass
class WindowInfo:
    id: str
    title: str
    wm_class: str
    x: int
    y: int
    width: int
    height: int


def _display_env(display: str | None) -> dict[str, str]:
    env = dict(os.environ)
    env["DISPLAY"] = display or env.get("DISPLAY") or DEFAULT_DISPLAY
    return env


def _run(argv: list[str], display: str | None = None, timeout: float | None = None) -> subprocess.CompletedProcess[str] | None:
    """运行 xdotool / scrot / xprop；超时或无法启动返回 None，并记下原因（``last_error()``）。"""
    clear_last_error()
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=_timeout("COMMAND", timeout or COMMAND_TIMEOUT), check=False, env=_display_env(display)
        )
    except subprocess.TimeoutExpired:
        _LAST_ERROR.value = "timeout"
    except (OSError, subprocess.SubprocessError):
        _LAST_ERROR.value = "spawn_failed"
    return None


def window_geometry(window_id: str, display: str | None = None) -> WindowInfo | None:
    proc = _run(["xdotool", "getwindowgeometry", "--shell", str(window_id)], display)
    if proc is None or proc.returncode != 0:
        return None
    values: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    try:
        x, y, width, height = int(values["X"]), int(values["Y"]), int(values["WIDTH"]), int(values["HEIGHT"])
    except (KeyError, ValueError):
        return None
    name_proc = _run(["xdotool", "getwindowname", str(window_id)], display)
    title = (name_proc.stdout.strip() if name_proc and name_proc.returncode == 0 else "")
    class_proc = _run(["xprop", "-id", str(window_id), "WM_CLASS"], display)
    wm_class = ""
    if class_proc and class_proc.returncode == 0 and "=" in class_proc.stdout:
        wm_class = class_proc.stdout.split("=", 1)[1].strip()
    return WindowInfo(str(window_id), title, wm_class, x, y, width, height)


def find_window(
    classes: Iterable[str],
    title_contains: Iterable[str] = (),
    display: str | None = None,
) -> WindowInfo | None:
    """按窗口类/标题查找可见窗口；优先类名精确匹配，其次标题包含。"""
    seen: list[str] = []
    for cls in classes:
        if not cls:
            continue
        proc = _run(["xdotool", "search", "--onlyvisible", "--class", cls], display)
        if proc and proc.returncode == 0:
            for wid in proc.stdout.split():
                if wid not in seen:
                    seen.append(wid)
    if not seen:
        for title in title_contains:
            if not title:
                continue
            proc = _run(["xdotool", "search", "--onlyvisible", "--name", title], display)
            if proc and proc.returncode == 0:
                for wid in proc.stdout.split():
                    if wid not in seen:
                        seen.append(wid)
    best: WindowInfo | None = None
    for wid in seen:
        info = window_geometry(wid, display)
        if info is None or info.width < 200 or info.height < 150:
            continue  # 忽略托盘/输入法/小浮窗
        if best is None or info.width * info.height > best.width * best.height:
            best = info
    return best


def display_size(display: str | None = None) -> tuple[int, int]:
    proc = _run(["xdotool", "getdisplaygeometry"], display)
    if proc and proc.returncode == 0:
        parts = proc.stdout.split()
        if len(parts) == 2 and all(p.isdigit() for p in parts):
            return int(parts[0]), int(parts[1])
    return 1812, 727


def activate_and_maximize(window_id: str, display: str | None = None, timeout: float = 2.0) -> WindowInfo | None:
    """激活窗口并尽量最大化（移动到 0,0 并调整到屏幕尺寸；WM 拒绝调整时保持原样）。

    xdotool 调整窗口尺寸是异步请求，立即读取会拿到旧几何（曾导致截图/点击按旧宽度换算）；
    这里轮询到宽度达到屏幕宽度且几何稳定后再返回，超时则返回最后一次几何。
    """
    _run(["xdotool", "windowactivate", "--sync", str(window_id)], display)
    _run(["xdotool", "windowmove", str(window_id), "0", "0"], display)
    width, height = display_size(display)
    _run(["xdotool", "windowsize", str(window_id), str(width), str(height)], display)
    deadline = time.monotonic() + timeout
    last = window_geometry(window_id, display)
    while time.monotonic() < deadline:
        time.sleep(0.1)
        current = window_geometry(window_id, display)
        if current is None:
            return last
        if last is not None and (current.width, current.height) == (last.width, last.height) and current.width >= width:
            return current
        last = current
    return last


def screenshot(
    path: str | os.PathLike[str],
    region: tuple[int, int, int, int] | None = None,
    display: str | None = None,
) -> Path | None:
    """用 scrot 保存 PNG 证据；region=(x, y, w, h) 时只截该区域。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    argv = ["scrot", "-o"]
    if region is not None:
        x, y, w, h = region
        argv += ["-a", f"{x},{y},{max(1, w)},{max(1, h)}"]
    argv.append(str(target))
    proc = _run(argv, display, timeout=_timeout("SCREENSHOT", SCREENSHOT_TIMEOUT))
    if proc is None or proc.returncode != 0 or not target.is_file():
        return None
    return target


def relative_to_absolute(info: WindowInfo, rel_x: float, rel_y: float) -> tuple[int, int]:
    """把窗口相对比例坐标换算成屏幕绝对像素坐标。"""
    return info.x + round(rel_x * info.width), info.y + round(rel_y * info.height)


def click_relative(
    info: WindowInfo,
    rel_x: float,
    rel_y: float,
    display: str | None = None,
) -> tuple[int, int]:
    """按窗口相对比例换算绝对坐标并单击左键，返回实际点击的绝对坐标。"""
    x, y = relative_to_absolute(info, rel_x, rel_y)
    _run(["xdotool", "mousemove", str(x), str(y), "click", "1"], display)
    return x, y


def press_key(key: str, display: str | None = None) -> None:
    _run(["xdotool", "key", "--clearmodifiers", key], display)


def require_tools() -> list[str]:
    """返回缺失的必需命令行工具（xdotool/scrot）。"""
    return [name for name in ("xdotool", "scrot") if shutil.which(name) is None]


def is_finite(value: float) -> bool:
    return math.isfinite(value)


__all__ = [
    "COMMAND_TIMEOUT",
    "DEFAULT_DISPLAY",
    "OCR_TIMEOUT",
    "PngImage",
    "SCREENSHOT_TIMEOUT",
    "TesseractOcr",
    "WindowInfo",
    "activate_and_maximize",
    "clear_last_error",
    "click_relative",
    "display_size",
    "find_window",
    "last_error",
    "pixel_stats",
    "press_key",
    "read_png",
    "relative_box",
    "relative_to_absolute",
    "require_tools",
    "resolve_box",
    "screenshot",
    "window_geometry",
    "write_png",
]
