#!/usr/bin/env python3
"""Build crisp, taskbar-optimized Windows .ico and app logo PNGs from 2A."""
import os
import struct
import numpy as np
import pymupdf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "build", "icon-concepts", "2-minimal-neon-vector.jpg")
ICO_OUT = os.path.join(ROOT, "build", "icon.ico")
PNG_OUT = os.path.join(ROOT, "build", "icon.png")
RENDERER_ASSETS = os.path.join(ROOT, "renderer", "assets")
PREVIEW_OUT = os.path.join(ROOT, "build", "icon-concepts", "taskbar-preview.png")

BG_COLOR = np.array([20, 24, 33], dtype=np.float32)  # #141821


def load_rgb(path: str) -> np.ndarray:
    pix = pymupdf.Pixmap(path)
    if pix.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, 3).copy()


def find_emblem_bbox(img: np.ndarray) -> tuple[int, int, int, int]:
    """Find bounding box of the glowing headphones+book emblem."""
    diff = np.linalg.norm(img.astype(np.float32) - BG_COLOR[None, None, :], axis=2)
    ys, xs = np.where(diff > 28.0)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def crop_and_pad(img: np.ndarray, bbox: tuple[int, int, int, int], pad_ratio: float) -> np.ndarray:
    """Center the emblem inside a square canvas with exact pad_ratio margin on each side."""
    x0, y0, x1, y1 = bbox
    ew, eh = x1 - x0, y1 - y0
    side = max(ew, eh)
    # Total canvas side so emblem occupies (1 - 2 * pad_ratio) of width
    total = int(round(side / (1.0 - 2.0 * pad_ratio)))
    canvas = np.empty((total, total, 3), dtype=np.uint8)
    # Sample corner color of original image for seamless background match
    bg_sample = img[8:24, 8:24].mean(axis=(0, 1)).astype(np.uint8)
    canvas[:, :] = bg_sample

    emblem = img[y0:y1, x0:x1]
    ox = (total - ew) // 2
    oy = (total - eh) // 2
    canvas[oy:oy + eh, ox:ox + ew] = emblem
    return canvas


def resize_area_rgba(rgba: np.ndarray, size: int) -> np.ndarray:
    """High-quality supersampled area-average downscale using numpy/PyMuPDF."""
    h, w, c = rgba.shape
    assert c == 4
    # Render into an exact-size PyMuPDF pixmap via PDF draw (Lanczos/bicubic quality)
    src_pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, rgba.tobytes(), True)
    png_bytes = src_pix.tobytes("png")
    doc = pymupdf.open()
    page = doc.new_page(width=size, height=size)
    page.insert_image(page.rect, stream=png_bytes)
    out_pix = page.get_pixmap(dpi=72, alpha=True)
    doc.close()
    return np.frombuffer(out_pix.samples, dtype=np.uint8).reshape(out_pix.h, out_pix.w, 4).copy()


