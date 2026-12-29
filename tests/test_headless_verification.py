import ast
import contextlib
from datetime import datetime
import inspect
import io
import json
import os
import py_compile
import random
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from PIL import Image

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import config_manager
from Underlying_Operations import underlying_operations
from douyin_fudai import Tee, fudai_analyse
from douyin_guaji import fudai_guaji, main as cli_main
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
        for k, v in config_overrides.items():
            if k == "settings" and isinstance(v, dict) and isinstance(cfg.get("settings"), dict):
                cfg["settings"].update(v)
            else:
                cfg[k] = v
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
            for name in ("config_manager.py", "Underlying_Operations.py", "douyin_fudai.py", "douyin_guaji.py"):
                src = os.path.join(REPO_ROOT, name)
                cfile = os.path.join(tmp, name + "c")
                py_compile.compile(src, cfile=cfile, doraise=True)

    def test_config_json_schema(self):
        cfg_path = os.path.join(REPO_ROOT, "config.json")
        res = config_manager.validate_config(cfg_path)
        self.assertTrue(res["ok"], res["errors"])
        cfg = res["config"]
        for key in ("contains_want", "contains_not_want", "video_comment"):
            self.assertIn(key, cfg)
            self.assertIsInstance(cfg[key], list)
            self.assertTrue(all(isinstance(x, str) for x in cfg[key]))
        self.assertIsInstance(cfg["device_offsets"], dict)
        self.assertIsInstance(cfg["device_nicknames"], dict)
        self.assertIsInstance(cfg["settings"], dict)

    def test_config_manager_and_hygiene_files(self):
        self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, "requirements.txt")))
        self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, ".gitignore")))

        with tempfile.TemporaryDirectory() as tmp:
            # 旧版 4 字段配置无损合并与升级
            legacy_path = os.path.join(tmp, "legacy.json")
            with open(legacy_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "contains_want": ["鱼竿"],
                        "contains_not_want": ["钻石"],
                        "video_comment": ["nice"],
                        "device_offsets": {"DEV1": -10},
                    },
                    f,
                    ensure_ascii=False,
                )
            merged = config_manager.load_full_config(legacy_path)
            self.assertEqual(merged["settings"]["wait_minutes"], 15)
            self.assertEqual(merged["device_nicknames"], {})
            upg = config_manager.init_or_upgrade_config(legacy_path)
            self.assertEqual(upg["action"], "upgraded")
            self.assertEqual(config_manager.load_full_config(legacy_path)["device_offsets"]["DEV1"], -10)
            self.assertEqual(config_manager.load_full_config(legacy_path)["contains_want"], ["鱼竿"])

            # 新建配置
            fresh_path = os.path.join(tmp, "fresh.json")
            created = config_manager.init_or_upgrade_config(fresh_path)
            self.assertEqual(created["action"], "created")
            self.assertTrue(config_manager.validate_config(fresh_path)["ok"])

            # JSON 错误附带行列号
            bad_path = os.path.join(tmp, "bad.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                f.write('{\n  "contains_want": [\n}\n')
            with self.assertRaises(config_manager.ConfigError) as ctx:
                config_manager.load_full_config(bad_path)
            self.assertIsNotNone(ctx.exception.line)
            self.assertIsNotNone(ctx.exception.col)

            # 越界值校验报错
            invalid_path = os.path.join(tmp, "invalid.json")
            with open(invalid_path, "w", encoding="utf-8") as f:
                json.dump({"settings": {"wait_minutes": 0, "min_battery_level": 99, "night_rest_start_hour": 25}}, f)
            v_res = config_manager.validate_config(invalid_path)
            self.assertFalse(v_res["ok"])
            self.assertGreaterEqual(len(v_res["errors"]), 3)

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

    def test_select_device_states_mdns_emulator_and_preferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            devices = [
                VirtualAndroidDevice(serial="UNAUTH01", adb_state="unauthorized"),
                VirtualAndroidDevice(serial="OFFLINE01", adb_state="offline"),
                VirtualAndroidDevice(serial="adb-R5CT123-xyz._adb-tls-connect._tcp", model="S24", brand="samsung"),
                VirtualAndroidDevice(serial="emulator-5554", model="sdk_gphone64", brand="google"),
            ]
            # 直接回车默认选择第 1 台就绪设备（mDNS），并打印 unauthorized/offline 提示
            buf = io.StringIO()
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(
                tmp, devices, input_fn=lambda: ""
            )
            try:
                listed = op.list_devices()
                self.assertEqual(
                    [(d["serial"], d["state"]) for d in listed],
                    [
                        ("UNAUTH01", "unauthorized"),
                        ("OFFLINE01", "offline"),
                        ("adb-R5CT123-xyz._adb-tls-connect._tcp", "device"),
                        ("emulator-5554", "device"),
                    ],
                )
                with contextlib.redirect_stdout(buf):
                    selected = op.select_device(
                        device_nicknames={"adb-R5CT123-xyz._adb-tls-connect._tcp": "主力机"}
                    )
                self.assertEqual(selected, "adb-R5CT123-xyz._adb-tls-connect._tcp")
                out = buf.getvalue()
                self.assertIn("未授权", out)
                self.assertIn("离线", out)
                self.assertIn("主力机", out)

                # 指定设备命中与缺失
                self.assertEqual(op.select_device(preferred_device="emulator-5554"), "emulator-5554")
                self.assertFalse(op.select_device(preferred_device="MISSING_DEV"))

                # 输入 q 取消选择
                op._input_fn = lambda: "q"
                self.assertFalse(op.select_device())
            finally:
                analyser.close()
                bridge.stop()

    def test_override_size_input_text_and_package_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(
                serial="OVRDEV01",
                width=1080,
                height=2400,
                override_size=(720, 1600),
                package_name="com.ss.android.ugc.aweme",
            )
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                self.assertEqual(op.get_device_resolution(dev.serial), (720, 1600))
                op.input_text(dev.serial, "hello world")
                self.assertEqual(dev.raw_typed_texts, ["hello%sworld"])
                self.assertEqual(dev.typed_texts, ["hello world"])
                self.assertEqual(op.get_douyin_package_name(dev.serial), "com.ss.android.ugc.aweme")
            finally:
                analyser.close()
                bridge.stop()

    def test_paddleocr_2x_and_3x_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice()
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
            try:
                # 直接构造临时灰度图用于 analyse_pic_word
                sample_path = os.path.join(pic_dir, "sample.png")
                Image.new("RGB", (100, 40), (255, 255, 255)).save(sample_path)

                class _Engine2x:
                    def ocr(self, _img):
                        return [[[[0, 0], ("你好", 0.99)], [[1, 0], ("福袋", 0.98)]]]

                class _Engine3xDict:
                    def ocr(self, img):
                        if getattr(img, "mode", None) != "RGB":
                            raise ValueError("expect RGB")
                        return [{"rec_texts": ["新版", "OCR"]}]

                class _Engine3xResDict:
                    def ocr(self, _img):
                        return [{"res": {"rec_texts": ["嵌套", "结果"]}}]

                class _ResultObj:
                    rec_texts = ["对象", "文本"]

                class _Engine3xPredictOnly:
                    def predict(self, img):
                        self.last_mode = getattr(img, "mode", None)
                        return [_ResultObj()]

                op.ocr = _Engine2x()
                self.assertEqual(op.analyse_pic_word("sample"), "你好福袋")

                op.ocr = _Engine3xDict()
                self.assertEqual(op.analyse_pic_word("sample"), "新版OCR")

                op.ocr = _Engine3xResDict()
                self.assertEqual(op.analyse_pic_word("sample"), "嵌套结果")

                pred_engine = _Engine3xPredictOnly()
                op.ocr = pred_engine
                self.assertEqual(op.analyse_pic_word("sample"), "对象文本")
                self.assertEqual(pred_engine.last_mode, "RGB")

                # 直接验证 extract_ocr_content 覆盖空值与混合列表
                self.assertEqual(op.extract_ocr_content(None), "")
                self.assertEqual(op.extract_ocr_content([None, {"rec_texts": ["A", "", "B"]}]), "AB")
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

    def test_slider_captcha_multi_resolution(self):
        for width, height in ((720, 1600), (1080, 2400), (1440, 3200)):
            with self.subTest(resolution=f"{width}x{height}"):
                with tempfile.TemporaryDirectory() as tmp:
                    room = RoomSpec(has_fudai=False, robot_kind="slide", robot_slider_distance=260)
                    dev = VirtualAndroidDevice(
                        serial=f"SLIDE{width}X{height}",
                        width=width,
                        height=height,
                        rooms=[room],
                    )
                    bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
                    try:
                        analyser.device_id = dev.serial
                        analyser.resolution_ratio_x, analyser.resolution_ratio_y = op.get_device_resolution(dev.serial)
                        op.get_screenshot(dev.serial)
                        self.assertTrue(analyser.deal_robot_analyse())
                        self.assertEqual(dev.scene, "LIVE_ROOM")
                        self.assertTrue(
                            any(a["action"] == "swipe" and a["result"] == "slider_unlocked" for a in dev.action_log)
                        )
                    finally:
                        analyser.close()
                        bridge.stop()

    def test_16x9_clamping_and_out_of_bounds_cut_pic(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = RoomSpec(has_fudai=True, top_y=1000)
            dev = VirtualAndroidDevice(
                serial="RATIO16X9",
                width=1080,
                height=1920,
                rooms=[room],
                initial_scene="FUDAI_DETAIL",
            )
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                analyser.resolution_ratio_x, analyser.resolution_ratio_y = op.get_device_resolution(dev.serial)
                op.get_screenshot(dev.serial)
                top_y = analyser.find_fudai_detail_top_y()
                self.assertIsNotNone(top_y)

                dev.scene = "LIVE_ROOM"
                self.assertIsNot(analyser.check_have_fudai(), None)

                dev.scene = "ZHIBO_LIST"
                self.assertTrue(analyser.check_zhibo_list_have_zhibo())

                # 越界裁剪必须自动钳制而不抛出 IndexError 或空图异常
                self.assertTrue(op.cut_pic(left_up=(-50, -50), right_down=(2000, 3000), name="clamped"))
                with Image.open(os.path.join(pic_dir, "clamped.png")) as im:
                    self.assertEqual(im.size, (1080, 1920))
                self.assertTrue(op.cut_pic(left_up=(1500, 2500), right_down=(1600, 2600), name="clamped_edge"))
                with Image.open(os.path.join(pic_dir, "clamped_edge.png")) as im:
                    self.assertEqual(im.size, (1, 1))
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

    def test_wait_times_switch_and_iqoo_stop_charging(self):
        # needswitch=False 时连续 4 轮无福袋递增 stats['wait_times'] 并触发切房
        with tempfile.TemporaryDirectory() as tmp:
            rooms = [RoomSpec(has_fudai=False), RoomSpec(has_fudai=False)]
            dev = VirtualAndroidDevice(rooms=rooms)
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                stats = analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=4)
                self.assertEqual(stats["wait_times"], 0)
                self.assertEqual(stats["swipe_times"], 1)
                self.assertEqual(stats["room_switches"], 1)
                self.assertTrue(any(a["action"] == "swipe" and a["result"] == "switched_live_room" for a in dev.action_log))
            finally:
                analyser.close()
                bridge.stop()

        # 非硬编码序列号 + brand=iQOO 在 720x1600 上自动检测并按缩放坐标关闭停止充电弹窗
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(
                serial="IQOO720P01",
                brand="iQOO",
                manufacturer="vivo",
                width=720,
                height=1600,
                rooms=[RoomSpec(closed=True, guess_like=True, stop_charging=True)],
                initial_scene="ZHIBO_LIST",
            )
            bridge, _clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(tmp, [dev])
            try:
                analyser.device_id = dev.serial
                analyser.device_info = op.get_device_info(dev.serial)
                analyser.resolution_ratio_x, analyser.resolution_ratio_y = op.get_device_resolution(dev.serial)
                self.assertTrue(analyser._should_check_stop_charging())
                self.assertTrue(analyser.into_zhibo_from_list(max_attempts=2))
                self.assertFalse(dev.current_room.stop_charging)
                self.assertEqual(dev.scene, "LIVE_ROOM")
                # 确认点击坐标已按 720x1600 缩放 (360, 1435)，而非写死的 (540, 2153)
                # into_zhibo_from_list 在 ZHIBO_LIST 场景下关闭停止充电弹窗
                coords = [
                    (a["x"], a["y"]) for a in dev.action_log
                    if a["action"] == "tap" and a["hit"] and a["scene"] == "ZHIBO_LIST"
                ]
                self.assertIn((360, 1435), coords)
                self.assertNotIn((540, 2153), coords)
            finally:
                analyser.close()
                bridge.stop()

    def test_custom_settings_night_battery_and_no_fudai_debug_pic(self):
        # 关闭夜间休息后 03:00 正常参与抽奖
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=True, draw_result="no_win", countdown_text="00:25")])
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(
                tmp,
                [dev],
                start_dt=datetime(2026, 6, 1, 3, 0, 0),
                config_overrides={"settings": {"night_rest_enabled": False}},
            )
            try:
                stats = analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=1)
                self.assertNotIn(5 * 3600.0, clock.sleep_history)
                self.assertEqual(clock.now().hour, 3)
                self.assertEqual(stats["participated"], 1)
            finally:
                analyser.close()
                bridge.stop()

        # 自定义电量阈值与等待时长 + 瞬态电量读取失败容错
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(battery_level=45, rooms=[RoomSpec(countdown_text="00:25")])
            bridge, clock, _reg, _ocr, op, analyser, _cfg, _pic = _make_harness(
                tmp,
                [dev],
                config_overrides={"settings": {"min_battery_level": 50, "low_battery_wait_seconds": 600}},
            )
            try:
                analyser.device_id = dev.serial
                self.assertFalse(analyser.deal_battery_level(max_checks=1))
                self.assertIn(600.0, clock.sleep_history)
                self.assertEqual(dev.scene, "ZHIBO_LIST")

                with mock.patch.object(op, "get_ballery_level", side_effect=ValueError("malformed dumpsys")):
                    self.assertTrue(analyser.deal_battery_level())
            finally:
                analyser.close()
                bridge.stop()

        # handle_no_fudai_time 保存 *_no_fudai.png 且不误打印“中奖了”
        with tempfile.TemporaryDirectory() as tmp:
            dev = VirtualAndroidDevice(rooms=[RoomSpec(has_fudai=False)])
            bridge, clock, _reg, _ocr, _op, analyser, _cfg, pic_dir = _make_harness(tmp, [dev])
            buf = io.StringIO()
            try:
                analyser.last_find_fudai_time = clock.time() - 1900
                with contextlib.redirect_stdout(buf):
                    analyser.fudai_choujiang(dev.serial, needswitch=False, wait_minutes=15, max_iterations=1)
                debug_pngs = [f for f in os.listdir(pic_dir) if f.endswith("_no_fudai.png")]
                self.assertEqual(len(debug_pngs), 1)
                self.assertNotIn("中奖了", buf.getvalue())
            finally:
                analyser.close()
                bridge.stop()

    def test_rich_stats_and_format_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            rooms = [
                RoomSpec(prize_text="店铺红包", countdown_text="00:25"),
                RoomSpec(prize_text="碳素鱼竿", countdown_text="00:10"),
                RoomSpec(prize_text="碳素鱼竿", draw_result="no_win", countdown_text="00:25"),
                RoomSpec(prize_text="碳素鱼竿", draw_result="coupon", countdown_text="00:25"),
                RoomSpec(prize_text="碳素鱼竿", draw_result="win", countdown_text="00:25"),
            ]
            dev = VirtualAndroidDevice(serial="STATSDEV01", rooms=rooms)
            bridge, _clock, _reg, _ocr, _op, analyser, _cfg, _pic = _make_harness(
                tmp, [dev], config_overrides={"device_nicknames": {"STATSDEV01": "测试机"}}
            )
            try:
                stats = analyser.fudai_choujiang(dev.serial, needswitch=True, wait_minutes=10, max_iterations=5)
                self.assertEqual(stats["iterations"], 5)
                self.assertEqual(stats["fudai_found"], 5)
                self.assertEqual(stats["participated"], 3)
                self.assertEqual(stats["wins"], 1)
                self.assertEqual(stats["no_wins"], 1)
                self.assertEqual(stats["coupons"], 1)
                self.assertEqual(stats["skipped_unwanted"], 1)
                self.assertEqual(stats["skipped_countdown"], 1)
                self.assertEqual(stats["room_switches"], 5)
                summary = analyser.format_summary()
                self.assertIn("测试机(STATSDEV01)", summary)
                self.assertIn("识别福袋: 5 | 参与抽奖: 3", summary)
                self.assertIn("中奖: 1 | 未中奖: 1 | 优惠券: 1", summary)
            finally:
                analyser.close()
                bridge.stop()

    def test_cli_main_flags_interactive_and_keyboard_interrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            d1 = VirtualAndroidDevice(
                serial="CLIDEV01",
                model="Mi14",
                brand="Xiaomi",
                battery_level=88,
                rooms=[RoomSpec(draw_result="no_win", countdown_text="00:25")],
            )
            d2 = VirtualAndroidDevice(
                serial="CLIDEV02",
                model="Mate60",
                brand="HUAWEI",
                battery_level=76,
                rooms=[RoomSpec(draw_result="no_win", countdown_text="00:25")],
            )
            bridge, _clock, _reg, _ocr, op, base_analyser, cfg_path, _pic = _make_harness(tmp, [d1, d2])
            base_analyser.close()
            try:
                op_factory = lambda _args: op

                def make_analyser(injected_op, cfg_p, args):
                    return fudai_analyse(
                        operation=injected_op,
                        config_path=cfg_p,
                        enable_tee=not args.no_log,
                        log_dir=args.log_dir,
                    )

                # --version
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    with self.assertRaises(SystemExit) as exc:
                        cli_main(["--version"])
                self.assertEqual(exc.exception.code, 0)
                self.assertIn("V4.4+", buf.getvalue())

                # --init-config (新建 -> 已是最新)
                new_cfg = os.path.join(tmp, "init_cfg.json")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli_main(["--init-config", "-c", new_cfg]), 0)
                self.assertIn("已创建", buf.getvalue())
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli_main(["--init-config", "-c", new_cfg]), 0)
                self.assertIn("已是最新", buf.getvalue())

                # --list-devices
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(
                        cli_main(["--list-devices", "-c", cfg_path], operation_factory=op_factory),
                        0,
                    )
                self.assertIn("CLIDEV01", buf.getvalue())
                self.assertIn("CLIDEV02", buf.getvalue())
                self.assertIn("1080x2400", buf.getvalue())
                self.assertIn("88%", buf.getvalue())

                # --doctor (OK=0, 损坏配置=1)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(
                        cli_main(["--doctor", "-c", cfg_path], operation_factory=op_factory),
                        0,
                    )
                self.assertIn("PASS", buf.getvalue())

                broken_cfg = os.path.join(tmp, "broken.json")
                with open(broken_cfg, "w", encoding="utf-8") as f:
                    f.write("{broken")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(
                        cli_main(["--doctor", "-c", broken_cfg], operation_factory=op_factory),
                        1,
                    )
                self.assertIn("FAIL", buf.getvalue())

                # 参数直连运行 + --no-log 不生成日志文件
                log_dir = os.path.join(tmp, "cli_logs")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli_main(
                        [
                            "--device", "CLIDEV01",
                            "--switch",
                            "--wait-minutes", "10",
                            "--max-iterations", "1",
                            "--no-log",
                            "--log-dir", log_dir,
                            "-c", cfg_path,
                        ],
                        operation_factory=op_factory,
                        analyser_factory=make_analyser,
                    )
                self.assertEqual(rc, 0)
                self.assertFalse(os.path.exists(log_dir))
                self.assertIn("挂机运行统计", buf.getvalue())
                self.assertIn("参与抽奖: 1", buf.getvalue())
                self.assertIn("未中奖: 1", buf.getvalue())
                self.assertTrue(any(a["action"] == "swipe" and a["result"] == "switched_live_room" for a in d1.action_log))

                # --interactive 取消启动
                cancel_answers = iter(["1", "n", "", "n"])
                op._input_fn = lambda: next(cancel_answers)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli_main(
                        ["--interactive", "--no-log", "-c", cfg_path],
                        operation_factory=op_factory,
                        analyser_factory=make_analyser,
                        input_fn=op._input_fn,
                    )
                self.assertEqual(rc, 0)
                self.assertIn("已取消启动", buf.getvalue())

                # --interactive 确认启动
                ok_answers = iter(["2", "y", "12", "y"])
                op._input_fn = lambda: next(ok_answers)
                captured = {}

                def capture_analyser(injected_op, cfg_p, args):
                    inst = make_analyser(injected_op, cfg_p, args)
                    orig_fn = inst.fudai_choujiang

                    def wrapped(dev_id="", needswitch=False, wait_minutes=15, max_iterations=None, stop_condition=None):
                        captured["args"] = (dev_id, needswitch, wait_minutes)
                        return orig_fn(dev_id, needswitch, wait_minutes, max_iterations=1, stop_condition=stop_condition)

                    inst.fudai_choujiang = wrapped
                    return inst

                rc = cli_main(
                    ["--interactive", "--no-log", "-c", cfg_path],
                    operation_factory=op_factory,
                    analyser_factory=capture_analyser,
                    input_fn=op._input_fn,
                )
                self.assertEqual(rc, 0)
                self.assertEqual(captured["args"], ("CLIDEV02", True, 12))

                # KeyboardInterrupt 优雅退出返回 0 并打印摘要
                def interrupt_analyser(injected_op, cfg_p, args):
                    inst = make_analyser(injected_op, cfg_p, args)

                    def raise_interrupt(*_a, **_kw):
                        inst.device_id = "CLIDEV01"
                        inst.last_stats = {"iterations": 3, "participated": 2, "wins": 1, "start_time": injected_op.now_time()}
                        raise KeyboardInterrupt()

                    inst.fudai_choujiang = raise_interrupt
                    return inst

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli_main(
                        ["--device", "CLIDEV01", "--no-log", "-c", cfg_path],
                        operation_factory=op_factory,
                        analyser_factory=interrupt_analyser,
                    )
                self.assertEqual(rc, 0)
                self.assertIn("收到中断信号", buf.getvalue())
                self.assertIn("主循环轮次: 3", buf.getvalue())
            finally:
                bridge.stop()


if __name__ == "__main__":
    unittest.main()
