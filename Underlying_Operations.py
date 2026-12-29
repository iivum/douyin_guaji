import inspect
import json
import logging
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from PIL import Image

from config_manager import validate_config

try:
    import numpy as np
except ImportError:
    np = None


def resolve_adb_bin(adb_bin=None):
    """按优先级自动发现 adb 可执行文件路径（支持 Windows/macOS/Linux）。"""
    if adb_bin:
        return adb_bin
    env_adb = os.environ.get("DOUYIN_ADB_BIN")
    if env_adb:
        return env_adb
    found = shutil.which("adb")
    if found:
        return found

    exe_name = "adb.exe" if os.name == "nt" else "adb"
    sdk_roots = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        os.path.join(os.path.expanduser("~"), "Android", "Sdk"),
        os.path.join(os.path.expanduser("~"), "Library", "Android", "sdk"),
    ]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        sdk_roots.append(os.path.join(local_app_data, "Android", "Sdk"))
    sdk_roots.append("/opt/android-sdk")

    for root in sdk_roots:
        if not root:
            continue
        candidate = os.path.join(root, "platform-tools", exe_name)
        if os.path.isfile(candidate):
            return candidate
    return "adb"


class SystemClock:
    """默认系统时钟"""

    def now(self):
        return datetime.now()

    def time(self):
        return time.time()

    def sleep(self, seconds):
        time.sleep(seconds)