def apply_rounded_tile(rgb: np.ndarray, size: int, is_small: bool) -> np.ndarray:
    """Build an anti-aliased Windows 11 rounded-square RGBA icon at exact `size`."""
    # Work at 4x supersampling for silky anti-aliased rounded corners & crisp border
    ss = 4
    S = size * ss

    # Resize rgb to S x S first
    src_pix = pymupdf.Pixmap(pymupdf.csRGB, rgb.shape[1], rgb.shape[0], rgb.tobytes(), False)
    png_bytes = src_pix.tobytes("png")
    doc = pymupdf.open()
    page = doc.new_page(width=S, height=S)
    page.insert_image(page.rect, stream=png_bytes)
    out_pix = page.get_pixmap(dpi=72, alpha=False)
    doc.close()
    hi = np.frombuffer(out_pix.samples, dtype=np.uint8).reshape(S, S, 3).astype(np.float32)

    # Slight vibrancy/brightness lift on the glowing neon mark for tiny taskbar sizes
    if is_small:
        diff = np.linalg.norm(hi - BG_COLOR[None, None, :], axis=2)
        fg_w = np.clip((diff - 18.0) / 45.0, 0.0, 1.0)[..., None]
        hi = np.clip(hi + fg_w * 20.0, 0, 255)

    # Signed distance field for rounded rectangle (radius = 22% of S)
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32) + 0.5
    cx = cy = S / 2.0
    r = S * 0.22
    half = S * 0.5 - 0.5
    qx = np.abs(xx - cx) - (half - r)
    qy = np.abs(yy - cy) - (half - r)
    sdf = np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2) + np.minimum(np.maximum(qx, qy), 0.0) - r

    alpha = np.clip(0.5 - sdf, 0.0, 1.0)

    # Subtle inner rim highlight so dark tile cleanly separates on dark Windows 11 taskbars
    border_px = max(1.0, size * 0.032) * ss
    rim = np.clip(1.0 - np.abs(sdf + border_px * 0.55) / (border_px * 0.65), 0.0, 1.0) * alpha
    rim_color = np.array([120, 175, 225], dtype=np.float32)
    rim_strength = 0.28 if is_small else 0.20
    hi = np.clip(hi * (1.0 - rim[..., None] * rim_strength) + rim_color * (rim[..., None] * rim_strength), 0, 255)

    # Box-filter downsample 4x -> 1x with premultiplied alpha for zero dark fringes
    rgba_hi = np.concatenate([hi * alpha[..., None], alpha[..., None] * 255.0], axis=2)
    rgba_lo = rgba_hi.reshape(size, ss, size, ss, 4).mean(axis=(1, 3))
    a_lo = np.clip(rgba_lo[:, :, 3:4], 0, 255)
    rgb_lo = np.where(a_lo > 0.5, rgba_lo[:, :, :3] / np.maximum(a_lo / 255.0, 1e-5), 0.0)
    out = np.concatenate([np.clip(rgb_lo, 0, 255), a_lo], axis=2).astype(np.uint8)
    return out


def rgba_to_png_bytes(rgba: np.ndarray) -> bytes:
    h, w, _ = rgba.shape
    pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, rgba.tobytes(), True)
    return pix.tobytes("png")


def write_ico(frames: list[tuple[int, bytes]], path: str) -> None:
    """Write standard multi-size Windows ICO containing PNG-encoded RGBA layers."""
    count = len(frames)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = []
    blobs = []
    for size, png_data in frames:
        w = 0 if size >= 256 else size
        h = 0 if size >= 256 else size
        entries.append(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png_data), offset))
        blobs.append(png_data)
        offset += len(png_data)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(header)
        for e in entries:
            f.write(e)
        for b in blobs:
            f.write(b)


