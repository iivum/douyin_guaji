# `douyin_guaji` Headless Verification Guide

## 1. Four-Layer Verification Architecture

```text
Layer 1: Static & Contracts
  - py_compile across config_manager.py, Underlying_Operations.py, douyin_fudai.py, douyin_guaji.py
  - config_manager.validate_config, legacy config upgrade, JSON error line/col, hygiene files (requirements.txt, .gitignore)
  - config.json schema & target_pic/*.png integrity
  - No top-level paddleocr import, no Windows-only findstr, no os.system("adb...")
  - Zero-arg backward compatibility for production constructors & Tee stdout cleanup

Layer 2: Real-Subprocess Fake ADB Protocol
  - VirtualAdbBridge (ThreadingTCPServer on 127.0.0.1:0) + adb/adb.cmd shim -> fake_adb.py
  - Verifies select_device (0, USB, WiFi IP:port, mDNS, emulator, unauthorized/offline guidance, Enter default, q cancel, preferred_device)
  - Verifies wm size (Override size priority), dumpsys battery, pm list packages (exact package priority), dumpsys package, am start/force-stop, input text (%s space encoding)
  - Verifies screencap/pull normal path and non-recursive fallback path
  - Verifies PaddleOCR 2.x list & 3.x rec_texts/predict/RGB-retry compatibility

Layer 3: Pixel Detectors & Spatial OCR Meta-Verification
  - DouyinScreenRenderer draws real CJK/ASCII glyphs via Pillow + Noto/WQY font
  - PixelVerifiedOCR verifies exact pixel match across gray, bin128 (<128), and bin180 (<180)
  - Negative checks prove misaligned crops fail, washed-out binarization fails, and missed hitboxes fail
  - Verifies find_fudai_detail_top_y (including rounded-corner notch), find_y_offset, check_have_fudai,
    check_robot_pic_distance, multi-resolution slider captcha unlock (720x1600, 1080x2400, 1440x3200),
    1080x1920 pixel clamping & out-of-bounds cut_pic clamping, check_countdown, and check_contain

Layer 4: Hitbox-Verified End-to-End Flows
  - douyin_guaji.fudai_guaji.guaji() entrypoint & douyin_guaji.main() CLI flags (--version, --list-devices, --doctor, --init-config, --interactive, KeyboardInterrupt)
  - Happy paths (needswitch=False/True), sticky 2-click "我知道了", coupon flow, rich stats & format_summary()
  - Win flow at y=1438 & y=1490 (agreement -> claim -> order -> back -> lingering -> notice)
  - Multi-resolution scaling: 720x1600, 1080x2400, 1440x3200
  - Unwanted prizes, countdown filters (<15s, >=wait_minutes, malformed retry)
  - All 11 attend_choujiang button states
  - Closed room recovery, Douyin Lite list, refresh throttle, empty list, holiday popup, 10-swipe reset, 4-wait switch (stats['wait_times'])
  - Brand-based stop_charging dismissal (e.g., iQOO on 720x1600), debug no-fudai screenshot tagging
  - Captchas (slide pixel distance, click close + 1800s, face double-back + 1800s)
  - Custom settings: night_rest_enabled=False, min_battery_level pause & transient battery read tolerance
  - Low-battery pause & recovery via VirtualClock
  - Night-time shutdown (03:00 -> 08:00) & restart_and_reset (sign-in, browse_videos, focus, list, room)
```

## 2. Key UI Screen Coordinate Contracts (1080x2400 reference)

| Feature | Reference Crop / Hitbox | Binarization (`change_color`) | Expected Text / Color |
| --- | --- | --- | --- |
| Live input (`find_y_offset`) | `(70, 2166+off, 240, 2208+off)` | `0`, `2` | `"说点"` |
| Fudai badge (`check_have_fudai`) | `x in [33+126*i, 52+126*i)`, `y=403+off` | pixel RGB | `r:183-193, g:172-193, b:237-248` |
| Detail top edge (`find_fudai_detail_top_y`) | `x=30` (verify `x=90`), `y=1700..800` | pixel RGBA | diff `<=5` scan, `<=2` verify |
| Prize content | `(390, top_y+265, 1010, top_y+475)` | `1` (`<128`) | `contains_want` / `contains_not_want` |
| Countdown | `(690, top_y, 970, top_y+240)` | `2` (`<180`) | `MM:SS` |
| Attend button | `(306, 2030, 780, 2130)` tap `(500, 2060)` | `1` (`<128`) | `"评论"`, `"参与抽奖"`, `"开始观看"`, etc. |
| Draw result title | `(350, 655, 740, 755)` | `0` (gray) | `"没有抽中"` / `"抽中福袋"` |
| No-win button | `(340, 1200, 730, 1350)` tap `(540, 1270)` | `0` (gray) | `"我知道了"` / `"领取并使用"` |
| Win agreement | `(280, y-30, 660, y+30)` (`y=1438,1490`) | `0` (gray) | `"已阅读"` (tap `(243, y)`, claim `(540, y-140)`) |
| Order success | `(370, 120, 700, 220)` | `0` (gray) | `"购买成功"` |
| Reward notice | `(370, 1350, 680, 1440)` tap `(540, 1400)` | `1` (`<128`) | `"我知道了"` |
| Robot verification | `(130, 790, 680, 870)` / `(340, 1415, 700, 1518)` | `1` / `0` | `"验证"` / `"形状相同"` / `"开始检测"` |
| Slider puzzle box | `(143, 884, 936, 1380)` | pixel RGB | white `>240` to dark `<50,<55,<85` |

## 3. Adding New Regression Scenarios

1. Add any new UI scene parameters to `RoomSpec` in `tests/headless/virtual_device.py`.
2. Render the real text/pixels in `DouyinScreenRenderer` (`tests/headless/screen_renderer.py`) using `_draw_text_in_ref_box`.
3. Add hitbox transitions in `VirtualAndroidDevice.tap`, `swipe`, or `keyevent`.
4. Add a `unittest` method in `tests/test_headless_verification.py` (prefer `TestLayer4EndToEndFlows` for full flows).
5. Always use `_make_harness(tmp_dir, ...)` so `config.json`, `pic/`, and logs stay completely isolated.

## 4. Notable V4.4 Code Observations (Resolved in V4.4+)

All four pre-existing issues found during the initial V4.4 audit have now been resolved and covered by headless regression tests:

1. **`[Resolved]` `stats['wait_times']` never incremented**: `douyin_fudai.fudai_choujiang` now increments `stats['wait_times'] += 1` in the `needswitch=False` no-fudai wait branch and switches rooms after `settings['no_fudai_wait_rounds_before_switch']` (default `4`).
2. **`[Resolved]` Double X-scaling in `deal_swipe_robot_analyse`**: now converts measured pixel distance back to reference coordinates (`distance_ref = int(round(distance * 1080 / max(1, self.resolution_ratio_x)))`) before calling `self.swipe(...)`, verified at `720x1600`, `1080x2400`, and `1440x3200`.
3. **`[Resolved]` Hardcoded vivo device ID**: `into_zhibo_from_list` now checks `self._should_check_stop_charging()`, matching configured `settings.stop_charging_devices` or `settings.stop_charging_brands` (e.g., `vivo` / `iQOO`).
4. **`[Resolved]` Inconsistent `click` scaling on `stop_charging`**: `into_zhibo_from_list` now calls `self.click(540, 2153)` so coordinates scale properly on non-1080p screens.
