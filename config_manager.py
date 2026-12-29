import copy
import json
import os


class ConfigError(ValueError):
    """配置文件解析错误，附带文件路径、行号与列号。"""

    def __init__(self, message, path=None, line=None, col=None):
        self.path = path
        self.line = line
        self.col = col
        super().__init__(message)


DEFAULT_SETTINGS = {
    "need_switch": False,
    "wait_minutes": 15,
    "min_battery_level": 30,
    "low_battery_wait_seconds": 1800,
    "night_rest_enabled": True,
    "night_rest_start_hour": 1,
    "night_rest_end_hour": 7,
    "night_wake_hour": 8,
    "no_fudai_reset_seconds": 1800,
    "no_fudai_wait_rounds_before_switch": 4,
    "log_dir": "logs",
    "save_logs": True,
    "stop_charging_brands": ["vivo", "iqoo"],
    "stop_charging_devices": ["000002f4ad09ad6e"],
}

DEFAULT_CONFIG = {
    "contains_want": [
        "鱼竿",
        "钓箱",
        "钓杆",
        "鱼漂盒",
        "钓竿",
    ],
    "contains_not_want": [
        "店铺红包",
        "窝米",
        "钓箱趣味贴纸",
        "鱼线",
        "钓鱼毛巾",
        "钻石",
        "巨物钓线",
    ],
    "video_comment": [
        "The video is amazing, liked and recommended!",
        "Full of creativity, well-produced!",
        "Deep and meaningful content, so talented!",
        "Full of positive vibes, feeling great!",
        "Smooth editing, so satisfying to watch!",
    ],
    "device_offsets": {},
    "device_nicknames": {},
    "settings": copy.deepcopy(DEFAULT_SETTINGS),
}

_PLACEHOLDER_MARKERS = ("想要的写这里", "不想要的写这里")


def _read_json_raw(config_path):
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"配置文件 JSON 格式错误: {config_path} (第 {exc.lineno} 行, 第 {exc.colno} 列): {exc.msg}",
            path=config_path,
            line=exc.lineno,
            col=exc.colno,
        ) from exc


def merge_with_defaults(raw_config):
    """将已有配置与默认配置非破坏性合并，兼容旧版 4 字段 config.json。"""
    merged = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw_config, dict):
        return merged

    for list_key in ("contains_want", "contains_not_want", "video_comment"):
        if list_key in raw_config and isinstance(raw_config[list_key], list):
            merged[list_key] = list(raw_config[list_key])

    for dict_key in ("device_offsets", "device_nicknames"):
        if dict_key in raw_config and isinstance(raw_config[dict_key], dict):
            merged[dict_key] = dict(raw_config[dict_key])

    raw_settings = raw_config.get("settings")
    if isinstance(raw_settings, dict):
        for k, v in raw_settings.items():
            if k in merged["settings"]:
                if isinstance(DEFAULT_SETTINGS[k], list) and isinstance(v, list):
                    merged["settings"][k] = list(v)
                else:
                    merged["settings"][k] = v
            else:
                merged["settings"][k] = v
    return merged


def load_full_config(config_path="config.json"):
    """读取并合并完整配置；文件不存在时返回默认配置副本，JSON 语法错误时抛出 ConfigError。"""
    if not config_path or not os.path.exists(config_path):
        return copy.deepcopy(DEFAULT_CONFIG)
    raw = _read_json_raw(config_path)
    return merge_with_defaults(raw)


