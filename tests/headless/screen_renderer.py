from dataclasses import dataclass, field
import os
from typing import List, Tuple
from PIL import Image, ImageDraw, ImageFont


_FONT_CANDIDATES = [
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    # Windows
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyh.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
]


def find_cjk_font():
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


@dataclass
class TextBox:
    x1: int
    y1: int
    x2: int
    y2: int
    text: str


@dataclass
class RenderedScreen:
    image: Image.Image
    width: int
    height: int
    text_boxes: List[TextBox] = field(default_factory=list)
    scene_name: str = ""


class DouyinScreenRenderer:
    """使用 Pillow 与系统 CJK 字体把抖音各页面渲染成真实 PNG 像素，并记录文字真实包围盒。"""

    def __init__(self, width=1080, height=2400, font_path=None):
        self.width = int(width)
        self.height = int(height)
        self.font_path = font_path or find_cjk_font()
        if not self.font_path:
            raise RuntimeError("No CJK/TrueType font found for headless screen rendering")
        self._font_cache = {}

    def sx(self, x):
        return int(x * self.width // 1080)

    def sy(self, y):
        return int(y * self.height // 2400)

    def _get_font(self, size_ref):
        px = max(8, int(round(size_ref * self.height / 2400)))
        if px not in self._font_cache:
            self._font_cache[px] = ImageFont.truetype(self.font_path, px)
        return self._font_cache[px]

    def _new_canvas(self, bg=(30, 35, 45)):
        img = Image.new("RGB", (self.width, self.height), bg)
        draw = ImageDraw.Draw(img)
        return img, draw, []

    def _draw_text_in_ref_box(
        self,
        draw,
        text_boxes: List[TextBox],
        ref_box: Tuple[int, int, int, int],
        text: str,
        color=(20, 20, 20),
        font_size_ref=34,
        align="center",
    ):
        rx1, ry1, rx2, ry2 = ref_box
        x1, y1, x2, y2 = self.sx(rx1), self.sy(ry1), self.sx(rx2), self.sy(ry2)
        box_w = max(1, x2 - x1)
        box_h = max(1, y2 - y1)

        size_ref = font_size_ref
        font = self._get_font(size_ref)
        while size_ref > 10:
            bbox = draw.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if tw <= box_w - 4 and th <= box_h - 4:
                break
            size_ref -= 2
            font = self._get_font(size_ref)

        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if align == "left":
            tx = x1 + 4 - bbox[0]
        else:
            tx = x1 + (box_w - tw) // 2 - bbox[0]
        ty = y1 + (box_h - th) // 2 - bbox[1]
        draw.text((tx, ty), text, fill=color, font=font)
        actual = draw.textbbox((tx, ty), text, font=font)
        text_boxes.append(TextBox(int(actual[0]), int(actual[1]), int(actual[2]), int(actual[3]), text))

    def _draw_live_room_base(
        self,
        draw,
        text_boxes,
        y_offset=0,
        has_fudai=True,
        fudai_slot=0,
        closed=False,
        guess_like=False,
        hongbao_popup=False,
        stop_charging=False,
    ):
        # 底部输入框 “说点什么...”：放在浅色圆角条里，字号略小以便 find_y_offset 对称滑窗收敛到真实偏移
        bar_box = (65, 2162 + y_offset, 250, 2212 + y_offset)
        draw.rectangle([self.sx(bar_box[0]), self.sy(bar_box[1]), self.sx(bar_box[2]), self.sy(bar_box[3])], fill=(245, 245, 245))
        self._draw_text_in_ref_box(
            draw,
            text_boxes,
            (75, 2166 + y_offset, 235, 2208 + y_offset),
            "说点什么...",
            color=(25, 25, 25),
            font_size_ref=22,
        )

        # 福袋小图标：颜色严格落在 douyin_fudai.check_have_fudai 的 RGB 区间内
        if has_fudai:
            base = 126 * int(fudai_slot)
            ix1, iy1 = self.sx(33 + base), self.sy(395 + y_offset)
            ix2, iy2 = self.sx(52 + base + 40), self.sy(445 + y_offset)
            draw.rectangle([ix1, iy1, ix2, iy2], fill=(188, 182, 242))

        if closed:
            draw.rectangle([self.sx(350), self.sy(100), self.sx(740), self.sy(300)], fill=(250, 250, 250))
            self._draw_text_in_ref_box(draw, text_boxes, (360, 120, 730, 280), "直播已结束", color=(20, 20, 20), font_size_ref=42)
            if guess_like:
                draw.rectangle([self.sx(440), self.sy(1570), self.sx(640), self.sy(1640)], fill=(250, 250, 250))
                self._draw_text_in_ref_box(draw, text_boxes, (445, 1575, 635, 1635), "猜你喜欢", color=(20, 20, 20), font_size_ref=30)

        if hongbao_popup:
            draw.rectangle([self.sx(425), self.sy(880), self.sx(660), self.sy(960)], fill=(250, 250, 250))
            self._draw_text_in_ref_box(draw, text_boxes, (430, 885, 655, 955), "最高金额888元", color=(20, 20, 20), font_size_ref=30)

        if stop_charging:
            draw.rectangle([self.sx(225), self.sy(1951), self.sx(865), self.sy(2051)], fill=(250, 250, 250))
            self._draw_text_in_ref_box(draw, text_boxes, (240, 1960, 850, 2040), "已停止充电", color=(20, 20, 20), font_size_ref=36)

    def render_live_room(
        self,
        y_offset=0,
        has_fudai=True,
        fudai_slot=0,
        closed=False,
        guess_like=False,
        hongbao_popup=False,
        stop_charging=False,
    ):
        img, draw, text_boxes = self._new_canvas((30, 35, 45))
        self._draw_live_room_base(
            draw,
            text_boxes,
            y_offset=y_offset,
            has_fudai=has_fudai,
            fudai_slot=fudai_slot,
            closed=closed,
            guess_like=guess_like,
            hongbao_popup=hongbao_popup,
            stop_charging=stop_charging,
        )
        return RenderedScreen(img, self.width, self.height, text_boxes, "live_room")

    def render_fudai_detail(
        self,
        top_y=1000,
        prize_text="碳素鱼竿",
        countdown_text="00:25",
        button_text="一键发表评论",
        y_offset=0,
        has_fudai=True,
        fudai_slot=0,
        rounded_corner_notch=False,
        countdown_luma=150,
    ):
        img, draw, text_boxes = self._new_canvas((30, 35, 45))
        self._draw_live_room_base(draw, text_boxes, y_offset=y_offset, has_fudai=has_fudai, fudai_slot=fudai_slot)

        # 弹窗主体：与背景形成鲜明反差，供 find_fudai_detail_top_y 从 y=1700 向上扫描
        draw.rectangle([0, self.sy(top_y), self.width - 1, self.sy(2250)], fill=(250, 244, 244))
        if rounded_corner_notch:
            # 在 x=0..45, y=top_y..top_y+9 处模拟圆角渐变（与面板差值为 3：<=5 通过向上扫，>2 触发 x=90 二次校验修正至 top_y+10）
            draw.rectangle([0, self.sy(top_y), self.sx(45), self.sy(top_y + 10) - 1], fill=(247, 241, 241))

        # 奖品内容（change_color=1 阈值 <128）
        self._draw_text_in_ref_box(
            draw,
            text_boxes,
            (400, top_y + 280, 1000, top_y + 460),
            prize_text,
            color=(20, 20, 20),
            font_size_ref=40,
        )
        # 倒计时（默认灰度 150：change_color=1 会被洗白，change_color=2 阈值 <180 可清晰识别）
        c_val = int(countdown_luma)
        self._draw_text_in_ref_box(
            draw,
            text_boxes,
            (700, top_y + 30, 960, top_y + 210),
            countdown_text,
            color=(c_val, c_val, c_val),
            font_size_ref=46,
        )
        # 参与按钮（change_color=1）
        draw.rectangle([self.sx(306), self.sy(2030), self.sx(780), self.sy(2130)], fill=(250, 240, 240))
        self._draw_text_in_ref_box(
            draw,
            text_boxes,
            (320, 2040, 770, 2120),
            button_text,
            color=(15, 15, 15),
            font_size_ref=34,
        )
        return RenderedScreen(img, self.width, self.height, text_boxes, "fudai_detail")

    def render_draw_result(self, result_type="no_win", agreement_y=1438):
        img, draw, text_boxes = self._new_canvas((25, 25, 30))
        draw.rectangle([self.sx(180), self.sy(550), self.sx(900), self.sy(1650)], fill=(250, 248, 248))
        if result_type in ("no_win", "coupon", "unknown_no_win"):
            self._draw_text_in_ref_box(draw, text_boxes, (360, 665, 730, 745), "没有抽中福袋", color=(20, 20, 20), font_size_ref=40)
            btn_text = {
                "no_win": "我知道了",
                "coupon": "领取并使用",
                "unknown_no_win": "查看详情",
            }[result_type]
            draw.rectangle([self.sx(340), self.sy(1200), self.sx(730), self.sy(1350)], fill=(245, 235, 235))
            self._draw_text_in_ref_box(draw, text_boxes, (360, 1220, 710, 1330), btn_text, color=(20, 20, 20), font_size_ref=36)
        elif result_type == "win":
            self._draw_text_in_ref_box(draw, text_boxes, (360, 665, 730, 745), "恭喜抽中福袋", color=(20, 20, 20), font_size_ref=40)
            draw.rectangle([self.sx(230), self.sy(agreement_y - 18), self.sx(260), self.sy(agreement_y + 18)], outline=(50, 50, 50), width=2)
            self._draw_text_in_ref_box(
                draw,
                text_boxes,
                (290, agreement_y - 25, 650, agreement_y + 25),
                "已阅读并同意用户协议",
                color=(20, 20, 20),
                font_size_ref=26,
            )
            draw.rectangle([self.sx(340), self.sy(agreement_y - 190), self.sx(740), self.sy(agreement_y - 90)], fill=(245, 210, 210))
        else:
            raise ValueError(f"Unsupported result_type: {result_type}")
        return RenderedScreen(img, self.width, self.height, text_boxes, f"draw_result_{result_type}")

    def render_coupon_shop(self):
        img, draw, text_boxes = self._new_canvas((245, 245, 245))
        draw.rectangle([0, 0, self.width - 1, self.sy(600)], fill=(40, 40, 45))
        self._draw_text_in_ref_box(draw, text_boxes, (300, 900, 780, 1000), "店铺商品列表", color=(20, 20, 20), font_size_ref=40)
        return RenderedScreen(img, self.width, self.height, text_boxes, "coupon_shop")

    def render_order_page(self):
        img, draw, text_boxes = self._new_canvas((248, 248, 248))
        self._draw_text_in_ref_box(draw, text_boxes, (350, 130, 730, 210), "确认订单", color=(20, 20, 20), font_size_ref=40)
        draw.rectangle([self.sx(760), self.sy(2110), self.sx(1020), self.sy(2230)], fill=(245, 210, 210))
        self._draw_text_in_ref_box(draw, text_boxes, (780, 2130, 1000, 2210), "提交订单", color=(20, 20, 20), font_size_ref=34)
        return RenderedScreen(img, self.width, self.height, text_boxes, "order_page")

    def render_order_success(self):
        img, draw, text_boxes = self._new_canvas((248, 248, 248))
        self._draw_text_in_ref_box(draw, text_boxes, (380, 130, 690, 210), "购买成功", color=(20, 20, 20), font_size_ref=40)
        return RenderedScreen(img, self.width, self.height, text_boxes, "order_success")

    def render_reward_notice(self):
        img, draw, text_boxes = self._new_canvas((40, 40, 45))
        draw.rectangle([self.sx(200), self.sy(1050), self.sx(880), self.sy(1500)], fill=(250, 250, 250))
        self._draw_text_in_ref_box(draw, text_boxes, (380, 1360, 670, 1430), "我知道了", color=(20, 20, 20), font_size_ref=34)
        return RenderedScreen(img, self.width, self.height, text_boxes, "reward_notice")

    def render_zhibo_list(self, has_rooms=True, lite_mode=False, stop_charging=False):
        img, draw, text_boxes = self._new_canvas((255, 255, 255))
        if lite_mode:
            self._draw_text_in_ref_box(draw, text_boxes, (90, 300, 260, 370), "直播中", color=(20, 20, 20), font_size_ref=34)
        else:
            self._draw_text_in_ref_box(draw, text_boxes, (410, 135, 665, 220), "正在直播", color=(20, 20, 20), font_size_ref=38)

        if has_rooms:
            draw.rectangle([self.sx(60), self.sy(400), self.sx(520), self.sy(900)], fill=(60, 100, 160))
            draw.rectangle([self.sx(560), self.sy(400), self.sx(1020), self.sy(900)], fill=(70, 110, 150))

        if stop_charging:
            draw.rectangle([self.sx(225), self.sy(1951), self.sx(865), self.sy(2051)], fill=(245, 245, 245))
            self._draw_text_in_ref_box(draw, text_boxes, (240, 1960, 850, 2040), "已停止充电", color=(20, 20, 20), font_size_ref=36)
        return RenderedScreen(img, self.width, self.height, text_boxes, "zhibo_list")

    def render_follow_list(self):
        img, draw, text_boxes = self._new_canvas((255, 255, 255))
        self._draw_text_in_ref_box(draw, text_boxes, (260, 135, 860, 210), "关注 12  粉丝 3", color=(20, 20, 20), font_size_ref=36)
        draw.rectangle([self.sx(200), self.sy(520), self.sx(600), self.sy(640)], fill=(240, 240, 245))
        return RenderedScreen(img, self.width, self.height, text_boxes, "follow_list")

    def render_homepage(self, signin_popup=False, comment_sheet=False, comment_typed=False):
        img, draw, text_boxes = self._new_canvas((245, 245, 248))
        self._draw_text_in_ref_box(draw, text_boxes, (55, 2155, 165, 2215), "首页", color=(20, 20, 20), font_size_ref=32)
        self._draw_text_in_ref_box(draw, text_boxes, (915, 2155, 1025, 2245), "我", color=(20, 20, 20), font_size_ref=32)
        if signin_popup:
            draw.rectangle([self.sx(240), self.sy(1580), self.sx(820), self.sy(1750)], fill=(252, 245, 230))
            self._draw_text_in_ref_box(draw, text_boxes, (280, 1625, 760, 1710), "签到领金币", color=(20, 20, 20), font_size_ref=36)
        if comment_sheet:
            draw.rectangle([0, self.sy(1400), self.width - 1, self.height - 1], fill=(250, 250, 250))
            self._draw_text_in_ref_box(
                draw,
                text_boxes,
                (75, 2155, 610, 2215),
                "善语结善缘，恶言伤人心",
                color=(20, 20, 20),
                font_size_ref=28,
            )
            if comment_typed:
                self._draw_text_in_ref_box(draw, text_boxes, (890, 2140, 1040, 2230), "发送", color=(20, 20, 20), font_size_ref=32)
        return RenderedScreen(img, self.width, self.height, text_boxes, "homepage")

    def render_personal_center(self):
        img, draw, text_boxes = self._new_canvas((255, 255, 255))
        self._draw_text_in_ref_box(draw, text_boxes, (390, 700, 480, 800), "关注", color=(20, 20, 20), font_size_ref=34)
        return RenderedScreen(img, self.width, self.height, text_boxes, "personal_center")

    def render_robot_verification(self, kind="slide", slider_distance=260):
        img, draw, text_boxes = self._new_canvas((30, 30, 35))
        draw.rectangle([self.sx(100), self.sy(740), self.sx(980), self.sy(1580)], fill=(250, 250, 250))
        if kind == "slide":
            self._draw_text_in_ref_box(draw, text_boxes, (140, 795, 670, 865), "请完成安全验证", color=(20, 20, 20), font_size_ref=36)
            bx1, by1, bx2, by2 = self.sx(143), self.sy(884), self.sx(936), self.sy(1380)
            draw.rectangle([bx1, by1, bx2, by2], fill=(120, 120, 120))
            # 滑块白色竖条起点（局部 x=80）和暗色缺口（局部 x=80+slider_distance）
            bar_x = bx1 + self.sx(80)
            gap_x = bar_x + self.sx(slider_distance)
            draw.rectangle([bar_x, by1 + self.sy(100), bar_x + self.sx(24), by1 + self.sy(200)], fill=(250, 250, 250))
            draw.rectangle([gap_x, by1 + self.sy(100), gap_x + self.sx(30), by1 + self.sy(200)], fill=(20, 20, 30))
        elif kind == "click":
            self._draw_text_in_ref_box(draw, text_boxes, (140, 795, 670, 865), "点击两个形状相同的图标", color=(20, 20, 20), font_size_ref=34)
        elif kind == "face":
            self._draw_text_in_ref_box(draw, text_boxes, (350, 1425, 690, 1508), "开始检测", color=(20, 20, 20), font_size_ref=36)
        else:
            raise ValueError(f"Unsupported robot kind: {kind}")
        return RenderedScreen(img, self.width, self.height, text_boxes, f"robot_{kind}")
