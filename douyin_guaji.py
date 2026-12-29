import argparse
import os
import sys

from Underlying_Operations import underlying_operations
from config_manager import ConfigError, init_or_upgrade_config, load_full_config
from douyin_fudai import fudai_analyse

__version__ = "V4.4+"


def _reconfigure_stdout_utf8():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _format_quiet_hours(settings):
    if not settings.get("night_rest_enabled", True):
        return "已关闭"
    start = settings.get("night_rest_start_hour", 1)
    end = settings.get("night_rest_end_hour", 7)
    wake = settings.get("night_wake_hour", 8)
    return f"{start:02d}:00-{end:02d}:59（{wake:02d}:00 恢复）"


def _print_banner(analyser, device_id, needswitch, wait_minutes):
    s = analyser.settings
    mode_label = "自动切换直播间" if needswitch else "守房挂机（不主动切换）"
    log_label = analyser.log_path if analyser.log_path else "未开启"
    lines = [
        f"========== douyin_guaji {__version__} ==========",
        f"目标设备: {analyser.device_label(device_id)}",
        f"运行模式: {mode_label}",
        f"最大等待: {wait_minutes} 分钟 | 低电量阈值: {s.get('min_battery_level', 30)}%",
        f"夜间休息: {_format_quiet_hours(s)}",
        f"日志文件: {log_label}",
        "按 Ctrl+C 可随时安全停止并输出统计摘要",
        "==========================================",
    ]
    print("\n".join(lines))


class fudai_guaji:
    def __init__(self, analyser=None):
        self.analyser = analyser if analyser is not None else fudai_analyse()

    def guaji(self, max_retries=None, max_iterations=None, device_id=None, needswitch=None, wait_minutes=None):
        """挂机函数"""
        if needswitch is None:
            needswitch = bool(self.analyser.settings.get("need_switch", False))
        if wait_minutes is None:
            wait_minutes = self.analyser.settings.get("wait_minutes", 15)

        attempts = 0
        while True:
            selected_id = self.analyser.operation.select_device(
                preferred_device=device_id,
                device_nicknames=self.analyser.device_nicknames,
            )
            if selected_id:
                _print_banner(self.analyser, selected_id, needswitch, wait_minutes)
                self.analyser.fudai_choujiang(
                    selected_id,
                    needswitch,
                    wait_minutes,
                    max_iterations=max_iterations,
                )
                return True
            if device_id is not None and max_retries is None:
                return False
            attempts += 1
            if max_retries is not None and attempts >= max_retries:
                return False
            self.analyser.operation.delay(10)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="douyin_guaji",
        description="抖音直播间福袋自动挂机工具（支持命令行参数、交互向导与环境自检）",
    )
    parser.add_argument("-d", "--device", help="指定设备序列号（USB、WiFi IP:port 或无线调试 mDNS 名称）")
    switch_group = parser.add_mutually_exclusive_group()
    switch_group.add_argument("--switch", dest="need_switch", action="store_true", default=None, help="开启自动切换直播间")
    switch_group.add_argument("--no-switch", dest="need_switch", action="store_false", default=None, help="关闭自动切换（守房模式）")
    parser.add_argument("-w", "--wait-minutes", type=int, help="切换模式下允许等待的最大倒计时分钟数")
    parser.add_argument("-c", "--config", help="自定义 config.json 路径")
    parser.add_argument("--log-dir", help="日志文件保存目录（默认读取 settings.log_dir，缺省 logs）")
    parser.add_argument("--no-log", action="store_true", help="本次运行不写入日志文件")
    parser.add_argument("--adb-bin", help="指定 adb 可执行文件路径")
    parser.add_argument("--list-devices", action="store_true", help="列出所有 ADB 设备及状态后退出")
    parser.add_argument("--doctor", action="store_true", help="执行环境、配置、ADB 与设备自检后退出")
    parser.add_argument("--init-config", action="store_true", help="创建或无损升级 config.json 后退出")
    parser.add_argument("-i", "--interactive", action="store_true", help="启动交互式配置向导")
    parser.add_argument("--max-iterations", type=int, help="最多执行 N 轮主循环后自动退出")
    parser.add_argument("-V", "--version", action="version", version=f"douyin_guaji {__version__}")
    return parser


def _print_device_list(op, nicknames):
    devices = op.list_devices()
    if not devices:
        print("未检测到任何 ADB 设备。请确认已打开 USB 调试或无线调试。")
        return
    print(f"检测到 {len(devices)} 台 ADB 设备：")
    for idx, dev in enumerate(devices, 1):
        serial = dev["serial"]
        state = dev["state"]
        nick = nicknames.get(serial, "")
        nick_str = f" | 昵称: {nick}" if nick else ""
        if state == "device":
            info = op.get_device_info(serial)
            brand = info.get("brand") or info.get("manufacturer") or "未知品牌"
            model = info.get("model") or info.get("device") or "未知型号"
            try:
                w, h = op.get_device_resolution(serial)
                res_str = f"{w}x{h}"
            except Exception:
                res_str = "未知"
            try:
                bat = f"{op.get_ballery_level(serial)}%"
            except Exception:
                bat = "未知"
            print(f"  {idx}. {serial} [就绪]{nick_str} | {brand} {model} | 分辨率: {res_str} | 电量: {bat}")
        elif state == "unauthorized":
            print(f"  {idx}. {serial} [未授权]{nick_str} — 请在手机弹窗点击“允许 USB 调试”")
        elif state == "offline":
            print(f"  {idx}. {serial} [离线]{nick_str} — 请重新连接或执行 `adb reconnect`")
        else:
            print(f"  {idx}. {serial} [{state}]{nick_str}")


