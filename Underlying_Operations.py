import subprocess
from datetime import datetime, timedelta
import os
import shlex
import time
from PIL import Image
import logging
import re
import random
import json

try:
    import numpy as np
except ImportError:
    np = None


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
        self.adb_bin = adb_bin or os.environ.get("DOUYIN_ADB_BIN", "adb")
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
        """按需延迟初始化 PaddleOCR，避免无 OCR 依赖环境下导入或构造失败"""
        if self._ocr is None:
            from paddleocr import PaddleOCR
            self._ocr = PaddleOCR()
            logging.disable(logging.DEBUG)
            logging.disable(logging.WARNING)
        return self._ocr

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

    def select_device(self):
        """选择需要连接的设备"""
        result = self._run_adb(['devices'], capture_output=True)
        totalstring = result.stdout or ''
        # print(totalstring)
        pattern = r'(\b(?:[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?::[0-9]+)?|[A-Za-z0-9]{8,})\b)\s*device\b'
        devicelist = re.findall(pattern, totalstring)
        # devicelist = re.compile(r'(\w*)\s*device\b').findall(totalstring)
        devicenum = len(devicelist)
        if devicenum == 0:
            print("当前无设备连接电脑,请检查设备连接情况!")
            return False
        elif devicenum == 1:
            print("当前有一台设备连接，编号:%s." % devicelist[0])
            return devicelist[0]
        else:
            print("当前存在多台设备连接! 输入数字选择对应设备:")
            dictdevice = {}
            for i in range(devicenum):
                prop_result = self._run_adb(
                    ['-s', devicelist[i], 'shell', 'getprop', 'ro.product.device'],
                    capture_output=True,
                )
                modestring = (prop_result.stdout or '').strip()  # 去除掉自动生成的回车
                print("%s:%s---%s" % (i + 1, devicelist[i], modestring))
                dictdevice[i + 1] = devicelist[i]
            while True:
                raw_num = self._input_fn()
                try:
                    num = int(raw_num)
                except (TypeError, ValueError):
                    print('输入不正确，请重新输入：')
                    continue
                if num in dictdevice:
                    return dictdevice[num]
                print('输入不正确，请重新输入：')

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
        """获取设备分辨率"""
        resolution_info = self._run_adb(['-s', device_id, 'shell', 'wm', 'size'], capture_output=True)
        resolution_info_string = resolution_info.stdout or ''
        match = re.search(r'Physical size: (\d+)x(\d+)', resolution_info_string)
        if match:
            width = int(match.group(1))
            height = int(match.group(2))
            print("设备分辨率为：{}*{}".format(width, height))
            return width, height
        else:
            raise ValueError("Could not find resolution in adb output")

    def save_reward_pic(self, device_id):
        if not os.path.exists(self.pic_dir):
            os.makedirs(self.pic_dir, exist_ok=True)
        timepic = self.clock.now().strftime('%Y-%m-%d-%H-%M-%S')
        dest_path = os.path.join(self.pic_dir, f'{timepic}.png')
        self._run_adb(
            ['-s', device_id, 'shell', 'screencap', '-p', '/sdcard/DCIM/screenshot.png']
        )  # 截图获奖的界面
        self._run_adb(
            ['-s', device_id, 'pull', '/sdcard/DCIM/screenshot.png', dest_path],
            capture_output=True,
        )
        self._run_adb(['-s', device_id, 'shell', 'rm', '/sdcard/DCIM/screenshot.png'])
        print("中奖了，点击领奖，保存中奖图片{}.png".format(timepic))

    def cut_pic(self, left_up=(0, 63), right_down=(1080, 1620), target='', name=''):
        '''裁剪图片，获取需要的区域小图片方便识别'''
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
            pic.crop((left_up[0], left_up[1], right_down[0], right_down[1])).save(cut_pic_path)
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
        # img.save(pic)
        # img.show()
        ocr_input = np.array(img) if np is not None else img
        result = self._get_ocr().ocr(ocr_input)
        if not result or result[0] is None:
            return ''
        return self.extract_ocr_content(result)

    def extract_ocr_content(self, content=None):
        """对OCR识别到的内容进行取值和拼接，变成完整的一段内容"""
        if not content or not content[0]:
            return ''
        ocr_result = content
        extracted_content = []
        for item in ocr_result[0]:  # item 的结构为 [位置信息, (识别内容, 置信度)]
            extracted_content.append(item[1][0])
        contains = ''.join(context for context in extracted_content if context)
        # print(contain)
        return contains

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
                # minutes, seconds = map(int, last_time.split(':'))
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
            # 将datetime对象格式化为通常的时间格式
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
        """输入文本"""
        try:
            quoted = shlex.quote(str(text))
            self._run_adb(['-s', device_id, 'shell', 'input', 'text', quoted], check=True)
        except Exception:
            self._run_adb(['-s', device_id, 'shell', 'input', 'text', 'good!'])

    def get_douyin_package_name(self, device_id):
        """获取抖音app的包名"""
        try:
            result = self._run_adb(['-s', device_id, 'shell', 'pm', 'list', 'packages'], capture_output=True)
            output = result.stdout or ''
            for line in output.splitlines():
                if "aweme" in line and ":" in line:
                    # 解析出包名
                    return line.split(":", 1)[1].strip()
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

    def __del__(self):
        if hasattr(self, 'log_file'):
            self.log_file.close()

    def load_config(self, config_path="config.json", key="contains_want"):
        """从配置文件中加载数据"""
        default = {} if key == "device_offsets" else []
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