class underlying_operations:
    """底层操作类"""

    def __init__(self, ocr_engine=None, adb_bin=None, pic_dir=None, target_pic_dir=None, clock=None, input_fn=None):
        self._ocr = ocr_engine
        self.adb_bin = resolve_adb_bin(adb_bin)
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.pic_dir = pic_dir or os.path.join(base_dir, 'pic')
        self.target_pic_dir = target_pic_dir or os.path.join(base_dir, 'target_pic')
        self.clock = clock or SystemClock()
        self._input_fn = input_fn or input

    @property
    def ocr(self):
        return self._get_ocr()

    @ocr.setter
    def ocr(self, value):
        self._ocr = value

    def _get_ocr(self):
        """按需延迟初始化 PaddleOCR，兼容 2.x 与 3.x 初始化签名。"""
        if self._ocr is None:
            try:
                from paddleocr import PaddleOCR
            except ImportError as exc:
                raise ImportError("请先安装 OCR 依赖: pip install -r requirements.txt") from exc

            kwargs = {}
            try:
                sig = inspect.signature(PaddleOCR.__init__)
                params = sig.parameters
                if "lang" in params:
                    kwargs["lang"] = "ch"
                if "show_log" in params:
                    kwargs["show_log"] = False
            except (TypeError, ValueError):
                pass
            self._ocr = PaddleOCR(**kwargs)
            logging.disable(logging.DEBUG)
            logging.disable(logging.WARNING)
        return self._ocr

    def _invoke_ocr(self, ocr, img):
        """兼容 PaddleOCR 2.x (.ocr 灰度) 与 3.x (RGB/.predict)。"""
        arr = np.array(img) if np is not None else img
        if hasattr(ocr, "ocr"):
            try:
                return ocr.ocr(arr)
            except (TypeError, ValueError):
                rgb_img = img.convert('RGB')
                rgb_arr = np.array(rgb_img) if np is not None else rgb_img
                try:
                    return ocr.ocr(rgb_arr)
                except (TypeError, ValueError):
                    if hasattr(ocr, "predict"):
                        return ocr.predict(rgb_arr)
                    raise
        if hasattr(ocr, "predict"):
            rgb_img = img.convert('RGB')
            rgb_arr = np.array(rgb_img) if np is not None else rgb_img
            return ocr.predict(rgb_arr)
        raise AttributeError("OCR engine must expose .ocr() or .predict()")

    def now_time(self):
        """获取当前时间戳（可通过 clock 注入虚拟时钟）"""
        return self.clock.time()

    def _run_adb(self, args, capture_output=False, check=False):
        """跨平台执行 adb 命令（参数列表模式，不依赖 shell 或平台专用过滤命令）"""
        cmd = [self.adb_bin] + [str(a) for a in args]
        return subprocess.run(
            cmd,
            capture_output=capture_output,
            text=capture_output,
            encoding='utf-8' if capture_output else None,
            errors='replace' if capture_output else None,
            check=check,
        )

    def list_devices(self):
        """解析 adb devices 输出，兼容 USB、WiFi IP:port、mDNS 无线调试与模拟器序列号。"""
        try:
            result = self._run_adb(['devices'], capture_output=True)
        except OSError as exc:
            print(f"无法执行 adb ({self.adb_bin}): {exc}")
            return []
        output = result.stdout or ''
        devices = []
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line or line.startswith('*') or line.lower().startswith('list of devices'):
                continue
            parts = line.split()
            if len(parts) >= 2:
                devices.append({"serial": parts[0], "state": parts[1]})
        return devices

    def get_device_info(self, device_id):
        """获取设备基础属性，读取失败时返回空字符串字段而非抛出异常。"""
        props = {
            "manufacturer": "ro.product.manufacturer",
            "brand": "ro.product.brand",
            "model": "ro.product.model",
            "device": "ro.product.device",
        }
        info = {}
        for key, prop in props.items():
            try:
                res = self._run_adb(['-s', device_id, 'shell', 'getprop', prop], capture_output=True)
                info[key] = (res.stdout or '').strip() if res.returncode == 0 else ''
            except OSError:
                info[key] = ''
        return info

    def _format_device_desc(self, serial, info=None, device_nicknames=None):
        label = serial
        if isinstance(device_nicknames, dict) and device_nicknames.get(serial):
            label = f"{device_nicknames[serial]} ({serial})"
        if info:
            details = " ".join(p for p in (info.get("brand") or info.get("manufacturer"), info.get("model") or info.get("device")) if p)
            if details:
                return f"{label} --- {details}"
        return label

    def select_device(self, preferred_device=None, device_nicknames=None):
        """选择需要连接的设备，支持指定序列号、异常状态提示与交互式选择。"""
        all_devices = self.list_devices()
        ready = [d["serial"] for d in all_devices if d["state"] == "device"]
        unauthorized = [d["serial"] for d in all_devices if d["state"] == "unauthorized"]
        offline = [d["serial"] for d in all_devices if d["state"] == "offline"]

        if unauthorized:
            print(f"提示：检测到未授权设备 {', '.join(unauthorized)}，请在手机弹窗点击“允许 USB 调试”后重试。")
        if offline:
            print(f"提示：检测到离线设备 {', '.join(offline)}，请重新插拔数据线或执行 `adb reconnect` / `adb kill-server`。")

        if preferred_device:
            if preferred_device in ready:
                print(f"已选择指定设备: {self._format_device_desc(preferred_device, device_nicknames=device_nicknames)}")
                return preferred_device
            avail = ", ".join(ready) if ready else "无"
            print(f"未找到就绪的指定设备 '{preferred_device}'，当前可用设备: {avail}")
            return False

        devicenum = len(ready)
        if devicenum == 0:
            print("当前无设备连接电脑,请检查设备连接情况!")
            return False
        elif devicenum == 1:
            print("当前有一台设备连接，编号:%s." % ready[0])
            return ready[0]
        else:
            print("当前存在多台设备连接! 输入数字选择对应设备（直接回车默认选 1，输入 q 取消）:")
            dictdevice = {}
            for i, serial in enumerate(ready):
                info = self.get_device_info(serial)
                print("%s: %s" % (i + 1, self._format_device_desc(serial, info=info, device_nicknames=device_nicknames)))
                dictdevice[i + 1] = serial
            while True:
                try:
                    raw_num = self._input_fn()
                except (EOFError, KeyboardInterrupt):
                    print("已取消设备选择")
                    return False
                text = "" if raw_num is None else str(raw_num).strip()
                if text == "":
                    return dictdevice[1]
                if text.lower() in ("q", "quit", "exit"):
                    print("已取消设备选择")
                    return False
                try:
                    num = int(text)
                except ValueError:
                    print('输入不正确，请重新输入（回车选 1，q 取消）：')
                    continue
                if num in dictdevice:
                    return dictdevice[num]
                print('输入不正确，请重新输入（回车选 1，q 取消）：')

    def get_screenshot(self, device_id, path='pic'):
        """截图3个adb命令需要2S左右的时间"""
        if path == 'pic':
            save_dir = self.pic_dir
        else:
            save_dir = self.target_pic_dir
        if not os.path.exists(save_dir):
            os.makedirs(save_dir, exist_ok=True)
        try:
            self._run_adb(
                ['-s', device_id, 'shell', 'screencap', '-p', '/sdcard/DCIM/screenshot.png'],
                check=True,
            )  # -p: save the file as a png
            self._run_adb(
                ['-s', device_id, 'pull', '/sdcard/DCIM/screenshot.png', save_dir],
                capture_output=True,
                check=True,
            )
            timetag = self.clock.now().strftime('%H:%M:%S')
            print("{} 获取屏幕截图".format(timetag))
            return True
        except (subprocess.CalledProcessError, OSError):
            try:
                self._run_adb(
                    ['-s', device_id, 'shell', 'screencap', '-p', '/sdcard/DCIM/screenshot1.png'],
                    check=True,
                )
                self._run_adb(
                    ['-s', device_id, 'shell', 'mv', '/sdcard/DCIM/screenshot1.png', '/sdcard/DCIM/screenshot.png'],
                    check=True,
                )
                self._run_adb(
                    ['-s', device_id, 'pull', '/sdcard/DCIM/screenshot.png', save_dir],
                    capture_output=True,
                    check=True,
                )
                timetag = self.clock.now().strftime('%H:%M:%S')
                print("{} 获取屏幕截图".format(timetag))
                return True
            except (subprocess.CalledProcessError, OSError) as e:
                print(f"截图兜底失败: {e}")
                return False

    def get_current_hour(self):
        """获取当前的时间小时数"""
        time_hour = self.clock.now().strftime('%H')
        print("当前时间{}点".format(time_hour))
        return int(time_hour)

    def click_confirm(self, device_id):
        """点击确认键"""
        self._run_adb(['-s', device_id, 'shell', 'input', 'keyevent', '66'])
        print("点击确认键")

    def click_back(self, device_id):
        """点击返回键"""
        self._run_adb(['-s', device_id, 'shell', 'input', 'keyevent', '4'])
        print("点击返回键")

    def get_ballery_level(self, device_id):
        """获取设备电量信息"""
        battery_info = self._run_adb(['-s', device_id, 'shell', 'dumpsys', 'battery'], capture_output=True)
        battery_info_string = battery_info.stdout or ''
        match = re.search(r'level:\s*(\d+)', battery_info_string)
        if not match:
            raise ValueError("Could not find battery level in adb output")
        battery_level = int(match.group(1))
        print("设备当前电量为{}".format(battery_level))
        return battery_level

    def get_device_resolution(self, device_id):
        """获取设备分辨率（优先使用 Override size，其次 Physical size）。"""
        resolution_info = self._run_adb(['-s', device_id, 'shell', 'wm', 'size'], capture_output=True)
        resolution_info_string = resolution_info.stdout or ''
        match = re.search(r'Override size:\s*(\d+)x(\d+)', resolution_info_string)
        if not match:
            match = re.search(r'Physical size:\s*(\d+)x(\d+)', resolution_info_string)
        if match:
            width = int(match.group(1))
            height = int(match.group(2))
            print("设备分辨率为：{}*{}".format(width, height))
            return width, height
        else:
            raise ValueError("Could not find resolution in adb output")

    def _capture_named_pic(self, device_id, filename):
        if not os.path.exists(self.pic_dir):
            os.makedirs(self.pic_dir, exist_ok=True)
        dest_path = os.path.join(self.pic_dir, filename)
        self._run_adb(
            ['-s', device_id, 'shell', 'screencap', '-p', '/sdcard/DCIM/screenshot.png']
        )
        self._run_adb(
            ['-s', device_id, 'pull', '/sdcard/DCIM/screenshot.png', dest_path],
            capture_output=True,
        )
        self._run_adb(['-s', device_id, 'shell', 'rm', '/sdcard/DCIM/screenshot.png'])
        return dest_path

    def save_reward_pic(self, device_id):
        """保存中奖截图并清理手机端临时文件。"""
        timepic = self.clock.now().strftime('%Y-%m-%d-%H-%M-%S')
        filename = f'{timepic}.png'
        self._capture_named_pic(device_id, filename)
        print("中奖了，点击领奖，保存中奖图片{}".format(filename))

    def save_debug_pic(self, device_id, tag="debug"):
        """保存调试截图并清理手机端临时文件。"""
        safe_tag = re.sub(r'[^A-Za-z0-9_-]+', '_', str(tag)).strip('_') or "debug"
        timepic = self.clock.now().strftime('%Y-%m-%d-%H-%M-%S')
        filename = f'{timepic}_{safe_tag}.png'
        self._capture_named_pic(device_id, filename)
        print(f"保存调试截图：{filename}")
        return os.path.join(self.pic_dir, filename)

    def cut_pic(self, left_up=(0, 63), right_down=(1080, 1620), target='', name=''):
        '''裁剪图片，获取需要的区域小图片方便识别（自动限制在图像边界内）'''
        if target == '' or target == False:
            save_dir = self.pic_dir
        else:
            save_dir = os.path.join(self.pic_dir, target)
        os.makedirs(save_dir, exist_ok=True)
        pic1_path = os.path.join(save_dir, 'screenshot.png')
        if name == '':
            cut_pic_path = os.path.join(save_dir, 'cut.png')
        else:
            cut_pic_path = os.path.join(save_dir, name + '.png')
        with Image.open(pic1_path) as pic:
            w, h = pic.size
            x1 = max(0, min(int(left_up[0]), max(0, w - 1)))
            y1 = max(0, min(int(left_up[1]), max(0, h - 1)))
            x2 = max(x1 + 1, min(int(right_down[0]), w))
            y2 = max(y1 + 1, min(int(right_down[1]), h))
            pic.crop((x1, y1, x2, y2)).save(cut_pic_path)
        return True

    def analyse_pic_word(self, picname='', change_color=0):
        """识别图像中的文字, change_color=1或2为不同的二值化模式，其他不做处理"""
        if picname == '':
            pic = os.path.join(self.pic_dir, 'cut.png')
        else:
            pic = os.path.join(self.pic_dir, picname + '.png')
        with Image.open(pic) as raw_img:
            img = raw_img.convert('L')  # 转换为灰度图
        if change_color == 1:
            img = img.point(lambda x: 0 if x < 128 else 255)  # 二值化
        elif change_color == 2:
            img = img.point(lambda x: 0 if x < 180 else 255)  # 二值化
        result = self._invoke_ocr(self._get_ocr(), img)
        if not result or result == [None]:
            return ''
        return self.extract_ocr_content(result)

    def extract_ocr_content(self, content=None):
        """对OCR识别到的内容进行取值和拼接，兼容 PaddleOCR 2.x 与 3.x 返回格式。"""
        if not content:
            return ''
        extracted_content = []

        def _collect(node):
            if node is None:
                return
            if isinstance(node, dict):
                if isinstance(node.get("rec_texts"), (list, tuple)):
                    extracted_content.extend(str(t) for t in node["rec_texts"] if t)
                elif "res" in node:
                    _collect(node["res"])
                return
            if hasattr(node, "rec_texts") and isinstance(getattr(node, "rec_texts"), (list, tuple)):
                extracted_content.extend(str(t) for t in node.rec_texts if t)
                return
            if isinstance(node, (list, tuple)):
                for item in node:
                    if item is None:
                        continue
                    if isinstance(item, dict) or hasattr(item, "rec_texts"):
                        _collect(item)
                    elif (
                        isinstance(item, (list, tuple))
                        and len(item) >= 2
                        and isinstance(item[1], (list, tuple))
                        and len(item[1]) >= 1
                        and isinstance(item[1][0], str)
                    ):
                        if item[1][0]:
                            extracted_content.append(item[1][0])
                    elif isinstance(item, (list, tuple)):
                        _collect(item)

        _collect(content)
        return ''.join(extracted_content)

    def delay(self, seconds=1):
        self.clock.sleep(seconds)

    def random_delay(self, min_seconds=1, max_seconds=100):
        """等待随机的时长"""
        random_wait_seconds = random.randint(min_seconds, max_seconds)
        print("随机等待{}秒.".format(random_wait_seconds))
        self.delay(random_wait_seconds)

    def check_countdown(self, last_time=''):
        """对倒计时时间进行转化，变成秒存储"""
        try:
            last_time = ''.join([char for char in last_time if char.isdigit()])
            if len(last_time) == 4:
                minutes = int(last_time[:2])
                seconds = int(last_time[2:])
            else:
                print("时间格式异常")
                return False
            # 转换为总秒数
            total_seconds = minutes * 60 + seconds
            print("剩余总秒数：", total_seconds)
            if total_seconds > 900:  # 如果识别到的分钟大于15，说明识别异常了，按15分钟处理
                total_seconds = 890
            now = self.clock.now()
            future_time = now + timedelta(seconds=total_seconds)
            # 将到期时间转换为时间戳
            future_timestamp = future_time.timestamp()
            future_datetime = datetime.fromtimestamp(future_timestamp)
            formatted_future_time = future_datetime.strftime('%Y-%m-%d %H:%M:%S')
            print("预计开奖时间：", formatted_future_time)
            return total_seconds, future_timestamp
        except ValueError:
            print("输入的字符串不是有效的时间格式")
            return False

    def swipe(self, device_id, left_up_x=0, left_up_y=0, right_down_x=1080, right_down_y=1500, steps=200):
        """划动屏幕"""
        self._run_adb([
            '-s', device_id, 'shell', 'input', 'swipe',
            left_up_x, left_up_y, right_down_x, right_down_y, steps,
        ])

    def click(self, device_id, x=500, y=500):
        """点击坐标位置"""
        self._run_adb(['-s', device_id, 'shell', 'input', 'tap', x, y])

    def input_text(self, device_id: str, text: str):
        """输入文本（按 Android input text 规则将空格编码为 %s）。"""
        try:
            encoded = str(text).replace(" ", "%s")
            quoted = shlex.quote(encoded)
            self._run_adb(['-s', device_id, 'shell', 'input', 'text', quoted], check=True)
        except Exception:
            self._run_adb(['-s', device_id, 'shell', 'input', 'text', 'good!'])

    def get_douyin_package_name(self, device_id):
        """获取抖音app的包名（优先匹配正式版与极速版主包名）。"""
        try:
            result = self._run_adb(['-s', device_id, 'shell', 'pm', 'list', 'packages'], capture_output=True)
            output = result.stdout or ''
            candidates = []
            for line in output.splitlines():
                if "aweme" in line and ":" in line:
                    candidates.append(line.split(":", 1)[1].strip())
            for preferred in ("com.ss.android.ugc.aweme", "com.ss.android.ugc.aweme.lite"):
                if preferred in candidates:
                    return preferred
            return candidates[0] if candidates else None
        except Exception as e:
            print(f"获取包名时出错: {e}")
        return None

    def get_douyin_activity_name(self, device_id, package_name):
        if not package_name:
            return None
        try:
            result = self._run_adb(
                ['-s', device_id, 'shell', 'dumpsys', 'package', package_name],
                capture_output=True,
            )
            output = result.stdout or ''
            target_prefix = package_name + "/"
            for line in output.splitlines():
                if "activity" in line.lower() and package_name in line:
                    parts = line.split()
                    for part in parts:
                        if target_prefix in part:
                            return part
        except Exception as e:
            print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 获取活动名时出错: {e}")
        return None

    def start_douyin_app(self, device_id):
        """启动抖音"""
        try:
            package_name = self.get_douyin_package_name(device_id)
            component = self.get_douyin_activity_name(device_id, package_name)
            if not package_name or not component:
                print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 未找到可启动的抖音包名或活动名")
                return False
            self._run_adb(['-s', device_id, 'shell', 'am', 'start', '-n', component])
            print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 已在设备 {device_id} 启动: {package_name}")
            self.delay(3)
            return True
        except Exception as e:
            print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 启动应用时出错: {e}")
            return False

    def stop_douyin_app(self, device_id):
        """强制关闭抖音"""
        try:
            package_name = self.get_douyin_package_name(device_id)
            if not package_name:
                print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 未找到抖音包名，无法关闭")
                return False
            self._run_adb(['-s', device_id, 'shell', 'am', 'force-stop', package_name])
            print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 已在设备 {device_id} 关闭: {package_name}")
            self.delay(2)
            return True
        except Exception as e:
            print(f"[{self.clock.now().strftime('%Y-%m-%d  %H:%M:%S')}] 关闭应用时出错: {e}")
            return False

    def diagnose_environment(self, config_path="config.json"):
        """执行环境、配置、ADB 与连接设备自检，供 --doctor 使用。"""
        checks = []

        def add(name, status, detail):
            checks.append({"name": name, "status": status, "detail": detail})

        py_ok = sys.version_info >= (3, 10)
        add(
            "python",
            "OK" if py_ok else "WARN",
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}" + ("" if py_ok else "（建议 Python 3.10+）"),
        )
        try:
            import PIL
            add("pillow", "OK", getattr(PIL, "__version__", "installed"))
        except ImportError:
            add("pillow", "FAIL", "未安装 Pillow，请运行: pip install -r requirements.txt")

        if np is not None:
            add("numpy", "OK", getattr(np, "__version__", "installed"))
        else:
            add("numpy", "WARN", "未安装 numpy（运行真机 OCR 时建议安装: pip install -r requirements.txt）")

        if self._ocr is not None:
            add("ocr", "OK", f"已注入自定义引擎 ({type(self._ocr).__name__})")
        else:
            try:
                import importlib.util
                if importlib.util.find_spec("paddleocr") is not None:
                    add("ocr", "OK", "检测到 paddleocr（支持 2.x/3.x 延迟加载）")
                else:
                    add("ocr", "WARN", "未安装 paddleocr（真机挂机需安装: pip install -r requirements.txt）")
            except Exception as exc:
                add("ocr", "WARN", f"检测 paddleocr 失败: {exc}")

        cfg_report = validate_config(config_path)
        if cfg_report["ok"]:
            detail = config_path
            status = "WARN" if cfg_report["warnings"] else "OK"
            if cfg_report["warnings"]:
                detail += "；提示: " + "；".join(cfg_report["warnings"])
            add("config", status, detail)
        else:
            add("config", "FAIL", "；".join(cfg_report["errors"]))

        adb_ok = False
        try:
            res = self._run_adb(['version'], capture_output=True)
            first_line = (res.stdout or res.stderr or '').splitlines()
            if res.returncode == 0:
                adb_ok = True
                add("adb", "OK", f"{self.adb_bin} ({first_line[0].strip() if first_line else 'OK'})")
            else:
                add("adb", "FAIL", f"adb 执行异常: {first_line[0].strip() if first_line else res.returncode}")
        except OSError as exc:
            add("adb", "FAIL", f"未找到可用的 adb ({self.adb_bin}): {exc}（请安装 Android platform-tools 或传入 --adb-bin）")

        devices = self.list_devices() if adb_ok else []
        ready = [d["serial"] for d in devices if d["state"] == "device"]
        unauthorized = [d["serial"] for d in devices if d["state"] == "unauthorized"]
        offline = [d["serial"] for d in devices if d["state"] == "offline"]
        if ready:
            add("devices", "OK", f"就绪 {len(ready)} 台: {', '.join(ready)}")
        elif unauthorized:
            add("devices", "WARN", f"未授权: {', '.join(unauthorized)}（请在手机允许 USB 调试）")
        elif offline:
            add("devices", "WARN", f"离线: {', '.join(offline)}（请检查数据线或重连 ADB）")
        else:
            add("devices", "WARN", "未检测到已连接设备（无设备时可运行无头测试验证）")

        ok = not any(c["status"] == "FAIL" for c in checks)
        return {"ok": ok, "checks": checks, "devices": devices}

    def __del__(self):
        if hasattr(self, 'log_file') and self.log_file is not None:
            try:
                self.log_file.close()
            except Exception:
                pass

    def load_config(self, config_path="config.json", key="contains_want"):
        """从配置文件中加载数据"""
        default = {} if key in ("device_offsets", "device_nicknames", "settings") else []
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as file:
                config = json.load(file)
                return config.get(key, default)
        return default

    def update_config_with_offsets(self, config_path="config.json", device_offsets=None):
        """
        更新设备偏移值到配置文件
        仅新增未写入过的设备偏移值，不覆盖已存在的记录。
        """
        if device_offsets is None:
            device_offsets = {}

        if os.path.exists(config_path):
            with open(config_path, 'r', encoding='utf-8') as file:
                try:
                    config = json.load(file)
                except Exception:
                    config = {}
        else:
            config = {}

        existing_map = config.get('device_offsets', {})
        # 仅合并未存在的条目
        new_entries = {device_id: offset for device_id, offset in device_offsets.items() if device_id not in existing_map}
        if not new_entries:
            return False

        existing_map.update(new_entries)
        config['device_offsets'] = existing_map
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
        return True