def _run_interactive_wizard(op, cfg, input_fn):
    nicknames = cfg.get("device_nicknames", {})
    settings = cfg.get("settings", {})
    print("========== 交互式启动向导 ==========")
    device_id = op.select_device(device_nicknames=nicknames)
    if not device_id:
        return None

    default_switch = bool(settings.get("need_switch", False))
    prompt_switch = f"是否启用自动切换直播间？[y/N] (默认 {'y' if default_switch else 'n'}): "
    print(prompt_switch, end="")
    raw_switch = (input_fn() or "").strip().lower()
    if raw_switch in ("y", "yes", "1", "true"):
        needswitch = True
    elif raw_switch in ("n", "no", "0", "false"):
        needswitch = False
    else:
        needswitch = default_switch

    default_wait = int(settings.get("wait_minutes", 15))
    while True:
        print(f"切换模式下最大等待倒计时分钟数 (默认 {default_wait}): ", end="")
        raw_wait = (input_fn() or "").strip()
        if not raw_wait:
            wait_minutes = default_wait
            break
        try:
            wait_minutes = int(raw_wait)
            if wait_minutes > 0:
                break
        except ValueError:
            pass
        print("请输入大于 0 的整数分钟数。")

    print(f"即将启动 -> 设备: {device_id} | 切换直播间: {'是' if needswitch else '否'} | 最大等待: {wait_minutes} 分钟")
    print("确认启动？[Y/n]: ", end="")
    confirm = (input_fn() or "").strip().lower()
    if confirm in ("n", "no", "q", "quit"):
        print("已取消启动。")
        return None
    return device_id, needswitch, wait_minutes


def main(argv=None, operation_factory=None, analyser_factory=None, input_fn=None):
    _reconfigure_stdout_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.abspath(args.config) if args.config else os.path.join(base_dir, "config.json")
    io_input = input_fn or input

    if args.init_config:
        try:
            res = init_or_upgrade_config(config_path)
        except ConfigError as exc:
            print(f"配置错误: {exc}", file=sys.stderr)
            return 1
        added = ", ".join(res["added_keys"]) if res["added_keys"] else "无"
        action_map = {"created": "已创建", "upgraded": "已无损升级", "unchanged": "已是最新"}
        print(f"{action_map.get(res['action'], res['action'])}配置文件: {res['path']}（新增字段: {added}）")
        return 0

    def _default_op():
        return underlying_operations(adb_bin=args.adb_bin, input_fn=io_input)

    op = operation_factory(args) if operation_factory is not None else _default_op()

    if args.doctor:
        report = op.diagnose_environment(config_path=config_path)
        print(f"环境自检结果: {'PASS' if report['ok'] else 'FAIL'}")
        for c in report["checks"]:
            print(f"  [{c['status']}] {c['name']}: {c['detail']}")
        return 0 if report["ok"] else 1

    try:
        cfg = load_full_config(config_path)
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 1

    if args.list_devices:
        _print_device_list(op, cfg.get("device_nicknames", {}))
        return 0

    device_id = args.device
    needswitch = args.need_switch
    wait_minutes = args.wait_minutes

    if args.interactive:
        try:
            choice = _run_interactive_wizard(op, cfg, io_input)
        except (EOFError, KeyboardInterrupt):
            print("\n已取消启动。")
            return 0
        if choice is None:
            return 0
        device_id, needswitch, wait_minutes = choice

    if wait_minutes is not None and wait_minutes <= 0:
        print("参数错误: --wait-minutes 必须是大于 0 的整数。", file=sys.stderr)
        return 1

    enable_tee = not args.no_log
    if analyser_factory is not None:
        analyser = analyser_factory(op, config_path, args)
    else:
        analyser = fudai_analyse(
            operation=op,
            config_path=config_path,
            enable_tee=enable_tee,
            log_dir=args.log_dir,
        )

    app = fudai_guaji(analyser=analyser)
    try:
        ok = app.guaji(
            max_iterations=args.max_iterations,
            device_id=device_id,
            needswitch=needswitch,
            wait_minutes=wait_minutes,
        )
        if analyser.last_stats is not None:
            print("\n" + analyser.format_summary())
        return 0 if ok else 1
    except KeyboardInterrupt:
        print("\n收到中断信号，正在安全退出...")
        print(analyser.format_summary())
        return 0
    finally:
        analyser.close()


if __name__ == '__main__':
    raise SystemExit(main())