def validate_config(config_path="config.json"):
    """校验 config.json 语法、类型、数值范围与占位提示项。"""
    errors = []
    warnings = []

    if not config_path or not os.path.exists(config_path):
        return {
            "ok": False,
            "errors": [f"未找到配置文件: {config_path}（可运行 --init-config 生成）"],
            "warnings": warnings,
            "config": None,
        }

    try:
        raw = _read_json_raw(config_path)
    except ConfigError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": warnings, "config": None}

    if not isinstance(raw, dict):
        return {
            "ok": False,
            "errors": ["配置文件根节点必须是 JSON 对象 ({})"],
            "warnings": warnings,
            "config": None,
        }

    for key in ("contains_want", "contains_not_want", "video_comment"):
        if key not in raw:
            warnings.append(f"缺少字段 '{key}'，将使用默认值")
        elif not isinstance(raw[key], list) or not all(isinstance(x, str) for x in raw[key]):
            errors.append(f"字段 '{key}' 必须是字符串数组")
        else:
            found_placeholders = [m for m in _PLACEHOLDER_MARKERS if m in raw[key]]
            if found_placeholders:
                warnings.append(f"字段 '{key}' 仍包含占位文本: {', '.join(found_placeholders)}")

    for key in ("device_offsets", "device_nicknames"):
        if key in raw and not isinstance(raw[key], dict):
            errors.append(f"字段 '{key}' 必须是对象 ({{}})")

    if "device_nicknames" not in raw:
        warnings.append("未配置 'device_nicknames'（可运行 --init-config 无损补齐）")

    raw_settings = raw.get("settings")
    if raw_settings is None:
        warnings.append("未配置 'settings'，将使用默认运行参数（可运行 --init-config 无损补齐）")
    elif not isinstance(raw_settings, dict):
        errors.append("字段 'settings' 必须是对象 ({})")

    merged = merge_with_defaults(raw)
    s = merged["settings"]

    if not isinstance(s["need_switch"], bool):
        errors.append("settings.need_switch 必须是布尔值 (true/false)")
    if not isinstance(s["save_logs"], bool):
        errors.append("settings.save_logs 必须是布尔值 (true/false)")
    if not isinstance(s["night_rest_enabled"], bool):
        errors.append("settings.night_rest_enabled 必须是布尔值 (true/false)")

    if isinstance(s["wait_minutes"], bool) or not isinstance(s["wait_minutes"], (int, float)) or s["wait_minutes"] <= 0:
        errors.append("settings.wait_minutes 必须是大于 0 的数字")

    if (
        isinstance(s["min_battery_level"], bool)
        or not isinstance(s["min_battery_level"], int)
        or not (0 <= s["min_battery_level"] <= 95)
    ):
        errors.append("settings.min_battery_level 必须是 0 到 95 之间的整数")

    for sec_key in ("low_battery_wait_seconds", "no_fudai_reset_seconds"):
        val = s[sec_key]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val < 0:
            errors.append(f"settings.{sec_key} 必须是非负数字")

    rounds = s["no_fudai_wait_rounds_before_switch"]
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
        errors.append("settings.no_fudai_wait_rounds_before_switch 必须是大于等于 1 的整数")

    for h_key in ("night_rest_start_hour", "night_rest_end_hour", "night_wake_hour"):
        hv = s[h_key]
        if isinstance(hv, bool) or not isinstance(hv, int) or not (0 <= hv <= 23):
            errors.append(f"settings.{h_key} 必须是 0 到 23 之间的整数")

    for list_key in ("stop_charging_brands", "stop_charging_devices"):
        if not isinstance(s[list_key], list) or not all(isinstance(x, str) for x in s[list_key]):
            errors.append(f"settings.{list_key} 必须是字符串数组")

    if not isinstance(s["log_dir"], str) or not s["log_dir"].strip():
        errors.append("settings.log_dir 必须是非空字符串")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "config": merged,
    }


def init_or_upgrade_config(config_path="config.json"):
    """创建默认配置文件，或向已有 config.json 无损补齐缺失字段。"""
    parent = os.path.dirname(os.path.abspath(config_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    if not os.path.exists(config_path):
        data = copy.deepcopy(DEFAULT_CONFIG)
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            f.write("\n")
        return {"action": "created", "added_keys": sorted(data.keys()), "path": config_path}

    raw = _read_json_raw(config_path)
    if not isinstance(raw, dict):
        raise ConfigError(f"配置文件根节点必须是 JSON 对象: {config_path}", path=config_path)

    added_keys = []
    for key in ("contains_want", "contains_not_want", "video_comment", "device_offsets", "device_nicknames"):
        if key not in raw:
            raw[key] = copy.deepcopy(DEFAULT_CONFIG[key])
            added_keys.append(key)

    if "settings" not in raw or not isinstance(raw.get("settings"), dict):
        raw["settings"] = copy.deepcopy(DEFAULT_SETTINGS)
        added_keys.append("settings")
    else:
        for sk, sv in DEFAULT_SETTINGS.items():
            if sk not in raw["settings"]:
                raw["settings"][sk] = copy.deepcopy(sv)
                added_keys.append(f"settings.{sk}")

    if not added_keys:
        return {"action": "unchanged", "added_keys": [], "path": config_path}

    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=4, ensure_ascii=False)
        f.write("\n")
    return {"action": "upgraded", "added_keys": added_keys, "path": config_path}
