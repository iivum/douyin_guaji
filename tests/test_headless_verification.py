import ast
from datetime import datetime
import inspect
import json
import os
import py_compile
import random
import shutil
import sys
import tempfile
import unittest
from PIL import Image

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from Underlying_Operations import underlying_operations
from douyin_fudai import Tee, fudai_analyse
from douyin_guaji import fudai_guaji
from tests.headless import (
    DouyinScreenRenderer,
    PixelVerifiedOCR,
    RoomSpec,
    ScreenRegistry,
    VirtualAdbBridge,
    VirtualAndroidDevice,
    VirtualClock,
)


def _make_harness(
    tmp_dir,
    devices,
    start_dt=None,
    config_overrides=None,
    input_fn=None,
    enable_tee=False,
    log_path=None,
):
    clock = VirtualClock(start_dt or datetime(2026, 6, 1, 14, 0, 0))
    registry = ScreenRegistry()
    for dev in devices:
        dev.registry = registry
        if dev.clock is None:
            dev.clock = clock
            clock.add_on_advance_hook(dev._on_clock_advance)

    cfg_src = os.path.join(REPO_ROOT, "config.json")
    cfg_dst = os.path.join(tmp_dir, "config.json")
    shutil.copy2(cfg_src, cfg_dst)
    if config_overrides:
        with open(cfg_dst, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        cfg.update(config_overrides)
        with open(cfg_dst, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=4, ensure_ascii=False)

    pic_dir = os.path.join(tmp_dir, "pic")
    target_pic_dir = os.path.join(tmp_dir, "target_pic")
    os.makedirs(pic_dir, exist_ok=True)
    os.makedirs(target_pic_dir, exist_ok=True)

    bridge = VirtualAdbBridge(devices, tmp_dir)
    bridge.start()

    ocr = PixelVerifiedOCR(registry)
    op = underlying_operations(
        ocr_engine=ocr,
        adb_bin=bridge.adb_bin,
        pic_dir=pic_dir,
        target_pic_dir=target_pic_dir,
        clock=clock,
        input_fn=input_fn,
    )
    analyser = fudai_analyse(
        operation=op,
        config_path=cfg_dst,
        log_path=log_path,
        enable_tee=enable_tee,
    )
    return bridge, clock, registry, ocr, op, analyser, cfg_dst, pic_dir


class TestLayer1StaticAndContracts(unittest.TestCase):
    def test_py_compile_all_entrypoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("Underlying_Operations.py", "douyin_fudai.py", "douyin_guaji.py"):
                src = os.path.join(REPO_ROOT, name)
                cfile = os.path.join(tmp, name + "c")
                py_compile.compile(src, cfile=cfile, doraise=True)

    def test_config_json_schema(self):
        cfg_path = os.path.join(REPO_ROOT, "config.json")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        for key in ("contains_want", "contains_not_want", "video_comment"):
            self.assertIn(key, cfg)
            self.assertIsInstance(cfg[key], list)
            self.assertTrue(all(isinstance(x, str) for x in cfg[key]))
        self.assertIn("device_offsets", cfg)
        self.assertIsInstance(cfg["device_offsets"], dict)

    def test_target_pic_templates_valid_images(self):
        tdir = os.path.join(REPO_ROOT, "target_pic")
        pngs = [f for f in os.listdir(tdir) if f.lower().endswith(".png")]
        self.assertGreaterEqual(len(pngs), 1)
        for name in pngs:
            with Image.open(os.path.join(tdir, name)) as img:
                img.load()
                self.assertGreater(img.width, 0)
                self.assertGreater(img.height, 0)

    def test_no_windows_only_findstr_or_os_system_adb(self):
        path = os.path.join(REPO_ROOT, "Underlying_Operations.py")
        with open(path, "r", encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotEqual(node.module.split(".")[0], "paddleocr")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name.split(".")[0], "paddleocr")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                is_os_system = (
                    node.func.attr == "system"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                )
                self.assertFalse(is_os_system, f"Unexpected os.system call at line {node.lineno}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotIn("findstr", node.value.lower(), f"Unexpected findstr literal at line {node.lineno}")

    def test_summarize_results_handles_subtest_failures(self):
        import importlib.util

        runner_path = os.path.join(
            REPO_ROOT, ".agents", "skills", "verify-douyin-guaji", "scripts", "run_headless_verify.py"
        )
        spec = importlib.util.spec_from_file_location("run_headless_verify", runner_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 验证 AST 契约检查能够拦截单引号 os.system、import paddleocr 和 findstr 字面量
        bad_src = "import paddleocr\nimport os\nos.system('adb devices')\nx = 'findstr foo'\n"
        self.assertGreaterEqual(len(mod.check_production_contracts(bad_src)), 3)

        class _FakeTest:
            def __init__(self, tid):
                self._tid = tid

            def id(self):
                return self._tid

        class _FakeResult:
            failures = [
                (_FakeTest("test_mod.TestLayer4EndToEndFlows.test_sub (case=1)"), "tb1"),
                (_FakeTest("test_mod.TestLayer4EndToEndFlows.test_sub (case=2)"), "tb2"),
            ]
            errors = []
            skipped = []
            testsRun = 1

            def wasSuccessful(self):
                return False

        selected_ids = [
            "test_mod.TestLayer1StaticAndContracts.test_ok",
            "test_mod.TestLayer4EndToEndFlows.test_sub",
        ]
        summary = mod.summarize_results(selected_ids, _FakeResult(), mode="full")
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["layers"]["Layer4_EndToEndFlows"]["failed"], 1)
        self.assertEqual(summary["layers"]["Layer4_EndToEndFlows"]["passed"], 0)

    def test_zero_arg_backward_compatible_constructors(self):
        for cls in (underlying_operations, fudai_analyse, fudai_guaji):
            sig = inspect.signature(cls.__init__)
            for name, param in list(sig.parameters.items())[1:]:
                self.assertNotEqual(
                    param.default,
                    inspect.Parameter.empty,
                    f"{cls.__name__}.__init__ param {name} must stay optional",
                )

    def test_tee_logging_restores_stdout(self):
        orig = sys.stdout
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice()
            log1 = os.path.join(tmp, "session1.log")
            log2 = os.path.join(tmp, "session2.log")
            bridge, _clock, _reg, _ocr, op, a1, cfg, _pic = _make_harness(
                tmp, [dev], enable_tee=True, log_path=log1
            )
            a2 = None
            try:
                self.assertIs(sys.stdout, a1._tee)
                a2 = fudai_analyse(operation=op, config_path=cfg, log_path=log2, enable_tee=True)
                self.assertIs(sys.stdout, a2._tee)
                print("nested_tee_marker")
                # 先关闭旧实例（重复两次），不得覆盖新实例的 Tee
                a1.close()
                a1.close()
                self.assertIs(sys.stdout, a2._tee)
                # 关闭新实例时恢复到新实例创建时的 stdout
                a2.close()
                self.assertIs(sys.stdout, a2._orig_stdout)
                with open(log1, "r", encoding="utf-8") as f:
                    self.assertIn("nested_tee_marker", f.read())
                with open(log2, "r", encoding="utf-8") as f:
                    self.assertIn("nested_tee_marker", f.read())

                # LIFO 顺序关闭应完全恢复到最初的 sys.stdout
                sys.stdout = orig
                with fudai_analyse(operation=op, config_path=cfg, log_path=log1, enable_tee=True) as outer:
                    with fudai_analyse(operation=op, config_path=cfg, log_path=log2, enable_tee=True) as inner:
                        self.assertIs(sys.stdout, inner._tee)
                    self.assertIs(sys.stdout, outer._tee)
                self.assertIs(sys.stdout, orig)
            finally:
                if a2 is not None:
                    a2.close()
                a1.close()
                sys.stdout = orig
                bridge.stop()


class TestLayer2FakeAdbProtocol(unittest.TestCase):
    def test_select_device_none_usb_wifi_and_multi(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [])
            try:
                self.assertFalse(op.select_device())
            finally:
                analyser.close()
                bridge.stop()

        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(serial="ABCDEF12345678")
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                self.assertEqual(op.select_device(), "ABCDEF12345678")
            finally:
                analyser.close()
                bridge.stop()

        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(serial="192.168.1.88:5555")
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                self.assertEqual(op.select_device(), "192.168.1.88:5555")
            finally:
                analyser.close()
                bridge.stop()

        with tempfile.TemporaryDirectory() as tmp:
            answers = iter(["bad", "9", "2"])
            d1 = VirtualAndroidDevice(serial="DEVONE123456", model="Mi13")
            d2 = VirtualAndroidDevice(serial="DEVTWO654321", model="Mate70")
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(
                tmp, [d1, d2], input_fn=lambda: next(answers)
            )
            try:
                self.assertEqual(op.select_device(), "DEVTWO654321")
            finally:
                analyser.close()
                bridge.stop()

    def test_device_info_and_app_lifecycle_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(serial="DEVINFO001", width=1080, height=2400, battery_level=72)
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                self.assertEqual(op.get_device_resolution(dev.serial), (1080, 2400))
                self.assertEqual(op.get_ballery_level(dev.serial), 72)
                pkg = op.get_douyin_package_name(dev.serial)
                self.assertEqual(pkg, "com.ss.android.ugc.aweme")
                act = op.get_douyin_activity_name(dev.serial, pkg)
                self.assertEqual(act, "com.ss.android.ugc.aweme/.splash.SplashActivity")
                self.assertTrue(op.stop_douyin_app(dev.serial))
                self.assertFalse(dev.app_running)
                self.assertTrue(op.start_douyin_app(dev.serial))
                self.assertTrue(dev.app_running)
                self.assertEqual(dev.scene, "HOMEPAGE")

                dev.malformed_wm_size = True
                with self.assertRaises(ValueError):
                    op.get_device_resolution(dev.serial)
            finally:
                analyser.close()
                bridge.stop()

    def test_screenshot_normal_and_fallback_without_recursion(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(serial="SHOTDEV001")
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
            try:
                self.assertTrue(op.get_screenshot(dev.serial))
                shot_path = os.path.join(pic_dir, "screenshot.png")
                self.assertTrue(os.path.exists(shot_path))

                dev.fail_next_screencap = True
                self.assertTrue(op.get_screenshot(dev.serial))
                actions = [a["action"] for a in dev.action_log]
                self.assertIn("screencap_failed", actions)
                self.assertIn("mv", actions)

                dev.fail_screencap_count = 2
                self.assertFalse(op.get_screenshot(dev.serial))
            finally:
                analyser.close()
                bridge.stop()


class TestLayer3PixelDetectorsAndOcrMetaVerification(unittest.TestCase):
    def test_meta_negative_ocr_and_hitbox_checks(self):
        renderer = DouyinScreenRenderer(1080, 2400)
        reg = ScreenRegistry()
        ocr = PixelVerifiedOCR(reg)
        screen = renderer.render_fudai_detail(top_y=1000, countdown_text="00:25", countdown_luma=150)
        reg.register(screen)

        # 错位裁剪应返回空
        wrong_crop = screen.image.crop((10, 10, 200, 120)).convert("L")
        self.assertEqual(ocr.ocr(wrong_crop), [None])

        # 倒计时灰度=150 时，change_color=1 (<128) 会洗白返回空；change_color=2 (<180) 必须准确识别
        cd_crop = screen.image.crop((690, 1000, 970, 1240)).convert("L")
        cd_bin1 = cd_crop.point(lambda x: 0 if x < 128 else 255)
        cd_bin2 = cd_crop.point(lambda x: 0 if x < 180 else 255)
        self.assertEqual(ocr.ocr(cd_bin1), [None])
        res2 = ocr.ocr(cd_bin2)
        self.assertNotEqual(res2, [None])
        self.assertIn("00:25", "".join(item[1][0] for item in res2[0]))

        # 点击按钮碰撞框之外不得触发状态流转
        clock = VirtualClock(datetime(2026, 6, 1, 14, 0, 0))
        dev = VirtualAndroidDevice(
            rooms=[RoomSpec(countdown_text="00:25")],
            initial_scene="FUDAI_DETAIL",
            clock=clock,
        )
        self.assertFalse(dev.tap(100, 1500))
        self.assertEqual(dev.scene, "FUDAI_DETAIL")

        # 倒计时为 00:25 时，仅推进 10s 不得提前开奖；再推进 16s 后才进入 DRAW_RESULT
        self.assertTrue(dev.tap(500, 2060))
        self.assertTrue(dev._participated)
        clock.advance(10)
        self.assertNotEqual(dev.scene, "DRAW_RESULT")
        clock.advance(16)
        self.assertEqual(dev.scene, "DRAW_RESULT")

    def test_find_fudai_detail_top_y_and_rounded_corner_notch(self):
        for expected_top, notch in ((950, False), (1120, False), (1300, False), (1050, True)):
            with tempfile.TemporaryDirectory() as tmp:
                room = RoomSpec(top_y=expected_top, rounded_corner_notch=notch)
                dev = VirtualAndroidDevice(rooms=[room], initial_scene="FUDAI_DETAIL")
                bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
                try:
                    analyser.device_id = dev.serial
                    op.get_screenshot(dev.serial)
                    found = analyser.find_fudai_detail_top_y()
                    expected = expected_top + 10 if notch else expected_top
                    self.assertEqual(found, expected)
                finally:
                    analyser.close()
                    bridge.stop()

    def test_find_y_offset_variants_and_cached_config(self):
        for offset in (0, -20, 24):
            with tempfile.TemporaryDirectory() as tmp:
                dev = VirtualAndroidDevice(y_offset=offset)
                bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
                try:
                    analyser.device_id = dev.serial
                    self.assertEqual(analyser.find_y_offset(), offset)
                finally:
                    analyser.close()
                    bridge.stop()

        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(serial="CACHEDDEV99", y_offset=0)
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(
                tmp, [dev], config_overrides={"device_offsets": {"CACHEDDEV99": -36}}
            )
            try:
                analyser.device_id = dev.serial
                self.assertEqual(analyser.find_y_offset(), -36)
            finally:
                analyser.close()
                bridge.stop()

    def test_check_have_fudai_slots_and_config_persistence(self):
        for slot in range(4):
            with tempfile.TemporaryDirectory() as tmp:
                room = RoomSpec(has_fudai=True, fudai_slot=slot)
                dev = VirtualAndroidDevice(serial=f"SLOTDEV000{slot}", y_offset=0, rooms=[room])
                bridge, _clock, _reg, _ocr, _op, analyser, cfg_path, _pic = _make_harness(
                    tmp, [dev], config_overrides={"device_offsets": {"EXISTING": -12}}
                )
                try:
                    analyser.device_id = dev.serial
                    x = analyser.check_have_fudai()
                    expected_base = 126 * slot
                    self.assertIsInstance(x, int)
                    self.assertGreaterEqual(x, 33 + expected_base)
                    self.assertLess(x, 52 + expected_base)
                    with open(cfg_path, encoding="utf-8") as f:
                        saved = json.load(f)["device_offsets"]
                    self.assertEqual(saved["EXISTING"], -12)
                    self.assertIn(dev.serial, saved)
                finally:
                    analyser.close()
                    bridge.stop()

    def test_check_robot_pic_distance(self):
        for dist in (260, 340):
            with tempfile.TemporaryDirectory() as tmp:
                room = RoomSpec(robot_kind="slide", robot_slider_distance=dist)
                dev = VirtualAndroidDevice(rooms=[room])
                bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
                try:
                    analyser.device_id = dev.serial
                    op.get_screenshot(dev.serial)
                    self.assertEqual(analyser.check_robot_pic_distance(), dist)
                finally:
                    analyser.close()
                    bridge.stop()

    def test_countdown_and_contain_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice()
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                sec, _ts = op.check_countdown("03:20")
                self.assertEqual(sec, 200)
                sec_clamped, _ts = op.check_countdown("25:00")
                self.assertEqual(sec_clamped, 890)
                self.assertFalse(op.check_countdown("abc"))

                self.assertFalse(analyser.check_contain("豪华鱼竿", current_hour=14))
                self.assertTrue(analyser.check_contain("店铺红包", current_hour=14))
                self.assertFalse(analyser.check_contain("鱼竿 店铺红包", current_hour=14))
                self.assertFalse(analyser.check_contain("普通神秘礼物", current_hour=14))
                self.assertFalse(analyser.check_contain("店铺红包", current_hour=3))
            finally:
                analyser.close()
                bridge.stop()


class TestLayer4EndToEndFlows(unittest.TestCase):
    def test_guaji_entrypoint_no_device_and_single_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [])
            try:
                app = fudai_guaji(analyser=analyser)
                self.assertFalse(app.guaji(max_retries=2))
                self.assertEqual(clock.sleep_history, [10.0])
            finally:
                analyser.close()
                bridge.stop()

        with tempfile.TemporaryDirectory() as tmp:
            room = RoomSpec(draw_result="no_win", countdown_text="00:25")
            dev = VirtualAndroidDevice(rooms=[room])
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                app = fudai_guaji(analyser=analyser)
                self.assertTrue(app.guaji(max_iterations=1))
                self.assertTrue(dev._participated)
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()

    def test_happy_path_no_win_sticky_and_coupon_with_needswitch(self):
        with tempfile.TemporaryDirectory() as tmp:
            rooms = [
                RoomSpec(draw_result="no_win", sticky_no_win_clicks=2, countdown_text="00:25"),
                RoomSpec(draw_result="coupon", countdown_text="00:25"),
            ]
            dev = VirtualAndroidDevice(rooms=rooms)
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.fudai_choujiang(dev.serial, needswitch=True, wait_minutes=15, max_iterations=2)
                self.assertEqual(dev.scene, "LIVE_ROOM")
                swipes = [a for a in dev.action_log if a["action"] == "swipe" and a["result"] == "switched_live_room"]
                self.assertEqual(len(swipes), 2)
                coupon_taps = [a for a in dev.action_log if a["action"] == "tap" and a["hit"] and a["scene"] == "COUPON_SHOP"]
                self.assertEqual(len(coupon_taps), 1)
            finally:
                analyser.close()
                bridge.stop()

    def test_win_flow_both_agreement_heights_with_lingering_and_notice(self):
        for agreement_y in (1438, 1490):
            with tempfile.TemporaryDirectory() as tmp:
                room = RoomSpec(
                    draw_result="win",
                    agreement_y=agreement_y,
                    lingering_win_popup=True,
                    reward_notice=True,
                    countdown_text="00:25",
                )
                dev = VirtualAndroidDevice(rooms=[room])
                bridge, _clock, _reg, _ocr, _op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
                try:
                    analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=1)
                    self.assertEqual(dev.scene, "LIVE_ROOM")
                    self.assertTrue(dev._agreement_checked)
                    self.assertTrue(dev._lingering_dismissed)
                    self.assertTrue(dev._notice_dismissed)
                    self.assertTrue(
                        any(
                            a["action"] == "rm" and a["path"] == "/sdcard/DCIM/screenshot.png" and a["existed"]
                            for a in dev.action_log
                        )
                    )
                    saved_pngs = [f for f in os.listdir(pic_dir) if f.startswith("2026-")]
                    self.assertEqual(len(saved_pngs), 1)
                finally:
                    analyser.close()
                    bridge.stop()

    def test_multi_resolution_end_to_end(self):
        for width, height in ((720, 1600), (1080, 2400), (1440, 3200)):
            with tempfile.TemporaryDirectory() as tmp:
                room = RoomSpec(draw_result="win", agreement_y=1438, countdown_text="00:25")
                dev = VirtualAndroidDevice(
                    serial=f"RES{width}X{height}",
                    width=width,
                    height=height,
                    rooms=[room],
                )
                bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
                try:
                    analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=1)
                    self.assertEqual(dev.scene, "LIVE_ROOM")
                    self.assertTrue(dev._agreement_checked)
                finally:
                    analyser.close()
                    bridge.stop()

    def test_unwanted_prize_and_countdown_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            rooms = [
                RoomSpec(prize_text="店铺红包", countdown_text="00:25"),
                RoomSpec(prize_text="碳素鱼竿", countdown_text="00:10"),
                RoomSpec(prize_text="碳素鱼竿", countdown_text="12:00"),
                RoomSpec(prize_text="碳素鱼竿", countdown_text="BAD!"),
            ]
            dev = VirtualAndroidDevice(rooms=rooms)
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.fudai_choujiang(dev.serial, needswitch=True, wait_minutes=10, max_iterations=4)
                swipes = [a for a in dev.action_log if a["action"] == "swipe" and a["result"] == "switched_live_room"]
                self.assertEqual(len(swipes), 3)
                self.assertFalse(dev._participated)
                # 第 4 间倒计时异常：重试一次后点击关闭弹窗
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()

    def test_all_attend_choujiang_button_states(self):
        cases = [
            (["一键发表评论"], True, "FUDAI_DETAIL", True, 1),
            (["一键发表评论", "开始观看直播"], True, "FUDAI_DETAIL", True, 2),
            (["加入粉丝团（1钻石）"], False, "LIVE_ROOM", False, 0),
            (["开通店铺会员"], False, "LIVE_ROOM", False, 0),
            (["活动已结束"], False, "LIVE_ROOM", False, 0),
            (["参与成功"], True, "LIVE_ROOM", False, 0),
            (["还需看播2分钟"], True, "LIVE_ROOM", False, 0),
            (["无法参与"], False, "LIVE_ROOM", False, 0),
            (["看播时长不足"], False, "LIVE_ROOM", False, 0),
            (["不满足参与条件"], False, "LIVE_ROOM", False, 0),
            (["加入粉丝团"], False, "LIVE_ROOM", False, 1),
        ]
        for steps, expected_ret, expected_scene, expected_participated, expected_hits in cases:
            with self.subTest(steps=steps):
                with tempfile.TemporaryDirectory() as tmp:
                    room = RoomSpec(button_steps=steps)
                    dev = VirtualAndroidDevice(rooms=[room], initial_scene="FUDAI_DETAIL")
                    bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
                    try:
                        analyser.device_id = dev.serial
                        op.get_screenshot(dev.serial)
                        ret = analyser.attend_choujiang()
                        self.assertEqual(ret, expected_ret)
                        self.assertEqual(dev.scene, expected_scene)
                        self.assertEqual(dev._participated, expected_participated)
                        attend_hits = [
                            a for a in dev.action_log
                            if a["action"] == "tap"
                            and a["hit"]
                            and a["scene"] == "FUDAI_DETAIL"
                            and 306 <= a["rx"] <= 780
                            and 2030 <= a["ry"] <= 2130
                        ]
                        self.assertEqual(len(attend_hits), expected_hits)
                    finally:
                        analyser.close()
                        bridge.stop()

    def test_closed_room_lite_list_refresh_throttle_empty_list_and_hongbao(self):
        # 直播间已关闭 -> 返回列表 -> 刷列表(>600s)进房间0
        with tempfile.TemporaryDirectory() as tmp:
            rooms = [RoomSpec(has_fudai=True), RoomSpec(closed=True)]
            dev = VirtualAndroidDevice(rooms=rooms, lite_zhibo_list=True)
            dev.room_index = 1
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                analyser.last_refresh_zhibo_list_time = 0.0
                analyser.back_to_zhibo_list()
                self.assertEqual(dev.scene, "ZHIBO_LIST")
                self.assertTrue(analyser.into_zhibo_from_list(max_attempts=3))
                self.assertEqual(dev.scene, "LIVE_ROOM")
                self.assertEqual(dev.room_index, 0)

                # 节流(<600s)直接进房间1；且 0 点时验证空列表退回关注页
                dev.scene = "ZHIBO_LIST"
                self.assertTrue(analyser.into_zhibo_from_list(max_attempts=2))
                self.assertEqual(dev.room_index, 1)
            finally:
                analyser.close()
                bridge.stop()

        # 空列表在 0 点退出到关注列表
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(zhibo_list_has_rooms=False, initial_scene="ZHIBO_LIST")
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(
                tmp, [dev], start_dt=datetime(2026, 6, 1, 0, 30, 0)
            )
            try:
                analyser.device_id = dev.serial
                analyser.last_refresh_zhibo_list_time = 0.0
                self.assertFalse(analyser.into_zhibo_from_list(max_attempts=1))
                self.assertEqual(dev.scene, "FOLLOW_LIST")
            finally:
                analyser.close()
                bridge.stop()

        # 节假日红包弹窗 + 主循环 handle_no_fudai_time (>1800s 存图并重置回直播间)
        with tempfile.TemporaryDirectory() as tmp:
            rooms = [RoomSpec(has_fudai=False, hongbao_popup=True), RoomSpec(has_fudai=True)]
            dev = VirtualAndroidDevice(rooms=rooms)
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                analyser.last_find_fudai_time = clock.time() - 1900
                self.assertTrue(analyser.into_zhibo_from_list(max_attempts=3))
                self.assertEqual(dev.scene, "LIVE_ROOM")
                self.assertFalse(dev.current_room.hongbao_popup)
            finally:
                analyser.close()
                bridge.stop()

        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=False)])
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
            try:
                analyser.last_find_fudai_time = clock.time() - 1900
                analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=1)
                saved_pngs = [f for f in os.listdir(pic_dir) if f.startswith("2026-")]
                self.assertEqual(len(saved_pngs), 1)
                self.assertTrue(any(a["action"] == "keyevent" and a["code"] == 4 for a in dev.action_log))
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()

        # guess_whatyoulike 与 vivo 停止充电弹窗判定及关闭
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(
                serial="000002f4ad09ad6e",
                rooms=[RoomSpec(closed=True, guess_like=True, stop_charging=True)],
            )
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                op.get_screenshot(dev.serial)
                self.assertTrue(analyser.check_zhibo_is_closed_guess_whatyoulike())
                self.assertTrue(analyser.check_stop_charging())
                dev.scene = "ZHIBO_LIST"
                self.assertTrue(analyser.into_zhibo_from_list(max_attempts=2))
                self.assertFalse(dev.current_room.stop_charging)
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()

        # 连续无福袋切换 >= 10 次触发返回列表
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=False)])
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                stats = analyser.fudai_choujiang(dev.serial, needswitch=True, wait_minutes=15, max_iterations=11)
                self.assertEqual(stats["swipe_times"], 0)
                self.assertTrue(any(a["action"] == "keyevent" and a["code"] == 4 for a in dev.action_log))
            finally:
                analyser.close()
                bridge.stop()

    def test_robot_verifications_slide_click_and_face(self):
        # 滑动验证：像素测距并滑动解锁
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=False, robot_kind="slide", robot_slider_distance=260)])
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                op.get_screenshot(dev.serial)
                self.assertTrue(analyser.deal_robot_analyse())
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()

        # 点击验证：关闭并等待 1800s
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=False, robot_kind="click")])
            bridge, clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                op.get_screenshot(dev.serial)
                self.assertFalse(analyser.deal_robot_analyse())
                self.assertIn(1800.0, clock.sleep_history)
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()

        # 人脸验证：两次返回并等待 1800s
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=False, robot_kind="face")])
            bridge, clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                op.get_screenshot(dev.serial)
                self.assertFalse(analyser.deal_robot_analyse())
                self.assertIn(1800.0, clock.sleep_history)
                backs = [a for a in dev.action_log if a["action"] == "keyevent" and a["code"] == 4]
                self.assertEqual(len(backs), 2)
            finally:
                analyser.close()
                bridge.stop()

    def test_low_battery_pause_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(battery_level=15, battery_recharge_level=80, rooms=[RoomSpec(countdown_text="00:25")])
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                self.assertTrue(analyser.deal_battery_level())
                self.assertIn(1800.0, clock.sleep_history)
                self.assertEqual(dev.battery_level, 80)
                self.assertEqual(dev.scene, "ZHIBO_LIST")
            finally:
                analyser.close()
                bridge.stop()

    def test_nighttime_shutdown_wait_and_restart_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            random.seed(1)
            dev = VirtualAndroidDevice(
                signin_popup=True,
                rooms=[RoomSpec(has_fudai=True, draw_result="no_win", countdown_text="00:25")],
            )
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(
                tmp, [dev], start_dt=datetime(2026, 6, 1, 3, 0, 0)
            )
            try:
                analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=1)
                self.assertIn(5 * 3600.0, clock.sleep_history)
                self.assertGreaterEqual(clock.now().hour, 8)
                self.assertTrue(dev.app_running)
                self.assertFalse(dev.signin_popup)
                self.assertGreaterEqual(dev.likes_count, 1)
                self.assertGreaterEqual(len(dev.sent_comments), 1)
                self.assertEqual(dev.scene, "LIVE_ROOM")
            finally:
                analyser.close()
                bridge.stop()


if __name__ == "__main__":
    unittest.main()
