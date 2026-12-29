import os
import random
import sys
import time
from PIL import Image
from datetime import datetime
from Underlying_Operations import underlying_operations
from config_manager import DEFAULT_SETTINGS, load_full_config
import json

"""
    当前版本
    V4.4
    """

class Tee(object):
    """重写print的函数"""

    def __init__(self, *files):
        self.files = files

    def write(self, obj):
        for f in self.files:
            try:
                f.write(obj)
                f.flush()
            except UnicodeEncodeError:
                enc = getattr(f, 'encoding', None) or 'utf-8'
                safe_obj = str(obj).encode(enc, errors='replace').decode(enc, errors='replace')
                f.write(safe_obj)
                f.flush()

    def flush(self):
        for f in self.files:
            f.flush()


class fudai_analyse:
    """福袋抽奖相关操作类"""

    def __init__(self, operation=None, config_path=None, log_path=None, enable_tee=True, log_dir=None):
        self.device_id = 'xxxxxxxx'
        self.device_info = {}
        self.y_pianyi = 0  # 应用于不同型号手机，图标相对屏幕的高度位置有偏差
        self.resolution_ratio_x = 1080
        self.resolution_ratio_y = 2400
        self.operation = operation if operation is not None else underlying_operations()
        self.pic_dir = self.operation.pic_dir
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.config_path = config_path if config_path is not None else os.path.join(base_dir, "config.json")
        cfg = load_full_config(self.config_path)
        self.contains_not_want = cfg.get("contains_not_want", [])
        self.contains_want = cfg.get("contains_want", [])
        self.video_comments = cfg.get("video_comment", [])
        offsets = cfg.get("device_offsets", {})
        self.device_offsets = offsets if isinstance(offsets, dict) else {}
        nicknames = cfg.get("device_nicknames", {})
        self.device_nicknames = nicknames if isinstance(nicknames, dict) else {}
        settings = dict(DEFAULT_SETTINGS)
        if isinstance(cfg.get("settings"), dict):
            settings.update(cfg["settings"])
        self.settings = settings
        self.log_path = None
        self.last_stats = None

        self._orig_stdout = sys.stdout
        self._tee = None
        self.log_file = None
        should_log = enable_tee and (log_path is not None or bool(self.settings.get("save_logs", True)))
        if should_log:
            if log_path is None:
                timepic = self.operation.clock.now().strftime('%Y-%m-%d-%H-%M')
                target_log_dir = log_dir if log_dir is not None else os.path.join(base_dir, self.settings.get("log_dir", "logs"))
                os.makedirs(target_log_dir, exist_ok=True)
                log_path = os.path.join(target_log_dir, timepic + '.log')
            else:
                parent = os.path.dirname(os.path.abspath(log_path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
            self.log_path = log_path
            self.log_file = open(log_path, 'w', encoding='utf-8')
            self._tee = Tee(sys.stdout, self.log_file)
            sys.stdout = self._tee
        self.last_find_fudai_time = 0.0
        self.last_refresh_zhibo_list_time = 0.0
        self.current_page_type = 1
        self.page_name = {1: "直播间页", 2: "关注的正在直播列表页", 3: "个人中心关注页", 4: "订单支付完成页",
                          5: "首页-个人中心", 6: "首页-内容推荐", 7: "下单页"}

    def device_label(self, device_id=None):
        """返回带昵称的设备显示名称。"""
        dev_id = self.device_id if device_id is None else device_id
        nick = self.device_nicknames.get(dev_id)
        return f"{nick}({dev_id})" if nick else str(dev_id)

    def _clamp_xy(self, x, y, width, height):
        return (
            max(0, min(int(x), max(0, width - 1))),
            max(0, min(int(y), max(0, height - 1))),
        )

    def _should_check_stop_charging(self):
        devices = self.settings.get("stop_charging_devices", [])
        if self.device_id in devices:
            return True
        brands = [str(b).strip().lower() for b in self.settings.get("stop_charging_brands", []) if b]
        if not brands or not isinstance(self.device_info, dict):
            return False
        dev_brands = [
            str(self.device_info.get("brand", "")).strip().lower(),
            str(self.device_info.get("manufacturer", "")).strip().lower(),
        ]
        return any(db and any(b in db for b in brands) for db in dev_brands)

    def _is_night_rest_hour(self, current_hour):
        if not self.settings.get("night_rest_enabled", True):
            return False
        start = int(self.settings.get("night_rest_start_hour", 1))
        end = int(self.settings.get("night_rest_end_hour", 7))
        if start <= end:
            return start <= current_hour <= end
        return current_hour >= start or current_hour <= end

    def _night_wait_hours(self, current_hour):
        wake = int(self.settings.get("night_wake_hour", 8))
        diff = (wake - current_hour) % 24
        return diff if diff > 0 else 1

    def format_summary(self, stats=None):
        """生成可读的会话统计摘要文本。"""
        s = self.last_stats if stats is None else stats
        if not s:
            return "暂无运行统计数据。"
        elapsed = max(0, int(round(self.operation.now_time() - s.get("start_time", self.operation.now_time()))))
        mins, secs = divmod(elapsed, 60)
        hours, mins = divmod(mins, 60)
        lines = [
            "========== 挂机运行统计 ==========",
            f"设备: {self.device_label()}",
            f"运行时长: {hours:02d}:{mins:02d}:{secs:02d}",
            f"主循环轮次: {s.get('iterations', 0)}",
            f"识别福袋: {s.get('fudai_found', 0)} | 参与抽奖: {s.get('participated', 0)}",
            f"中奖: {s.get('wins', 0)} | 未中奖: {s.get('no_wins', 0)} | 优惠券: {s.get('coupons', 0)}",
            f"跳过(不想要): {s.get('skipped_unwanted', 0)} | 跳过(倒计时): {s.get('skipped_countdown', 0)} | 参与失败: {s.get('failed_participations', 0)}",
            f"切换直播间: {s.get('room_switches', 0)} | 触发人机验证: {s.get('robot_verifications', 0)}",
            "==================================",
        ]
        return "\n".join(lines)

    def close(self):
        """恢复标准输出并关闭日志文件"""
        if self._tee is not None and sys.stdout is self._tee:
            sys.stdout = self._orig_stdout
        self._tee = None
        if self.log_file is not None:
            if not self.log_file.closed:
                self.log_file.close()
            self.log_file = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


    def deal_robot_pic_change_color(self):
        """处理人机验证的图片，转为黑白图"""
        self.cut_pic(143, 884, 936, 1380, 'save', 'robot_verification')
        path = os.path.join(self.pic_dir, 'save')
        pic = os.path.join(path, 'robot_verification.png')
        with Image.open(pic) as raw_img:
            img = raw_img.convert('RGB')
        width, height = img.size
        for x in range(5, width - 40):
            for y in range(20, height - 30):
                current_color = img.getpixel((x, y))
                if current_color[0] > 240 and current_color[1] > 240 and current_color[2] > 240:
                    img.putpixel((x, y), (255, 255, 255))  # 白色
                elif current_color[0] < 35 and current_color[1] < 20 and current_color[2] < 20:
                    img.putpixel((x, y), (0, 0, 0))  # 白色
                else:
                    img.putpixel((x, y), (128, 128, 128))  # 黑色
        save_pic = os.path.join(path, 'robot_verification_new.png')
        img.save(save_pic)

    def check_robot_pic_distance(self):
        """处理人机验证的图片"""
        self.cut_pic(143, 884, 936, 1380, '', 'robot_verification')
        path = self.pic_dir
        pic = os.path.join(path, 'robot_verification.png')
        with Image.open(pic) as raw_img:
            img = raw_img.convert('RGB')
        width, height = img.size
        printed_first_result = False  # 用于记录第一个结果是否已经输出过
        printed_second_result = False  # 用于记录第二个结果是否已经输出过
        for y in range(20, height - 30):
            for x in range(5, width - 40):
                current_color = img.getpixel((x, y))
                if current_color[0] > 240 and current_color[1] > 240 and current_color[2] > 240:
                    if not printed_first_result:  # 确保只输出一次第一个结果
                        print(x, y)
                        printed_first_result = True
                    break
            if printed_first_result:  # 如果已经输出过第一个结果，则退出外层循环
                break
        for x1 in range(x, width - 40):
            current_color = img.getpixel((x1, y))
            if current_color[0] < 50 and current_color[1] < 55 and current_color[2] < 85 and current_color[0] + \
                    current_color[1] + current_color[2] < 150:
                if not printed_second_result:  # 确保只输出一次第二个结果
                    print(x1, y)
                    printed_second_result = True
                print("需要滑动的距离为{}".format(x1 - x))
                return x1 - x

    def deal_robot_pic(self):
        """处理人机验证的图片"""
        self.cut_pic(143, 884, 936, 1380, 'save', 'robot_verification')
        path = os.path.join(self.pic_dir, 'save')
        pic = os.path.join(path, 'robot_verification.png')
        with Image.open(pic) as raw_img:
            img = raw_img.convert('RGB')
        width, height = img.size
        threshold = 90  # 阈值，用于判断颜色偏差是否较大
        for x in range(5, width - 40):
            for y in range(20, height - 30):
                # 获取当前像素点的颜色
                if x > 5 and y > 20 and x < width - 40 and y < height - 30:  # 跳过图片边沿的像素点
                    # 获取当前像素点的颜色
                    current_color = img.getpixel((x, y))
                    # if len(current_color) != 3:
                    #     raise ValueError(f"Invalid color format at ({x}, {y}): {current_color}")
                    #     # 获取周围像素点的颜色
                    num_deviant_neighbors = 0
                    for dx in range(-1, 2):
                        for dy in range(-1, 2):
                            if 0 <= x + dx < width and 0 <= y + dy < height:  # 确保不超出图像边界
                                neighbor_color = img.getpixel((x + dx, y + dy))
                                if isinstance(neighbor_color, tuple) and len(neighbor_color) == 3:  # 检查颜色格式
                                    neighbor_color = tuple(
                                        min(max(int(c), 0), 255) for c in neighbor_color)  # 确保颜色值在0到255之间
                                    channel_diffs = [abs(a - b) for a, b in zip(current_color, neighbor_color)]
                                    # 如果每个通道的偏差都大于30，则将邻居像素点计数为偏差点
                                    if all(diff > 70 for diff in channel_diffs):
                                        num_deviant_neighbors += 1
                                    # color_diff = sum(abs(a - b) for a, b in zip(current_color, neighbor_color))
                                    # if color_diff > threshold:
                                    #     num_deviant_neighbors += 1
                    # 如果偏差大于阈值的邻居数量大于4，则认为是偏差点
                    if num_deviant_neighbors > 3:
                        img.putpixel((x, y), (255, 255, 255))  # 白色
                    else:
                        img.putpixel((x, y), (0, 0, 0))  # 黑色
        save_pic = path + '/robot_verification_new.png'
        img.save(save_pic)

    def find_fudai_detail_top_y(self):
        """找到福袋详情顶部y轴的值"""
        y_range = (1700, 800)
        x = 30
        path = self.pic_dir
        pic_path = os.path.join(path, 'screenshot.png')
        try:
            with Image.open(pic_path) as img:
                img_rgba = img.convert('RGBA')
                pix = img_rgba.load()
                w, h = img_rgba.size
                # 参考分辨率坐标到实际像素坐标的换算
                x_pix, _ = self._clamp_xy(x * self.resolution_ratio_x // 1080, 0, w, h)
                start_y, end_y = y_range
                step = -5 if start_y > end_y else 5
                # 初始化第一个像素作为参考
                y_prev = start_y
                _, y_prev_pix = self._clamp_xy(0, y_prev * self.resolution_ratio_y // 2400, w, h)
                r_prev, g_prev, b_prev, _ = pix[x_pix, y_prev_pix]
                last_match_y = y_prev
                # 从起始y向终止y遍历（不包含终止边界超出）
                y = y_prev + step
                while (step < 0 and y >= end_y) or (step > 0 and y <= end_y):
                    _, y_pix = self._clamp_xy(0, y * self.resolution_ratio_y // 2400, w, h)
                    r, g, b, _ = pix[x_pix, y_pix]

                    if abs(r - r_prev) <= 5 and abs(g - g_prev) <= 5 and abs(b - b_prev) <= 5:
                        last_match_y = y
                        # 更新上一像素作为新的比较基准
                        r_prev, g_prev, b_prev = r, g, b
                        y_prev = y
                    else:
                        # 第一次出现不符合条件，返回最后一个符合条件的y
                        # print(f"找到福袋详情顶部纵坐标：{last_match_y}")
                        # 二次验证last_match_y是否有效
                        while last_match_y <= start_y:
                            x_verify_pix, y_verify_pix = self._clamp_xy(
                                90 * self.resolution_ratio_x // 1080,
                                last_match_y * self.resolution_ratio_y // 2400,
                                w,
                                h,
                            )
                            try:
                                # 重新获取当前last_match_y位置的像素RGB值
                                r_current, g_current, b_current, _ = pix[x_pix, y_verify_pix]
                                # 重新获取(90, last_match_y)位置的像素RGB值
                                r_verify, g_verify, b_verify, _ = pix[x_verify_pix, y_verify_pix]
                                if (abs(r_verify - r_current) <= 2 and 
                                    abs(g_verify - g_current) <= 2 and 
                                    abs(b_verify - b_current) <= 2):
                                    print(f"找到最终福袋详情顶部纵坐标：{last_match_y}")
                                    return last_match_y
                            except IndexError:
                                # 如果坐标超出图像范围，跳出循环
                                break
                            last_match_y += 5
                            # print(f"验证失败，调整last_match_y到：{last_match_y}")
                        return last_match_y
                    y += step
                print(f"扫描完成，最终福袋详情顶部纵坐标：{last_match_y}")
                return last_match_y
        except Exception as e:
            print(e)
            return None

    def find_y_offset(self):
        """查找设备对应的偏移值"""
        if self.device_id in self.device_offsets:
            print("已记录过该设备偏移值为{}".format(self.device_offsets[self.device_id]))
            return self.device_offsets[self.device_id]
        print("开始自动寻找合适的y轴偏移值...")
        test_offsets = range(0, 51, 2)  # 从0到50，步长为2
        self.operation.get_screenshot(self.device_id)
        matched_offsets = []  # 存储所有匹配的偏移值
        consecutive_failures = 0  # 连续失败次数
        found_first_match = False  # 是否找到第一个匹配值
        
        for offset in test_offsets:
            for test_offset in [offset, -offset]:  # 测试正负两个值
                self.cut_pic(70, 2166+test_offset, 240, 2208+test_offset, '', 'say_something')
                matched = False
                for loop in range(2):
                    for i in [0, 2]:
                        say_something = self.operation.analyse_pic_word('say_something', i)
                        if "说点" in say_something:  # 说点什么
                            matched = True
                            if test_offset == 0:
                                print("偏移值为0")
                                return 0
                            matched_offsets.append(test_offset)
                            consecutive_failures = 0  # 重置连续失败计数
                            if not found_first_match:
                                found_first_match = True
                            break
                    if matched:
                        break
                    self.operation.delay(0.1)
                
                if not matched:
                    if found_first_match:  # 只有在找到第一个匹配值后才开始计数连续失败
                        consecutive_failures += 1
                        if consecutive_failures >= 6:  # 如果连续6次都不匹配,正负各3个值
                            if matched_offsets:  # 如果有匹配的值
                                avg_offset = round(sum(matched_offsets) / len(matched_offsets))
                                print(f"找到多个可能的偏移值，取平均值：{avg_offset}")
                                return int(avg_offset)
                            else:
                                print("界面未在直播间或未找到合适的偏移值,请联系叼哥处理")
                                return 0
                            
        # 如果遍历完所有值
        if matched_offsets:
            avg_offset = round(sum(matched_offsets) / len(matched_offsets))
            print(f"找到多个可能的偏移值，取平均值：{avg_offset}")
            return int(avg_offset)
        else:
            print("界面未在直播间或未找到合适的偏移值,请联系叼哥处理")
            return 0

    def check_have_fudai(self):
        """判定直播页面福袋的小图标是否存在
        Returns:
            int or False: 如果找到福袋，返回x坐标；否则返回False
        """
        path = self.pic_dir
        pic_path = os.path.join(path, 'screenshot.png')
        max_loops = 5  # 最大循环次数
        check_interval = 1.5  # 检查间隔时间
        for loop in range(max_loops):
            self.operation.delay(check_interval)
            print(f"第{loop+1}次判定直播间是否存在福袋，共计会判定{max_loops}次")
            self.operation.get_screenshot(self.device_id)
            try:
                with Image.open(pic_path) as pic:
                    pic_new = pic.convert('RGBA')
                    pix = pic_new.load()
                    w, h = pic_new.size
                # 颜色范围
                color_ranges = {
                    'r': (183, 193),
                    'g': (172, 193),
                    'b': (237, 248)
                }
                # 检查每个x坐标
                for base in [0, 126, 126 * 2, 126 * 3]:
                    for x in range(33+base, 52+base):
                        if self.y_pianyi != 0:
                            # 检查三种偏移值的情况
                            for y_offset in [0, self.y_pianyi, -self.y_pianyi]:
                                x_pos, y_pos = self._clamp_xy(
                                    x * self.resolution_ratio_x // 1080,
                                    (403 + y_offset) * self.resolution_ratio_y // 2400,
                                    w,
                                    h,
                                )
                                pixel_color = pix[x_pos, y_pos]
                                # 检查颜色是否在指定范围内
                                if (color_ranges['r'][0] <= pixel_color[0] <= color_ranges['r'][1] and
                                    color_ranges['g'][0] <= pixel_color[1] <= color_ranges['g'][1] and
                                    color_ranges['b'][0] <= pixel_color[2] <= color_ranges['b'][1]):
                                    self.last_find_fudai_time = self.operation.now_time()
                                    if y_offset != 0 and y_offset != self.y_pianyi:
                                        self.y_pianyi = y_offset
                                        print(f"重新调整偏移值到{y_offset}")
                                    print(f"找到福袋X坐标：{x}")
                                    if self.device_id not in self.device_offsets:
                                        self.device_offsets[self.device_id] = y_offset
                                        self.operation.update_config_with_offsets(self.config_path, {self.device_id: y_offset})
                                    return x
                        else:
                            x_pos, y_pos = self._clamp_xy(
                                x * self.resolution_ratio_x // 1080,
                                403 * self.resolution_ratio_y // 2400,
                                w,
                                h,
                            )
                            pixel_color = pix[x_pos, y_pos]
                            # 检查颜色是否在指定范围内
                            if (color_ranges['r'][0] <= pixel_color[0] <= color_ranges['r'][1] and
                                    color_ranges['g'][0] <= pixel_color[1] <= color_ranges['g'][1] and
                                    color_ranges['b'][0] <= pixel_color[2] <= color_ranges['b'][1]):
                                self.last_find_fudai_time = self.operation.now_time()
                                print(f"找到福袋X坐标：{x}")
                                if self.device_id not in self.device_offsets:
                                    self.device_offsets[self.device_id] = 0
                                    self.operation.update_config_with_offsets(self.config_path, {self.device_id: 0})
                                return x
            except Exception as e:
                print(e)
                # 处理特殊情况
            if loop < 1 and self.check_zhibo_is_closed():
                print("第1次判定，检测到直播间已关闭")
                return False
            elif loop >= 4:
                self.deal_robot_analyse()
                return False
        print(f"本轮未判定到存在福袋")
        return False

    def browse_videos(self):
        """在视频推荐首页刷视频，随机点赞留评"""
        for i in range(10):
            if not self.check_in_homepage():
                self.operation.click_back(self.device_id)
                self.operation.delay(2)
                self.swipe(760, 1600, 760, 800, 200)
                print("上划切换视频")
                self.operation.delay(2)
                self.operation.get_screenshot(self.device_id)
                continue
            if random.random() < 1 / 2:
                self.click(990, 1180)  # 点击红心
                print("点击红心")
                self.operation.delay(1)
            if random.random() < 1 / 2:
                self.click(990, 1380)  # 点击评论
                print("点击留评")
                self.operation.delay(2)
                self.operation.get_screenshot(self.device_id)
                if self.check_have_comment():
                    self.click(320, 2180)
                    self.operation.delay(2)
                    comment = random.choice(self.video_comments)
                    print(f"输入评论内容：{comment}")
                    self.operation.input_text(self.device_id, comment)
                    self.operation.click_back(self.device_id)
                    self.operation.delay(2)
                    self.operation.get_screenshot(self.device_id)
                    if self.check_can_send_comment():
                        self.click(940, 2180)
                        print("点击发送评论")
                        self.operation.delay(2)
                        self.operation.click_back(self.device_id)
                        self.operation.delay(2)
            self.swipe(760, 1600, 760, 800, 200)
            print("上划切换视频")
            self.operation.random_delay(10, 30)

    def check_in_homepage(self):
        """判断是否在首页默认推荐页面"""
        self.cut_pic(50, 2150, 170, 2220, '', 'home_page')
        home_page = self.operation.analyse_pic_word('home_page')
        if "首页" in home_page:
            print("当前页面已在首页")
            return True
        return False

    def check_have_comment(self):
        """判断是否有留评页面"""
        self.cut_pic(66, 2150, 620, 2220, '', 'input_comment')
        input_comment = self.operation.analyse_pic_word('input_comment')
        if "恶言" in input_comment:
            print("当前可以添加评论")
            return True
        return False

    def check_can_send_comment(self):
        """判断是否有可以发送评论"""
        self.cut_pic(880, 2130, 1050, 2240, '', 'send_comment')
        send_comment = self.operation.analyse_pic_word('send_comment')
        if "发送" in send_comment:
            print("当前可以发送评论")
            return True
        return False

    def switch_to_focus_center(self):
        """初始化页面切换到直播间列表"""
        self.operation.get_screenshot(self.device_id)
        self.cut_pic(910, 2150, 1030, 2250, '', 'personal_center')
        personal_center = self.operation.analyse_pic_word('personal_center')
        if "我" in personal_center:
            self.click(970, 2200)
            print("切换页面到我的")
            self.operation.delay(2)
            self.operation.get_screenshot(self.device_id)
        self.cut_pic(380, 690, 490, 810, '', 'personal_center')
        personal_center = self.operation.analyse_pic_word('personal_center')
        if "关注" in personal_center:
            self.click(435, 750)
            print("打开关注列表")
            self.operation.delay(2)
            return True
        return False

    def deal_sign_in_gold_coins(self):
        """处理打开首页的签到领金币弹窗"""
        self.operation.get_screenshot(self.device_id)
        self.cut_pic(265, 1615, 780, 1720, '', 'sign_in')
        sign_in = self.operation.analyse_pic_word('sign_in')
        if "签到" in sign_in:
            self.click(970, 2200)
            print("点击签到领取金币")
            self.operation.delay(3)
            self.click(970, 2200)
            print("点击继续看视频")
            self.operation.delay(2)

    def cut_pic(self, x_top=1, y_top=1, x_bottom=2, y_bottom=2, target='', cut_pic_name=''):
        """裁剪图片方法"""
        self.operation.cut_pic(
            (x_top * self.resolution_ratio_x // 1080, y_top * self.resolution_ratio_y // 2400),
            (x_bottom * self.resolution_ratio_x // 1080, y_bottom * self.resolution_ratio_y // 2400),
            target,
            cut_pic_name)

    def check_have_robot_analyse(self):
        """检查是否存在人机校验"""
        self.cut_pic(130, 790, 680, 870, '', 'zhibo_yanzheng')
        result = self.operation.analyse_pic_word('zhibo_yanzheng', 1)
        if "验证" in result:
            print("存在滑动图片人机校验，需要等待完成验证.")
            return 1
        elif "形状相同" in result:
            print("存在点击图片人机校验，需要等待完成验证.")
            return 2
        self.cut_pic(340, 1415, 700, 1518, '', 'zhibo_yanzheng')
        result = self.operation.analyse_pic_word('zhibo_yanzheng')
        if "开始检测" in result:
            print("存在人脸识别人机校验，需要等待完成验证.")
            return 3
        return False

    def deal_swipe_robot_analyse(self, distance=400):
        """处理滑动图片的人机验证（修正非 1080p 分辨率下的双重缩放问题）。"""
        if distance:
            distance_ref = int(round(distance * 1080 / max(1, self.resolution_ratio_x)))
        else:
            distance_ref = 400
        targetx = 222 + distance_ref
        self.swipe(222, 1444, targetx, 1444, 300)
        print("滑轨滑动{}距离解锁人机验证".format(distance))
        self.operation.delay(1)

    def deal_robot_analyse(self):
        """处理人机校验，包含各种情况
        
        处理三种类型的人机验证：
        1. 滑动图片验证
        2. 点击图片验证
        3. 人脸识别验证
        
        Returns:
            bool: 是否成功处理了人机验证
        """
        max_swipe_times = 10
        wait_time = 1800  # 30分钟等待时间
        
        def handle_slide_verification():
            """处理滑动图片验证"""
            distance = self.check_robot_pic_distance()
            self.deal_swipe_robot_analyse(distance)
            self.operation.delay(10)
            self.operation.get_screenshot(self.device_id)
            
        def handle_click_verification():
            """处理点击图片验证"""
            print("无法处理图片验证的人机，点击关闭退出验证，等待30分钟")
            self.click(910, 800)  # 点击关闭
            self.operation.delay(wait_time)
            
        def handle_face_verification():
            """处理人脸识别验证"""
            print("无法处理人脸识别验证的人机，点击返回退出验证，等待30分钟")
            self.operation.click_back(self.device_id)
            self.operation.delay(2)
            self.operation.click_back(self.device_id)
            self.operation.delay(wait_time)
            
        # 验证处理映射
        verification_handlers = {
            1: handle_slide_verification,
            2: handle_click_verification,
            3: handle_face_verification
        }
        
        for swipe_times in range(max_swipe_times):
            robot_result = self.check_have_robot_analyse()
            
            # 如果没有验证，直接返回
            if not robot_result:
                return True
            if self.last_stats is not None:
                self.last_stats['robot_verifications'] = self.last_stats.get('robot_verifications', 0) + 1
                
            # 获取对应的处理函数并执行
            handler = verification_handlers.get(robot_result)
            if handler:
                handler()
                if robot_result in (2, 3):  # 如果是无法处理的验证类型，直接退出
                    return False
            else:
                return False
                
        # 如果超过最大尝试次数，按点击验证处理
        print("无法处理图片验证的人机，点击关闭退出验证，等待30分钟")
        self.click(910, 800)
        self.operation.delay(wait_time)
        return False

    def swipe(self, left_up_x=0, left_up_y=0, right_down_x=1080, right_down_y=1500, steps=200):
        """调整比例后划动屏幕"""
        left_up_x = left_up_x * self.resolution_ratio_x // 1080
        right_down_x = right_down_x * self.resolution_ratio_x // 1080
        left_up_y = left_up_y * self.resolution_ratio_y // 2400
        right_down_y = right_down_y * self.resolution_ratio_y // 2400
        self.operation.swipe(self.device_id, left_up_x, left_up_y, right_down_x, right_down_y, steps)

    def click(self, x=500, y=500):
        """调整比例后点击坐标位置"""
        x = x * self.resolution_ratio_x // 1080
        y = y * self.resolution_ratio_y // 2400
        self.operation.click(self.device_id, x, y)

    def reflash_zhibo(self):
        """在关注列表，下拉刷新直播间"""
        current_time = self.operation.now_time()
        wait_time = current_time - self.last_refresh_zhibo_list_time
        wait_time = round(wait_time, 1)
        if wait_time > 600:
            print("下划刷新直播间列表")
            self.swipe(760, 700, 760, 1500)
            self.last_refresh_zhibo_list_time = self.operation.now_time()
            self.operation.delay(5)
            return True
        print("10分钟内已刷新过直播间列表，不再刷新")
        return False

    def check_in_follow_list(self):
        """判断是否界面在我的关注的列表页"""
        self.cut_pic(244, 125, 875, 220, '', 'zhibo_follow_list')
        zhibo_list_title = self.operation.analyse_pic_word('zhibo_follow_list')
        if "关注" in zhibo_list_title and "粉丝" in zhibo_list_title:
            print("当前界面在用户关注列表")
            return True
        return False

    def check_in_zhibo_list(self):
        """检查是否当前在关注的直播列表"""
        self.cut_pic(400, 125, 675, 230, '', 'zhibo_list_title')
        zhibo_list_title = self.operation.analyse_pic_word('zhibo_list_title')
        if "正在直播" in zhibo_list_title:
            print("当前界面已经在关注的直播间列表")
            return True
        self.cut_pic(80, 290, 270, 380, '', 'zhibo_list_title')
        zhibo_list_title = self.operation.analyse_pic_word('zhibo_list_title')
        if "直播中" in zhibo_list_title:
            print("当前界面已经在关注的直播间列表")
            return True
        return False

    def check_zhibo_is_closed(self):
        """检查当前直播间是否关闭"""
        self.cut_pic(350, 100, 740, 300, '', 'zhibo_status')
        zhibo_list_title = self.operation.analyse_pic_word('zhibo_status')
        if "已结束" in zhibo_list_title:
            print("当前直播间已关闭")
            return True
        print("当前直播间未判定到关闭")
        return False

    def check_zhibo_is_closed_guess_whatyoulike(self):
        """检查当前直播间是否关闭-判断猜你喜欢的位置"""
        self.cut_pic(440, 1570, 640, 1640, '', 'zhibo_status')
        zhibo_list_title = self.operation.analyse_pic_word('zhibo_status', 1)
        if "猜你喜欢" in zhibo_list_title:
            print("当前直播间已关闭")
            return True
        return False

    def back_to_zhibo_list(self):
        """功能初始化，回到直播间列表"""
        click_back_times = 0
        while click_back_times < 4:
            self.operation.get_screenshot(self.device_id)
            if self.check_in_zhibo_list():
                return False
            elif self.check_in_follow_list():
                self.click(390, 590)
                print("点击打开直播间的列表")
                self.operation.delay(2)
                return False
            self.operation.click_back(self.device_id)
            self.operation.delay(2)
            click_back_times += 1

    def into_zhibo_from_list(self, max_attempts=None):
        """从直播列表进入直播间"""
        attempts = 0
        while True:
            if max_attempts is not None and attempts >= max_attempts:
                return False
            attempts += 1
            self.operation.get_screenshot(self.device_id)
            if self.check_in_zhibo_list():
                current_hour = self.operation.get_current_hour()
                if self._is_night_rest_hour(current_hour):
                    print("等待10分钟继续检查")
                    self.operation.delay(600)  # 等待10分钟继续检查
                else:
                    if self._should_check_stop_charging():
                        if self.check_stop_charging():
                            self.click(540, 2153)
                    if self.reflash_zhibo():  # 刷新直播间列表
                        if current_hour > 7:  # 如果当前时间已经早上8点多了，一定有直播间了
                            self.click(290, 490)  # 点击第一个直播间
                            print("点击打开第一个直播间")
                            return True  # 跳出循环，直播间已找到
                        elif self.check_zhibo_list_have_zhibo():  # 如果存在直播间
                            self.click(290, 490)  # 点击第一个直播间
                            print("点击打开第一个直播间")
                            return True
                        else:  # 如果直播列表是空的，则退出到关注列表
                            self.operation.click_back(self.device_id)
                            self.operation.delay(3)
                            print("点击退出到关注列表")
                    else:
                        self.click(810, 490)  # 点击第2个直播间
                        print("点击打开第2个直播间")
                        return True
            elif self.check_zhibo_have_popup():
                self.click(540, 1620)
                print("点击关闭红包弹窗")
                self.operation.click_back(self.device_id)
                self.operation.delay(3)
                print("点击退出直播间")
            elif self.check_zhibo_is_closed():
                self.operation.click_back(self.device_id)
                self.operation.delay(3)
                print("点击退出直播间")
            elif self.check_in_follow_list():
                self.click(390, 590)
                print("点击打开直播间的列表")
                self.operation.delay(2)
            else:
                if self._should_check_stop_charging():
                    if self.check_stop_charging():
                        self.click(540, 2153)
                print("当前页面不在直播间,等待10分钟后再检查")
                self.operation.delay(600)  # 等待10分钟继续检查

    def check_zhibo_list_have_zhibo(self):
        """检查直播列表是否存在直播的内容"""
        self.operation.get_screenshot(self.device_id)
        path = self.pic_dir
        pic1_path = os.path.join(path, 'screenshot.png')
        with Image.open(pic1_path) as pic:
            pic_new = pic.convert('RGBA')
            pix = pic_new.load()
            w, h = pic_new.size
            px, py = self._clamp_xy(
                290 * self.resolution_ratio_x // 1080,
                490 * self.resolution_ratio_y // 2400,
                w,
                h,
            )
            if pix[px, py][0] == 255 and pix[px, py][1] == 255 and pix[px, py][2] == 255:
                print('直播间列表为空')
                return False
            print('直播间列表存在直播的内容')
            return True

    def check_zhibo_have_popup(self):
        """判断直播间是否弹出了节假日红包弹窗"""
        self.cut_pic(425, 880, 660, 960, '', 'zhibo_hongbao')
        zhibo_list_title = self.operation.analyse_pic_word('zhibo_hongbao', 1)
        if "最高金额" in zhibo_list_title:
            print("直播间有红包弹窗")
            return True
        return False

    def check_no_fudai_time(self):
        """无福袋等待时间检查"""
        if 3 <= self.operation.get_current_hour() <= 6:  # 如果是凌晨3-6点
            self.last_find_fudai_time = 0.00
        elif self.last_find_fudai_time == 0.00 or self.last_find_fudai_time == 0:  # 如果过了不挂机时间，把当前时间赋值给上次找到福袋的时间
            self.last_find_fudai_time = self.operation.now_time()
        if self.last_find_fudai_time > 0:
            current_time = self.operation.now_time()
            wait_time = current_time - self.last_find_fudai_time
            wait_time = round(wait_time, 1)
            if wait_time > 18000:
                self.last_find_fudai_time = 0.00  # 重置找到福袋的时间
                wait_time = 0
            if wait_time > 1:
                print("距离上一次识别到福袋已经过去{}秒".format(wait_time))
            return wait_time
        return 0

    def get_fudai_contain_and_countdown(self, top_y=1000):
        """截取福袋的内容和倒计时，并识别内容"""
        if top_y is None:
            return '', ''
        self.cut_pic(390, top_y + 265,
                     1010, top_y + 475,
                     '', 'fudai_content')
        self.cut_pic(690, top_y + 0,
                     970, top_y + 240,
                     '', 'fudai_countdown')
        fudai_content_text = self.operation.analyse_pic_word('fudai_content', 1)
        time_text = self.operation.analyse_pic_word('fudai_countdown', 2)
        print(f"福袋内容：{fudai_content_text}")
        print(f"倒计时时间：{time_text}")
        return fudai_content_text, time_text

    def check_contain(self, contains='', current_hour=None):
        """检查福袋内容是否是想要，从配置文件config中读取"""
        if current_hour is None:
            current_hour = self.operation.get_current_hour()
        if 1 <= current_hour <= 7:
            print("半夜不对福袋内容做要求")
            return False
        for contain in self.contains_want:
            if contain in contains:
                print("福袋内容是想要的")
                return False
        for contain in self.contains_not_want:
            if contain in contains:
                print("福袋内容不是想要的")
                return True
        print("福袋内容未明确是否想要")
        return False

    def attend_choujiang(self):
        """点击参与抽奖
        Returns:
            bool: 是否成功参与抽奖
        """
        def close_fudai_detail():
            """关闭福袋详情"""
            self.click(500, 470)
            print("点击福袋外部，关闭福袋详情")
            self.operation.delay(1)
            
        def handle_special_buttons():
            """处理特殊按钮情况"""
            if "加入粉丝团" in attend_button_text and "钻石" in attend_button_text:
                close_fudai_detail()
                return False
            elif "活动已结束" in attend_button_text:
                close_fudai_detail()
                return False
            elif "开通店铺会员" in attend_button_text:
                self.operation.click_back(self.device_id)
                self.operation.delay(1)
                close_fudai_detail()
                return False
            elif "加入粉丝团（1钻石）" in attend_button_text:
                close_fudai_detail()
                return False
            return None
            
        def handle_participation_buttons():
            """处理参与按钮情况"""
            if "评论" in attend_button_text or "参与抽奖" in attend_button_text:
                self.click(500, 2060)
                print("点击参与抽奖")
                self.operation.delay(2)
                return True
            elif "开始观看" in attend_button_text:
                self.click(500, 2060)
                print("点击开始观看直播，参与抽奖")
                return True
            elif "粉丝团" in attend_button_text:
                self.click(500, 2060)
                print("点击加入粉丝团、点亮粉丝团")
                self.operation.delay(2)
                close_fudai_detail()
                return False
            return None
            
        def handle_status_buttons():
            """处理状态按钮情况"""
            if "参与成功" in attend_button_text:
                print("已经参与，等待开奖")
                close_fudai_detail()
                return True
            elif "还需看播" in attend_button_text:
                print("已经参与，等待看播时间凑齐开奖")
                close_fudai_detail()
                return True
            elif "无法参与" in attend_button_text:
                print("条件不满足，无法参与抽奖")
                close_fudai_detail()
                return False
            elif "时长不足" in attend_button_text:
                print("看播时长不够了，无法参与抽奖")
                close_fudai_detail()
                return False
            elif "不满足参与条件" in attend_button_text:
                print("不满足参与条件，无法参与抽奖")
                close_fudai_detail()
                return False
            return None

        click_times = 0
        while click_times < 2:
            self.cut_pic(306, 2030, 780, 2130, '', 'attend_button')
            attend_button_text = self.operation.analyse_pic_word('attend_button', 1)
            print(f"参与抽奖按钮文字内容：{attend_button_text}")
            
            # 处理特殊按钮情况
            result = handle_special_buttons()
            if result is not None:
                return result
                
            # 处理参与按钮情况
            result = handle_participation_buttons()
            if result is not None:
                # 第一次点击参与后，立即二次判定是否出现“开始观看”等需要第二次点击的状态
                self.operation.get_screenshot(self.device_id)
                self.cut_pic(306, 2030, 780, 2130, '', 'attend_button')
                attend_button_text = self.operation.analyse_pic_word('attend_button', 1)
                print(f"二次判定参与抽奖按钮文字内容：{attend_button_text}")
                result_second = handle_participation_buttons()
                if result_second is not None:
                    return result_second
                return result
                
            # 处理状态按钮情况
            result = handle_status_buttons()
            if result is not None:
                return result
                
            # 未匹配到任何情况
            print("参与抽奖按钮文字没匹配上")
            click_times += 1
            
        print("参与抽奖多次点击失败")
        return False

    def check_lucky_draw_result(self):
        """判定福袋抽奖的结果"""
        self.operation.get_screenshot(self.device_id)
        self.cut_pic(350, 655, 740, 755, '', 'lucky_draw_result')  # 没有抽中福袋位置
        lucky_draw_result = self.operation.analyse_pic_word('lucky_draw_result')
        if "没有抽中" in lucky_draw_result:
            self.cut_pic(340, 1200, 730, 1350, '', 'no_award_confirm')  # 我知道了按钮的位置
            no_award_confirm = self.operation.analyse_pic_word('no_award_confirm')
            if "我知道了" in no_award_confirm:
                return 1
            elif "领取并使用" in no_award_confirm:
                return 2
            return 3
        elif "抽中福袋" in lucky_draw_result:
            print("恭喜中奖了！")
            y_value = [1438, 1490]
            for y in y_value:
                self.cut_pic(280, y - 30, 660, y + 30, '', 'have_read_user_agreement')  # 已经阅读并同意用户协议
                have_read_user_agreement = self.operation.analyse_pic_word('have_read_user_agreement')
                if "已阅读" in have_read_user_agreement:
                    return y
        return False

    def check_have_reward_notice_confirm(self):
        """判断是否有领奖的二次确认提醒"""
        self.operation.get_screenshot(self.device_id)
        self.cut_pic(370, 1350, 680, 1440, '', 'reward_notice_confirm')  # 提醒领取奖品的弹窗
        reward_notice_confirm = self.operation.analyse_pic_word('reward_notice_confirm', 1)
        if "我知道了" in reward_notice_confirm:
            print("存在奖品领取提醒")
            return True
        return False

    def check_in_order_confirm_page(self):
        """判断是否在中奖下单后的购买成功的页面"""
        self.operation.get_screenshot(self.device_id)
        self.cut_pic(370, 120, 700, 220, '', 'order_confirm')  # 提醒领取奖品的弹窗
        order_confirm = self.operation.analyse_pic_word('order_confirm')
        if "购买成功" in order_confirm:
            print("福袋商品下单成功！")
            return True
        return False

    def get_reward(self, reward_y=0):
        """中奖后领奖然后返回"""
        self.operation.save_reward_pic(self.device_id)
        self.click(243, reward_y)  # 勾选协议
        self.operation.delay(1)
        self.click(540, reward_y - 140)  # 点击领取
        print("勾选协议，点击领取奖品")
        self.operation.delay(5)
        self.click(886, 2170)  # 点击下单
        print("点击下单")
        self.operation.delay(10)
        while self.check_in_order_confirm_page():
            # self.click(80, 180)  # 点击回退按钮
            self.operation.click_back(self.device_id)
            print("点击回退按钮")
            self.operation.delay(4)
        print("下完单返回到直播间")
        self.operation.delay(4)
        if self.check_lucky_draw_result():
            print("领奖弹窗未关闭，点击关闭弹窗")
            self.click(540, reward_y + 180)
            print("点击坐标位置:540 {}关闭领奖弹窗".format((reward_y + 180) * self.resolution_ratio_y // 2400))
            self.operation.delay(2)
        if self.check_have_reward_notice_confirm():
            print("提醒领奖弹窗未关闭，点击我知道了，关闭弹窗")
            self.click(540, 1400)  # 点击我知道了
            self.operation.delay(2)
        self.operation.delay(30)
        print("关闭中奖提醒后等待30S")

    def deal_battery_level(self, max_checks=None):
        """针对电量不足的情况做处理"""
        min_level = int(self.settings.get("min_battery_level", 30))
        wait_seconds = self.settings.get("low_battery_wait_seconds", 1800)
        checks = 0
        while True:
            try:
                level = self.operation.get_ballery_level(self.device_id)
            except (ValueError, OSError) as exc:
                print(f"读取设备电量失败，跳过本轮电量检查: {exc}")
                return True
            if level >= min_level:
                return True
            checks += 1
            print(f"设备电量较低({level}% < {min_level}%)，退出到直播列表，等待{wait_seconds}秒后继续挂机")
            self.back_to_zhibo_list()
            self.operation.delay(wait_seconds)
            if max_checks is not None and checks >= max_checks:
                return False

    def check_stop_charging(self):
        """针对vivo设备，判断长时间连接弹出停止充电的弹窗"""
        self.cut_pic(225, 1951, 865, 2051, '', 'charging_stop_notice')
        charging_stop_notice = self.operation.analyse_pic_word('charging_stop_notice')
        if "充电" in charging_stop_notice:
            print("设备弹出停止充电提醒！")
            return True
        return False

    def restart_and_reset(self, max_retries=None):
        """重启抖音并页面复位到直播间"""
        attempts = 0
        while True:
            self.operation.start_douyin_app(self.device_id)
            self.operation.delay(6)  # 开屏5秒广告
            self.deal_sign_in_gold_coins()
            self.browse_videos()
            if self.switch_to_focus_center():
                self.back_to_zhibo_list()
                self.into_zhibo_from_list()
                return True
            self.operation.stop_douyin_app(self.device_id)
            attempts += 1
            if max_retries is not None and attempts >= max_retries:
                return False

    def fudai_choujiang(self, device_id="", needswitch=False, wait_minutes=15, max_iterations=None, stop_condition=None):
        """福袋抽奖主逻辑，默认不切换直播间"""
        def initialize():
            """初始化参数"""
            self.device_id = device_id
            self.device_info = self.operation.get_device_info(self.device_id)
            self.resolution_ratio_x, self.resolution_ratio_y = self.operation.get_device_resolution(self.device_id)
            self.y_pianyi = self.find_y_offset()
            stats_dict = {
                'wait_times': 0,  # 当前直播间的等待次数
                'swipe_times': 0,  # 向上滑动的次数
                'fudai_not_open_times': 0,  # 无法打开福袋的次数
                'iterations': 0,
                'fudai_found': 0,
                'participated': 0,
                'wins': 0,
                'no_wins': 0,
                'coupons': 0,
                'skipped_unwanted': 0,
                'skipped_countdown': 0,
                'failed_participations': 0,
                'room_switches': 0,
                'robot_verifications': 0,
                'start_time': self.operation.now_time(),
            }
            self.last_stats = stats_dict
            return stats_dict

        def handle_night_time(current_hour):
            """处理凌晨时间段"""
            if self._is_night_rest_hour(current_hour):
                self.operation.stop_douyin_app(self.device_id)
                wait_hours = self._night_wait_hours(current_hour)
                print(f"已经凌晨{current_hour}点了，关闭抖音，等待{wait_hours}个小时")
                self.operation.delay(3600 * wait_hours)
                self.restart_and_reset()
                return True
            return False

        def handle_no_fudai_time():
            """处理长时间无福袋的情况"""
            reset_seconds = self.settings.get("no_fudai_reset_seconds", 1800)
            if self.check_no_fudai_time() > reset_seconds:
                self.operation.save_debug_pic(self.device_id, tag="no_fudai")
                self.back_to_zhibo_list()
                self.into_zhibo_from_list()
                return True
            return False

        def handle_fudai_click(x, stats):
            """处理福袋点击"""
            if x:
                stats['wait_times'] = 0
                stats['fudai_found'] += 1
                self.click(x + 25, 430 + self.y_pianyi)
                print("点击打开福袋详情")
                self.operation.delay(3)
                return True
            return False

        def handle_switch_live_room(stats):
            """处理切换直播间的情况"""
            if stats['swipe_times'] < 10 and self.operation.get_current_hour() > 6:
                self.swipe(760, 1600, 760, 800, 200)
                print("上划切换直播间")
                stats['swipe_times'] += 1
                stats['room_switches'] += 1
            else:
                print("已切换10个直播间，退出返回直播列表")
                self.operation.click_back(self.device_id)
                self.operation.delay(3)
                if self.check_in_follow_list():
                    self.click(390, 560)
                    print("点击打开直播间列表")
                self.into_zhibo_from_list()
                stats['swipe_times'] = 0
                stats['room_switches'] += 1
            self.operation.delay(5)
            return True

        def handle_closed_live_room(stats):
            """处理直播间关闭的情况"""
            if self.check_zhibo_is_closed():
                self.back_to_zhibo_list()
                self.into_zhibo_from_list()
                stats['swipe_times'] = 0
                stats['room_switches'] += 1
                self.operation.delay(5)
                return True
            return False

        def handle_live_room_list(stats):
            """处理直播间列表的情况"""
            if self.check_in_zhibo_list():
                self.into_zhibo_from_list()
                stats['swipe_times'] = 0
                return True
            return False

        def handle_wait_time(stats):
            """处理等待时间的情况"""
            max_rounds = int(self.settings.get("no_fudai_wait_rounds_before_switch", 4))
            if stats['wait_times'] >= max_rounds:
                if stats['swipe_times'] < 10:
                    self.swipe(760, 1600, 760, 800, 200)
                    print("直播间长时间无福袋，上划切换直播间")
                    stats['swipe_times'] += 1
                else:
                    print("直播间长时间无福袋，退出返回直播列表")
                    self.back_to_zhibo_list()
                    self.into_zhibo_from_list()
                    stats['swipe_times'] = 0
                stats['wait_times'] = 0
                stats['room_switches'] += 1
                self.operation.delay(5)
                return True
            return False

        def get_fudai_info():
            """获取福袋信息"""
            self.operation.get_screenshot(self.device_id)
            y_top = self.find_fudai_detail_top_y()
            return self.get_fudai_contain_and_countdown(y_top)

        def handle_fudai_content(x, stats, fudai_content_text, current_hour):
            """处理福袋内容"""
            if self.check_contain(fudai_content_text, current_hour):
                stats['skipped_unwanted'] += 1
                self.click(x + 45, 430)
                print("点击小福袋位置，关闭福袋详情")
                self.operation.delay(1)
                print("直播间福袋内容不理想")
                handle_switch_live_room(stats)
                return True
            return False

        def handle_countdown(x, stats, time_text):
            """处理倒计时"""
            result = self.operation.check_countdown(time_text)
            if result:
                stats['fudai_not_open_times'] = 0
                lastsecond, future_timestamp = result
                return lastsecond, future_timestamp
            # 如果第一次失败，重新获取信息再试一次
            self.operation.delay(2)
            self.operation.get_screenshot(self.device_id)
            _, time_text = get_fudai_info()
            result = self.operation.check_countdown(time_text)
            if result:
                stats['fudai_not_open_times'] = 0
                lastsecond, future_timestamp = result
                return lastsecond, future_timestamp
            # 如果两次尝试都失败
            stats['fudai_not_open_times'] += 1
            self.click(x + 45, 470)
            print(f"第{stats['fudai_not_open_times']}次打开福袋异常，点击小福袋下方位置，关闭福袋详情")
            if stats['fudai_not_open_times'] > 10:
                print("超过10次点击福袋无法打开详情，等待30分钟")
                self.operation.delay(1800)
            self.operation.delay(2)
            return None

        def handle_lucky_draw(x, stats):
            """处理抽奖结果"""
            result = self.check_lucky_draw_result()
            if result:
                if result == 1:
                    stats['no_wins'] += 1
                    self.click(540, 1270)
                    print("没有抽中，点击：我知道了，关闭弹窗")
                    self.operation.delay(5)
                    # 二次检验：5秒后再次判断弹窗是否仍存在，若存在则再次点击关闭
                    second_check = self.check_lucky_draw_result()
                    if second_check:
                        self.click(540, 1270)
                        print("二次点击：我知道了，关闭弹窗")
                        self.operation.delay(2)
                    return True
                elif result == 2:
                    stats['coupons'] += 1
                    self.click(540, 1270)
                    print("没有抽中但获得优惠券，点击：领取并使用，关闭弹窗")
                    self.operation.delay(2)
                    self.click(x, 400)
                    print("点击小福袋偏上的位置，关闭店铺商品列表")
                    self.operation.delay(1)
                    return True
                elif result == 3:  # 其他情况
                    stats['no_wins'] += 1
                    print("没有抽中但交互按钮未知，等待5秒后继续")
                    self.operation.delay(5)
                    return False
                else:  # 中奖了
                    stats['wins'] += 1
                    print(f"抽中奖品，开始领取，奖品确认按钮y坐标为：{result}")
                    self.get_reward(result)
                    return True
            return False

        def handle_countdown_check(x, stats, lastsecond, needswitch, wait_minutes):
            """处理倒计时检查"""
            if lastsecond < 15 and needswitch:
                stats['skipped_countdown'] += 1
                self.click(x + 45, 430)
                print("点击小福袋位置，关闭福袋详情")
                self.operation.delay(1)
                self.swipe(760, 1600, 760, 800, 200)
                print("抽奖倒计时时间小于15秒，不参与，上划切换直播间")
                stats['swipe_times'] += 1
                stats['room_switches'] += 1
                self.operation.delay(5)
                return True

            if needswitch and lastsecond >= 60 * wait_minutes:
                stats['skipped_countdown'] += 1
                self.click(x + 45, 430)
                print(f"点击小福袋位置，关闭福袋详情")
                self.operation.delay(1)
                self.swipe(760, 1600, 760, 800, 200)
                print(f"抽奖倒计时时间大于{wait_minutes}分钟，暂不参与，上划切换直播间")
                stats['swipe_times'] += 1
                stats['room_switches'] += 1
                self.operation.delay(5)
                return True
            return False

        def handle_failed_participation(stats):
            """处理参与失败的情况"""
            stats['failed_participations'] += 1
            self.swipe(760, 1600, 760, 800, 200)
            print("参与抽奖失败，上划切换直播间")
            stats['swipe_times'] += 1
            stats['room_switches'] += 1
            self.operation.delay(5)

        def handle_after_draw(x, stats, needswitch):
            """处理抽奖后的情况"""
            have_clicked_no_award = handle_lucky_draw(x, stats)
            if have_clicked_no_award:
                if not needswitch:
                    self.operation.random_delay(180, 420)
                    return False
                else:
                    self.swipe(760, 1600, 760, 800, 200)
                    print("完成本次抽奖，上划切换直播间")
                    stats['swipe_times'] += 1
                    stats['room_switches'] += 1
                    self.operation.delay(5)
                    return True
            return False

        # 主循环
        stats = initialize()
        iterations = 0
        while True:
            if (max_iterations is not None and iterations >= max_iterations) or (
                stop_condition is not None and stop_condition(stats, iterations)
            ):
                return stats
            iterations += 1
            stats['iterations'] = iterations
            self.deal_battery_level()
            current_hour = self.operation.get_current_hour()
            # 检查各种情况
            if handle_night_time(current_hour):
                continue
            x = self.check_have_fudai()
            if handle_no_fudai_time():
                continue
            # 处理福袋点击
            if handle_fudai_click(x, stats):
                # 获取福袋信息
                fudai_content_text, time_text = get_fudai_info()
            elif needswitch:
                handle_switch_live_room(stats)
                continue
            elif handle_closed_live_room(stats):
                continue
            elif handle_live_room_list(stats):
                continue
            else:
                stats['wait_times'] += 1
                if handle_wait_time(stats):
                    continue
                print("直播间暂无福袋，等待60S")
                self.operation.delay(60)
                continue
            # 处理福袋内容
            if handle_fudai_content(x, stats, fudai_content_text, current_hour):
                continue
            # 处理倒计时
            countdown_result = handle_countdown(x, stats, time_text)
            if countdown_result is None:
                continue

            lastsecond, future_timestamp = countdown_result

            # 检查倒计时时间
            if handle_countdown_check(x, stats, lastsecond, needswitch, wait_minutes):
                continue

            # 参与抽奖
            if not self.attend_choujiang():
                handle_failed_participation(stats)
                continue
            stats['participated'] += 1

            # 等待开奖
            print(f"等待{lastsecond+5}秒后开奖")
            self.operation.delay(lastsecond + 5)

            # 处理开奖结果和后续操作
            if handle_after_draw(x, stats, needswitch):
                continue
            elif handle_closed_live_room(stats):
                continue
            elif handle_live_room_list(stats):
                continue


if __name__ == '__main__':
    douyin = fudai_analyse()