def build_taskbar_preview(frames_by_size: dict[int, bytes], out_path: str) -> None:
    """Render dark & light Windows 11 taskbar mockup + 1:1 size strip to inspect sharpness."""
    doc = pymupdf.open()
    page = doc.new_page(width=760, height=440)
    page.draw_rect(page.rect, fill=(0.94, 0.95, 0.97))

    page.insert_text((28, 34), "AudioPDF Icon — Windows 11 Taskbar & Multi-Size Preview (2A)", fontsize=16, color=(0.1, 0.14, 0.2))

    # Dark Windows 11 taskbar simulation (48px tall, 24px and 32px icons at 100% and 125/150% DPI)
    page.insert_text((28, 68), "Dark Taskbar (16px, 24px, 32px, 48px — actual ICO layers):", fontsize=11, color=(0.25, 0.3, 0.4))
    page.draw_rect(pymupdf.Rect(28, 78, 732, 142), fill=(0.12, 0.12, 0.13))
    x = 52
    for sz in (16, 24, 32, 48):
        y = 110 - sz / 2
        page.insert_image(pymupdf.Rect(x, y, x + sz, y + sz), stream=frames_by_size[sz])
        # Also show 2x zoomed next to it for detail inspection
        x += sz + 36
    # Show taskbar context with neutral placeholder squares around 24px & 32px icon
    ctx_x = 420
    for idx, color in enumerate([(0.24, 0.52, 0.92), (0.95, 0.72, 0.18), None, (0.22, 0.72, 0.42), (0.82, 0.28, 0.28)]):
        bx = ctx_x + idx * 46
        if color is None:
            page.draw_rect(pymupdf.Rect(bx - 5, 90, bx + 37, 132), fill=(0.2, 0.21, 0.23))
            page.insert_image(pymupdf.Rect(bx, 94, bx + 32, 126), stream=frames_by_size[32])
            page.draw_rect(pymupdf.Rect(bx + 10, 129, bx + 22, 131), fill=(0.35, 0.8, 0.95))
        else:
            page.draw_rect(pymupdf.Rect(bx + 2, 96, bx + 30, 124), fill=color)

    # Light Windows 11 taskbar simulation
    page.insert_text((28, 174), "Light Taskbar (16px, 24px, 32px, 48px — actual ICO layers):", fontsize=11, color=(0.25, 0.3, 0.4))
    page.draw_rect(pymupdf.Rect(28, 184, 732, 248), fill=(0.93, 0.94, 0.96), color=(0.82, 0.84, 0.88))
    x = 52
    for sz in (16, 24, 32, 48):
        y = 216 - sz / 2
        page.insert_image(pymupdf.Rect(x, y, x + sz, y + sz), stream=frames_by_size[sz])
        x += sz + 36
    for idx, color in enumerate([(0.24, 0.52, 0.92), (0.95, 0.72, 0.18), None, (0.22, 0.72, 0.42), (0.82, 0.28, 0.28)]):
        bx = ctx_x + idx * 46
        if color is None:
            page.draw_rect(pymupdf.Rect(bx - 5, 196, bx + 37, 238), fill=(1, 1, 1))
            page.insert_image(pymupdf.Rect(bx, 200, bx + 32, 232), stream=frames_by_size[32])
            page.draw_rect(pymupdf.Rect(bx + 10, 235, bx + 22, 237), fill=(0.08, 0.42, 0.85))
        else:
            page.draw_rect(pymupdf.Rect(bx + 2, 202, bx + 30, 230), fill=color)

    # Large tile sizes (64px, 128px)
    page.insert_text((28, 282), "App Shortcut / Explorer Tile Sizes (64px & 128px):", fontsize=11, color=(0.25, 0.3, 0.4))
    page.insert_image(pymupdf.Rect(40, 296, 104, 360), stream=frames_by_size[64])
    page.insert_image(pymupdf.Rect(140, 296, 268, 424), stream=frames_by_size[128])
    page.draw_rect(pymupdf.Rect(320, 296, 480, 424), fill=(0.12, 0.12, 0.13))
    page.insert_image(pymupdf.Rect(336, 296, 464, 424), stream=frames_by_size[128])

    page.get_pixmap(dpi=144).save(out_path)
    doc.close()


def main():
    img = load_rgb(SRC)
    bbox = find_emblem_bbox(img)
    print("Detected emblem bbox:", bbox)

    tight_rgb = crop_and_pad(img, bbox, pad_ratio=0.09)   # bold fill for 16..48px taskbar
    normal_rgb = crop_and_pad(img, bbox, pad_ratio=0.14)  # balanced fill for 64..512px

    sizes = [16, 24, 32, 48, 64, 128, 256]
    ico_frames: list[tuple[int, bytes]] = []
    frames_by_size: dict[int, bytes] = {}
    for sz in sizes:
        is_small = sz <= 48
        rgba = apply_rounded_tile(tight_rgb if is_small else normal_rgb, sz, is_small=is_small)
        png = rgba_to_png_bytes(rgba)
        ico_frames.append((sz, png))
        frames_by_size[sz] = png

    write_ico(ico_frames, ICO_OUT)
    os.makedirs(RENDERER_ASSETS, exist_ok=True)
    write_ico(ico_frames, os.path.join(RENDERER_ASSETS, "icon.ico"))

    # 512x512 crisp PNG for build/icon.png and renderer/assets/logo.png
    rgba_512 = apply_rounded_tile(normal_rgb, 512, is_small=False)
    png_512 = rgba_to_png_bytes(rgba_512)
    with open(PNG_OUT, "wb") as f:
        f.write(png_512)
    with open(os.path.join(RENDERER_ASSETS, "logo.png"), "wb") as f:
        f.write(png_512)

    build_taskbar_preview(frames_by_size, PREVIEW_OUT)
    print(f"Wrote {ICO_OUT} ({os.path.getsize(ICO_OUT)} bytes), {PNG_OUT}, renderer/assets/*, and {PREVIEW_OUT}")


if __name__ == "__main__":
    main()
