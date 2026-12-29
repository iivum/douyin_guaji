from dataclasses import dataclass, field
import io
import json
import os
from typing import List, Optional
from .pixel_ocr import ScreenRegistry
from .screen_renderer import DouyinScreenRenderer


@dataclass
class RoomSpec:
    has_fudai: bool = True
    fudai_slot: int = 0
    top_y: int = 1000
    rounded_corner_notch: bool = False
    prize_text: str = "碳素鱼竿"
    countdown_text: str = "00:25"
    countdown_luma: int = 150
    button_steps: List[str] = field(default_factory=lambda: ["一键发表评论"])
    draw_result: str = "no_win"
    agreement_y: int = 1438
    sticky_no_win_clicks: int = 1
    lingering_win_popup: bool = False
    reward_notice: bool = False
    closed: bool = False
    guess_like: bool = False
    hongbao_popup: bool = False
    robot_kind: Optional[str] = None
    robot_slider_distance: int = 260
    stop_charging: bool = False


class VirtualAndroidDevice:
    """带真实碰撞框状态机的虚拟安卓设备，供 Fake ADB CLI 调用。"""

    def __init__(
        self,
        serial="TESTDEV12345",
        model="VirtualPhone",
        manufacturer="Xiaomi",
        brand="xiaomi",
        adb_state="device",
        override_size=None,
        width=1080,
        height=2400,
        y_offset=0,
        battery_level=85,
        battery_recharge_level=None,
        package_name="com.ss.android.ugc.aweme",
        activity_name="com.ss.android.ugc.aweme/.splash.SplashActivity",
        rooms: Optional[List[RoomSpec]] = None,
        initial_scene=None,
        lite_zhibo_list=False,
        zhibo_list_has_rooms=True,
        signin_popup=False,
        clock=None,
        registry: Optional[ScreenRegistry] = None,
        artifact_dir: Optional[str] = None,
        wrap_rooms=True,
    ):
        self.serial = serial
        self.model = model
        self.manufacturer = manufacturer
        self.brand = brand
        self.adb_state = adb_state
        self.override_size = override_size
        self.width = int(width)
        self.height = int(height)
        self.y_offset = int(y_offset)
        self.battery_level = int(battery_level)
        self.battery_recharge_level = battery_recharge_level
        self.package_name = package_name
        self.activity_name = activity_name
        self.rooms = rooms if rooms is not None else [RoomSpec()]
        self.room_index = 0
        self.lite_zhibo_list = lite_zhibo_list
        self.zhibo_list_has_rooms = zhibo_list_has_rooms
        self.signin_popup = signin_popup
        self.clock = clock
        self.registry = registry if registry is not None else ScreenRegistry()
        self.renderer = DouyinScreenRenderer(width=self.width, height=self.height)
        self.artifact_dir = artifact_dir or os.environ.get("DOUYIN_VERIFY_ARTIFACT_DIR") or None
        self.wrap_rooms = wrap_rooms

        self.app_running = True
        self.sdcard = {}
        self.action_log = []
        self.typed_texts = []
        self.raw_typed_texts = []
        self.sent_comments = []
        self.likes_count = 0
        self.fail_next_screencap = False
        self.fail_screencap_count = 0
        self.malformed_wm_size = False
        self._artifact_seq = 0

        self._reset_room_state()
        if initial_scene is not None:
            self.scene = initial_scene
        else:
            self._enter_current_room()

        if self.clock is not None:
            self.clock.add_on_advance_hook(self._on_clock_advance)

    def sx(self, x):
        return int(x * self.width // 1080)

    def sy(self, y):
        return int(y * self.height // 2400)

    def to_ref(self, x, y):
        rx = x * 1080.0 / self.width
        ry = y * 2400.0 / self.height
        return rx, ry

    @property
    def current_room(self) -> RoomSpec:
        return self.rooms[self.room_index]

    @staticmethod
    def _parse_countdown_seconds(text: str) -> int:
        digits = "".join(ch for ch in (text or "") if ch.isdigit())
        if len(digits) == 4:
            total = int(digits[:2]) * 60 + int(digits[2:])
            return 890 if total > 900 else total
        return 25

    def _reset_room_state(self):
        self._button_step_index = 0
        self._button_override = None
        self._participated = False
        self._draw_ready_at = None
        self._agreement_checked = False
        self._no_win_clicks = 0
        self._lingering_dismissed = False
        self._notice_dismissed = False
        self._robot_unlocked = False
        self._face_back_count = 0
        self._comment_input_focused = False
        self._comment_typed = False
        self._signin_clicks = 0

    def _enter_current_room(self):
        self._reset_room_state()
        room = self.current_room
        if room.robot_kind and not self._robot_unlocked:
            self.scene = f"ROBOT_{room.robot_kind.upper()}"
        else:
            self.scene = "LIVE_ROOM"

    def _on_clock_advance(self, seconds, _now):
        if self.battery_recharge_level is not None and self.battery_level < 30 and seconds >= 1800:
            self.battery_level = int(self.battery_recharge_level)
        if (
            self._participated
            and self._draw_ready_at is not None
            and self.scene in ("FUDAI_DETAIL", "LIVE_ROOM")
            and self.clock.time() >= self._draw_ready_at
        ):
            self.scene = "DRAW_RESULT"
            self._draw_ready_at = None

    def trigger_draw_result(self):
        self.scene = "DRAW_RESULT"

    def _record(self, action, **details):
        entry = {"action": action, "scene": self.scene, "room_index": self.room_index}
        entry.update(details)
        self.action_log.append(entry)
        self._flush_action_log()

    def _flush_action_log(self):
        if not self.artifact_dir:
            return
        dev_dir = os.path.join(self.artifact_dir, self.serial.replace(":", "_"))
        os.makedirs(dev_dir, exist_ok=True)
        with open(os.path.join(dev_dir, "actions.json"), "w", encoding="utf-8") as f:
            json.dump(self.action_log, f, indent=2, ensure_ascii=False)

    def _save_artifact_png(self, png_bytes, scene_name):
        if not self.artifact_dir:
            return
        self._artifact_seq += 1
        dev_dir = os.path.join(self.artifact_dir, self.serial.replace(":", "_"))
        os.makedirs(dev_dir, exist_ok=True)
        fname = f"{self._artifact_seq:03d}_{scene_name}.png"
        with open(os.path.join(dev_dir, fname), "wb") as f:
            f.write(png_bytes)
        self._flush_action_log()

    def _current_button_text(self) -> str:
        if self._button_override is not None:
            return self._button_override
        steps = self.current_room.button_steps
        if not steps:
            return "参与抽奖"
        idx = min(self._button_step_index, len(steps) - 1)
        return steps[idx]

    def _advance_room(self):
        if self.wrap_rooms:
            self.room_index = (self.room_index + 1) % len(self.rooms)
        elif self.room_index + 1 < len(self.rooms):
            self.room_index += 1
        self._enter_current_room()

    def render_current_screen(self):
        room = self.current_room
        if self.scene == "LIVE_ROOM":
            return self.renderer.render_live_room(
                y_offset=self.y_offset,
                has_fudai=room.has_fudai,
                fudai_slot=room.fudai_slot,
                closed=room.closed,
                guess_like=room.guess_like,
                hongbao_popup=room.hongbao_popup,
                stop_charging=room.stop_charging,
            )
        if self.scene == "FUDAI_DETAIL":
            return self.renderer.render_fudai_detail(
                top_y=room.top_y,
                prize_text=room.prize_text,
                countdown_text=room.countdown_text,
                button_text=self._current_button_text(),
                y_offset=self.y_offset,
                has_fudai=room.has_fudai,
                fudai_slot=room.fudai_slot,
                rounded_corner_notch=room.rounded_corner_notch,
                countdown_luma=room.countdown_luma,
            )
        if self.scene == "DRAW_RESULT":
            return self.renderer.render_draw_result(
                result_type=room.draw_result,
                agreement_y=room.agreement_y,
            )
        if self.scene == "COUPON_SHOP":
            return self.renderer.render_coupon_shop()
        if self.scene == "ORDER_PAGE":
            return self.renderer.render_order_page()
        if self.scene == "ORDER_SUCCESS":
            return self.renderer.render_order_success()
        if self.scene == "REWARD_NOTICE":
            return self.renderer.render_reward_notice()
        if self.scene == "ZHIBO_LIST":
            return self.renderer.render_zhibo_list(
                has_rooms=self.zhibo_list_has_rooms,
                lite_mode=self.lite_zhibo_list,
                stop_charging=room.stop_charging,
            )
        if self.scene == "FOLLOW_LIST":
            return self.renderer.render_follow_list()
        if self.scene == "HOMEPAGE":
            return self.renderer.render_homepage(signin_popup=self.signin_popup, comment_sheet=False)
        if self.scene == "HOMEPAGE_COMMENT":
            return self.renderer.render_homepage(
                signin_popup=False,
                comment_sheet=True,
                comment_typed=self._comment_typed,
            )
        if self.scene == "PERSONAL_CENTER":
            return self.renderer.render_personal_center()
        if self.scene == "ROBOT_SLIDE":
            return self.renderer.render_robot_verification("slide", slider_distance=room.robot_slider_distance)
        if self.scene == "ROBOT_CLICK":
            return self.renderer.render_robot_verification("click")
        if self.scene == "ROBOT_FACE":
            return self.renderer.render_robot_verification("face")
        raise ValueError(f"Unknown scene: {self.scene}")

    def screencap(self, remote_path: str) -> bool:
        if self.fail_screencap_count > 0:
            self.fail_screencap_count -= 1
            self._record("screencap_failed", path=remote_path)
            return False
        if self.fail_next_screencap:
            self.fail_next_screencap = False
            self._record("screencap_failed", path=remote_path)
            return False
        screen = self.render_current_screen()
        self.registry.register(screen)
        buf = io.BytesIO()
        screen.image.save(buf, format="PNG", compress_level=1)
        png_bytes = buf.getvalue()
        self.sdcard[remote_path] = png_bytes
        self._record("screencap", path=remote_path, scene_name=screen.scene_name)
        self._save_artifact_png(png_bytes, screen.scene_name)
        return True

    def mv(self, src: str, dst: str) -> bool:
        if src not in self.sdcard:
            return False
        self.sdcard[dst] = self.sdcard.pop(src)
        self._record("mv", src=src, dst=dst)
        return True

    def rm(self, path: str) -> bool:
        existed = self.sdcard.pop(path, None) is not None
        self._record("rm", path=path, existed=existed)
        return True

    def get_wm_size_output(self) -> str:
        if self.malformed_wm_size:
            return "Unknown display configuration\n"
        out = f"Physical size: {self.width}x{self.height}\n"
        if self.override_size is not None:
            ow, oh = self.override_size
            out += f"Override size: {ow}x{oh}\n"
        return out

    def get_battery_output(self) -> str:
        return f"Current Battery Service state:\n  level: {self.battery_level}\n"

    def tap(self, x: int, y: int):
        rx, ry = self.to_ref(x, y)
        room = self.current_room
        hit = False

        if self.scene == "LIVE_ROOM":
            if room.stop_charging and 400 <= rx <= 680 and 2090 <= ry <= 2220:
                room.stop_charging = False
                hit = True
            elif room.hongbao_popup and 400 <= rx <= 680 and 1550 <= ry <= 1690:
                room.hongbao_popup = False
                hit = True
            elif room.has_fudai:
                base = 126 * room.fudai_slot
                if (28 + base) <= rx <= (97 + base) and (385 + self.y_offset) <= ry <= (475 + self.y_offset):
                    self.scene = "FUDAI_DETAIL"
                    hit = True

        elif self.scene == "FUDAI_DETAIL":
            if 306 <= rx <= 780 and 2030 <= ry <= 2130:
                btn_text = self._current_button_text()
                hit = True
                if "加入粉丝团" in btn_text and "钻石" in btn_text:
                    pass
                elif "活动已结束" in btn_text or "开通店铺会员" in btn_text:
                    pass
                elif "评论" in btn_text or "参与抽奖" in btn_text or "开始观看" in btn_text:
                    if self._button_step_index + 1 < len(room.button_steps):
                        self._button_step_index += 1
                    else:
                        self._participated = True
                        self._button_override = "参与成功"
                        wait_sec = max(10, self._parse_countdown_seconds(room.countdown_text))
                        self._draw_ready_at = (self.clock.time() + wait_sec) if self.clock is not None else None
                elif "粉丝团" in btn_text:
                    self._button_override = "已加入"
            elif 300 <= ry < room.top_y and 0 <= rx <= 1080:
                self.scene = "LIVE_ROOM"
                hit = True

        elif self.scene == "DRAW_RESULT":
            if room.draw_result == "no_win":
                if 340 <= rx <= 730 and 1200 <= ry <= 1350:
                    self._no_win_clicks += 1
                    hit = True
                    if self._no_win_clicks >= room.sticky_no_win_clicks:
                        self.scene = "LIVE_ROOM"
            elif room.draw_result == "coupon":
                if 340 <= rx <= 730 and 1200 <= ry <= 1350:
                    self.scene = "COUPON_SHOP"
                    hit = True
            elif room.draw_result == "win":
                ay = room.agreement_y
                if 213 <= rx <= 273 and (ay - 30) <= ry <= (ay + 30):
                    self._agreement_checked = True
                    hit = True
                elif 340 <= rx <= 740 and (ay - 190) <= ry <= (ay - 90):
                    if self._agreement_checked:
                        self.scene = "ORDER_PAGE"
                        hit = True
                elif 340 <= rx <= 740 and (ay + 120) <= ry <= (ay + 240):
                    self._lingering_dismissed = True
                    hit = True
                    if room.reward_notice and not self._notice_dismissed:
                        self.scene = "REWARD_NOTICE"
                    else:
                        self.scene = "LIVE_ROOM"

        elif self.scene == "COUPON_SHOP":
            if 0 <= rx <= 300 and 300 <= ry <= 500:
                self.scene = "LIVE_ROOM"
                hit = True

        elif self.scene == "ORDER_PAGE":
            if 760 <= rx <= 1020 and 2110 <= ry <= 2230:
                self.scene = "ORDER_SUCCESS"
                hit = True

        elif self.scene == "REWARD_NOTICE":
            if 370 <= rx <= 680 and 1350 <= ry <= 1440:
                self._notice_dismissed = True
                self.scene = "LIVE_ROOM"
                hit = True

        elif self.scene == "ZHIBO_LIST":
            if room.stop_charging and 400 <= rx <= 680 and 2090 <= ry <= 2220:
                room.stop_charging = False
                hit = True
            elif self.zhibo_list_has_rooms and 60 <= rx <= 520 and 400 <= ry <= 900:
                self.room_index = 0
                self._enter_current_room()
                hit = True
            elif self.zhibo_list_has_rooms and 560 <= rx <= 1020 and 400 <= ry <= 900:
                self.room_index = 1 if len(self.rooms) > 1 else 0
                self._enter_current_room()
                hit = True

        elif self.scene == "FOLLOW_LIST":
            if 200 <= rx <= 600 and 500 <= ry <= 660:
                self.scene = "ZHIBO_LIST"
                hit = True

        elif self.scene == "HOMEPAGE":
            if self.signin_popup and 900 <= rx <= 1040 and 2130 <= ry <= 2270:
                self._signin_clicks += 1
                hit = True
                if self._signin_clicks >= 2:
                    self.signin_popup = False
            elif 930 <= rx <= 1050 and 1120 <= ry <= 1240:
                self.likes_count += 1
                hit = True
            elif 930 <= rx <= 1050 and 1320 <= ry <= 1440:
                self.scene = "HOMEPAGE_COMMENT"
                self._comment_input_focused = False
                self._comment_typed = False
                hit = True
            elif 910 <= rx <= 1030 and 2150 <= ry <= 2250:
                self.scene = "PERSONAL_CENTER"
                hit = True

        elif self.scene == "HOMEPAGE_COMMENT":
            if 200 <= rx <= 600 and 2120 <= ry <= 2240:
                self._comment_input_focused = True
                hit = True
            elif self._comment_typed and 880 <= rx <= 1050 and 2130 <= ry <= 2240:
                if self.typed_texts:
                    self.sent_comments.append(self.typed_texts[-1])
                self._comment_typed = False
                hit = True

        elif self.scene == "PERSONAL_CENTER":
            if 360 <= rx <= 510 and 680 <= ry <= 820:
                self.scene = "FOLLOW_LIST"
                hit = True

        elif self.scene == "ROBOT_CLICK":
            if 860 <= rx <= 960 and 750 <= ry <= 850:
                self._robot_unlocked = True
                self.scene = "LIVE_ROOM"
                hit = True

        self._record("tap", x=x, y=y, rx=round(rx, 1), ry=round(ry, 1), hit=hit)
        return hit

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int = 200):
        rx1, ry1 = self.to_ref(x1, y1)
        rx2, ry2 = self.to_ref(x2, y2)
        dy = ry2 - ry1
        dx_px = x2 - x1
        result = "ignored"

        if self.scene == "ROBOT_SLIDE" and abs(ry1 - 1444) <= 80:
            expected_px = self.sx(self.current_room.robot_slider_distance)
            if abs(dx_px - expected_px) <= 15:
                self._robot_unlocked = True
                self.scene = "LIVE_ROOM"
                result = "slider_unlocked"
            else:
                result = f"slider_miss(got={dx_px},expected={expected_px})"
        elif self.scene == "LIVE_ROOM" and dy < -300:
            self._advance_room()
            result = "switched_live_room"
        elif self.scene == "ZHIBO_LIST" and dy > 300:
            result = "refreshed_zhibo_list"
        elif self.scene == "HOMEPAGE" and dy < -300:
            result = "switched_video"

        self._record(
            "swipe",
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
            duration=duration,
            result=result,
        )
        return result

    def keyevent(self, code: int):
        code = int(code)
        if code == 4:  # BACK
            if self.scene == "ORDER_SUCCESS":
                room = self.current_room
                if room.lingering_win_popup and not self._lingering_dismissed:
                    self.scene = "DRAW_RESULT"
                elif room.reward_notice and not self._notice_dismissed:
                    self.scene = "REWARD_NOTICE"
                else:
                    self.scene = "LIVE_ROOM"
            elif self.scene == "FUDAI_DETAIL":
                self.scene = "LIVE_ROOM"
            elif self.scene == "LIVE_ROOM":
                self.scene = "ZHIBO_LIST"
            elif self.scene == "ZHIBO_LIST":
                self.scene = "FOLLOW_LIST"
            elif self.scene == "HOMEPAGE_COMMENT":
                if self._comment_input_focused:
                    self._comment_input_focused = False
                else:
                    self.scene = "HOMEPAGE"
            elif self.scene == "ROBOT_FACE":
                self._face_back_count += 1
                if self._face_back_count >= 2:
                    self._robot_unlocked = True
                    self.scene = "LIVE_ROOM"
        self._record("keyevent", code=code)

    def input_text(self, text: str, raw_text: Optional[str] = None):
        self.typed_texts.append(text)
        if raw_text is not None:
            self.raw_typed_texts.append(raw_text)
        if self.scene == "HOMEPAGE_COMMENT":
            self._comment_typed = True
        self._record("input_text", text=text, raw_text=raw_text)

    def am_start(self, component: str):
        if component == self.activity_name or component.startswith(self.package_name + "/"):
            self.app_running = True
            self.scene = "HOMEPAGE"
            self._record("am_start", component=component, ok=True)
            return True
        self._record("am_start", component=component, ok=False)
        return False

    def am_force_stop(self, pkg: str):
        if pkg == self.package_name:
            self.app_running = False
            self._record("am_force_stop", package=pkg, ok=True)
            return True
        self._record("am_force_stop", package=pkg, ok=False)
        return False
