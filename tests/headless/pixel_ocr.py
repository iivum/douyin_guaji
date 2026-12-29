from collections import deque
from PIL import Image, ImageChops
from .screen_renderer import RenderedScreen


def _binarize_128(img_l: Image.Image) -> Image.Image:
    return img_l.point(lambda x: 0 if x < 128 else 255)


def _binarize_180(img_l: Image.Image) -> Image.Image:
    return img_l.point(lambda x: 0 if x < 180 else 255)


class _CachedVariants:
    def __init__(self, screen: RenderedScreen):
        self.screen = screen
        self._gray = None
        self._variants = {}

    def get_gray(self) -> Image.Image:
        if self._gray is None:
            self._gray = self.screen.image.convert("L")
        return self._gray

    def get_variant(self, name: str):
        if name not in self._variants:
            gray = self.get_gray()
            if name == "gray":
                img = gray
            elif name == "bin128":
                img = _binarize_128(gray)
            elif name == "bin180":
                img = _binarize_180(gray)
            else:
                raise ValueError(name)
            self._variants[name] = (img, img.tobytes(), img.width, img.height)
        return self._variants[name]


class ScreenRegistry:
    """缓存最近渲染的屏幕及其灰度/二值化缓冲，供 PixelVerifiedOCR 做像素级裁剪反查。"""

    def __init__(self, max_items=12):
        self._items = deque(maxlen=max_items)

    def register(self, screen: RenderedScreen):
        self._items.appendleft(_CachedVariants(screen))

    def iter_cached(self):
        return list(self._items)


class PixelVerifiedOCR:
    """像素验证空间 OCR：先确认输入裁剪图确实来自当前渲染屏及对应二值化模式，再返回框内有墨迹的文字。"""

    def __init__(self, registry: ScreenRegistry):
        self.registry = registry
        self.calls = 0
        self.hits = 0
        self.misses = 0

    def _to_pil_l(self, img_input) -> Image.Image:
        if isinstance(img_input, Image.Image):
            return img_input.convert("L")
        return Image.fromarray(img_input).convert("L")

    def _pick_anchor_row(self, img_bytes: bytes, w: int, h: int, is_binary: bool = False):
        best_y = 0
        best_score = -1
        for y in range(h):
            start = y * w
            row = img_bytes[start : start + w]
            if is_binary:
                # 二值图像仅有 {0, 255}，按黑白跳变次数选含文字笔画的行，避免命中纯白背景行
                score = sum(1 for i in range(1, w) if row[i] != row[i - 1])
            else:
                score = len(set(row))
            if score > best_score:
                best_score = score
                best_y = y
                if (not is_binary and score >= 16) or (is_binary and score >= 20):
                    break
        return best_y, img_bytes[best_y * w : (best_y + 1) * w], best_score

    def _find_match(self, crop: Image.Image):
        cw, ch = crop.size
        crop_bytes = crop.tobytes()
        unique_vals = set(crop_bytes)
        is_binary = unique_vals.issubset({0, 255})
        anchor_y, anchor_row, best_score = self._pick_anchor_row(crop_bytes, cw, ch, is_binary=is_binary)
        # 水平方向完全一致（最多只有水平边界）时不含可读文字笔画，直接跳过避免百万次无效匹配
        if best_score < 2:
            return None, None
        first_row = crop_bytes[:cw]
        last_row = crop_bytes[(ch - 1) * cw :]
        if is_binary:
            variant_order = ("bin128", "bin180", "gray")
        else:
            variant_order = ("gray", "bin128", "bin180")

        for cached in self.registry.iter_cached():
            for vname in variant_order:
                full_img, full_bytes, fw, fh = cached.get_variant(vname)
                if cw > fw or ch > fh:
                    continue
                search_start = anchor_y * fw
                max_pos = (fh - ch + anchor_y) * fw + (fw - cw)
                pos = search_start
                while pos <= max_pos:
                    idx = full_bytes.find(anchor_row, pos, max_pos + cw)
                    if idx == -1:
                        break
                    row_idx = idx // fw
                    col_idx = idx % fw
                    top_y = row_idx - anchor_y
                    if top_y >= 0 and top_y + ch <= fh and col_idx + cw <= fw:
                        top_start = top_y * fw + col_idx
                        bot_start = (top_y + ch - 1) * fw + col_idx
                        if (
                            full_bytes[top_start : top_start + cw] == first_row
                            and full_bytes[bot_start : bot_start + cw] == last_row
                        ):
                            candidate = full_img.crop((col_idx, top_y, col_idx + cw, top_y + ch))
                            if ImageChops.difference(crop, candidate).getbbox() is None:
                                return cached.screen, (col_idx, top_y, col_idx + cw, top_y + ch)
                    pos = idx + 1
        return None, None

    def ocr(self, img_input):
        self.calls += 1
        crop = self._to_pil_l(img_input)
        lo, hi = crop.getextrema()
        if lo == hi:
            self.misses += 1
            return [None]

        screen, rect = self._find_match(crop)
        if screen is None:
            self.misses += 1
            return [None]

        rx1, ry1, rx2, ry2 = rect
        results = []
        for box in sorted(screen.text_boxes, key=lambda b: (b.y1, b.x1)):
            bw = max(1, box.x2 - box.x1)
            bh = max(1, box.y2 - box.y1)
            ox1, oy1 = max(rx1, box.x1), max(ry1, box.y1)
            ox2, oy2 = min(rx2, box.x2), min(ry2, box.y2)
            if ox2 <= ox1 or oy2 <= oy1:
                continue
            ov_w = (ox2 - ox1) / bw
            ov_h = (oy2 - oy1) / bh
            if ov_w < 0.70 or ov_h < 0.70:
                continue
            sub = crop.crop((ox1 - rx1, oy1 - ry1, ox2 - rx1, oy2 - ry1))
            slo, shi = sub.getextrema()
            if slo == shi:
                continue
            results.append([
                [
                    [ox1 - rx1, oy1 - ry1],
                    [ox2 - rx1, oy1 - ry1],
                    [ox2 - rx1, oy2 - ry1],
                    [ox1 - rx1, oy2 - ry1],
                ],
                (box.text, 0.99),
            ])

        if not results:
            self.misses += 1
            return [None]
        self.hits += 1
        return [results]


def create_ocr_engine(backend="pixel", registry=None):
    if backend == "pixel":
        if registry is None:
            raise ValueError("registry is required for pixel OCR backend")
        return PixelVerifiedOCR(registry)
    elif backend == "paddle":
        from paddleocr import PaddleOCR
        return PaddleOCR()
    raise ValueError(f"Unknown OCR backend: {backend}")
