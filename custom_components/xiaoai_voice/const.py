"""小爱语音桥 —— 常量。"""

DOMAIN = "xiaoai_voice"
NAME = "小爱语音桥"

# ---- 配置项 ----
CONF_USER_ID = "user_id"
CONF_PASS_TOKEN = "pass_token"
CONF_DEVICE_ID = "device_id"
CONF_SSECURITY = "ssecurity"
CONF_MINA_TOKEN = "mina_token"
CONF_MINA_SAVED = "mina_saved_at"
CONF_MIOT_TOKEN = "miot_token"
CONF_MIOT_SAVED = "miot_saved_at"
CONF_SPEAKERS = "speakers"
CONF_REPLY_DID = "reply_did"
CONF_RECEIVE_UUIDS = "receive_uuids"
CONF_INTERVAL = "interval"
CONF_MODE = "mode"
# 内部迁移标记：旧版默认开启的两条诊断传感器已按 0.9.0 的默认值停用一次。
CONF_DIAGNOSTIC_SENSORS_PRUNED = "diagnostic_sensors_pruned_v1"
# 内部迁移标记：两个手动调试按钮已按 0.9.1 的默认值停用一次。
CONF_DEBUG_BUTTONS_PRUNED = "debug_buttons_pruned_v1"

# ---- 模式 ----
MODE_SELECT = "select"
MODE_ALL = "all"
MODE_SILENT = "silent"
# 旧版把静默模式存成 observe；读取时一律归一到 silent。
MODE_OBSERVE = "observe"
MODES = (MODE_SELECT, MODE_ALL, MODE_SILENT)
MODE_LABELS = {
    MODE_SELECT: "选择性接管",
    MODE_ALL: "全部接管",
    MODE_SILENT: "静默接管",
}
MODE_DESCRIPTIONS = {
    MODE_SELECT: "只接管能对应到家里的灯、开关、窗帘、风扇、空调等实体的指令，其余交给小爱。",
    MODE_ALL: "所有指令都由 Home Assistant 接管并回话，包括交给 HA 助手的问题。",
    MODE_SILENT: "识别到的指令照常执行，但不发声、不回话。",
}
# 设备页下拉框和配置页使用同一套中文名称。
MODE_UI_LABELS = dict(MODE_LABELS)


def normalize_mode(value: object) -> str:
    """把旧配置里的 observe 当作 silent，未知值回落到默认的选择性接管。"""
    mode = _text(value)
    if mode == MODE_OBSERVE:
        return MODE_SILENT
    return mode if mode in MODES else MODE_SELECT


def speaker_labels(speakers: list[dict]) -> list[str]:
    """给界面用的音箱名；同名设备加序号，避免两台 Sound Pro 看起来一样。"""
    totals: dict[str, int] = {}
    for speaker in speakers:
        name = str(speaker.get("name") or speaker.get("uuid") or "未命名音箱")
        totals[name] = totals.get(name, 0) + 1
    seen: dict[str, int] = {}
    labels = []
    for speaker in speakers:
        name = str(speaker.get("name") or speaker.get("uuid") or "未命名音箱")
        if totals.get(name, 1) > 1:
            seen[name] = seen.get(name, 0) + 1
            labels.append(f"{name}（第{seen[name]}台）")
        else:
            labels.append(name)
    return labels


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def speaker_uuid_for_id(speakers: list[dict], value: object) -> str:
    """把旧条目里的数字 miot did 或 uuid 统一解析成 MiNA uuid。"""
    wanted = _text(value)
    if not wanted:
        return ""
    for speaker in speakers:
        ids = {
            _text(speaker.get("uuid")),
            _text(speaker.get("miot")),
            _text(speaker.get("did")),
        }
        if wanted in ids:
            return _text(speaker.get("uuid"))
    return ""


def resolve_receive_uuids(speakers: list[dict], raw: object) -> list[str]:
    """把监听范围归一为在线音箱的 uuid 列表。

    未配置时默认监听全部；至少保留一台（配置值全部失效时也回落到全部），
    顺序始终跟随设备列表，界面不会因为集合顺序而跳动。
    """
    valid = [_text(speaker.get("uuid")) for speaker in speakers if _text(speaker.get("uuid"))]
    if not valid or raw is None:
        return valid
    values = raw if isinstance(raw, (list, tuple, set)) else [raw]
    wanted = {
        resolved
        for value in values
        if (resolved := speaker_uuid_for_id(speakers, value))
    }
    selected = [uuid for uuid in valid if uuid in wanted]
    return selected or valid


def find_speaker_by_id(speakers: list[dict], value: object) -> dict | None:
    """按 MiNA uuid 或 MIoT did 找目标音箱；空值不匹配任何音箱。"""
    wanted = _text(value)
    if not wanted:
        return None
    for speaker in speakers:
        ids = {
            _text(speaker.get("uuid")),
            _text(speaker.get("miot")),
            _text(speaker.get("did")),
        }
        if wanted in ids:
            return speaker
    return None


def sync_speakers_from_devices(speakers: list[dict], devices: list[dict]) -> tuple[list[dict], bool]:
    """用 MiNA device_list 自带的 miotDID 修正配置条目的音箱映射。

    MiNA 的设备号是 uuid，MIoT PlayText 用的是另一个数字 did。旧版按型号和
    名称去 MIoT 列表里猜，同名同型号的两台音箱会全被配到同一台。这里直接读
    MiNA 返回的权威字段 miotDID，已有条目在 HA 启动时也会自动修正。
    """
    authoritative: dict[str, str] = {}
    for device in devices:
        uuid = _text(device.get("deviceID"))
        did = _text(device.get("miotDID"))
        if uuid and did and did != "0":
            authoritative[uuid] = did
    synced: list[dict] = []
    changed = False
    for speaker in speakers:
        item = dict(speaker)
        did = authoritative.get(_text(item.get("uuid")))
        if did and _text(item.get("miot")) != did:
            item["miot"] = did
            changed = True
        synced.append(item)
    return synced, changed


def map_miot_devices(devices: list[dict], raw_devices: list[dict]) -> dict[str, str]:
    """MiNA uuid → MIoT did；优先 miotDID，缺失时只接受唯一匹配的兜底。"""
    mapping: dict[str, str] = {}
    for device in devices:
        uuid = _text(device.get("deviceID"))
        did = _text(device.get("miotDID"))
        if uuid and did and did != "0":
            mapping[uuid] = did

    missing = [
        d for d in devices
        if _text(d.get("deviceID")) and _text(d.get("deviceID")) not in mapping
    ]
    if not missing or not raw_devices:
        return mapping

    exact: dict[tuple[str, str], set[str]] = {}
    loose: dict[str, set[str]] = {}
    for raw in raw_devices:
        did = _text(raw.get("did") or raw.get("deviceID"))
        if not did:
            continue
        model = _text(raw.get("model")).lower()
        name = _text(raw.get("name"))
        if model and name:
            exact.setdefault((model, name), set()).add(did)
        if name:
            loose.setdefault(name, set()).add(did)

    for device in missing:
        uuid = _text(device.get("deviceID"))
        hw = _text(device.get("hardware")).lower()
        name = _text(device.get("name"))
        candidates = exact.get((f"xiaomi.wifispeaker.{hw}", name), set()) if hw and name else set()
        if len(candidates) != 1 and name:
            candidates = loose.get(name, set())
        # 重名时无法判断是哪一台，宁可不填也不能把另一台音箱配错。
        if len(candidates) == 1:
            mapping[uuid] = next(iter(candidates))
    return mapping

DEFAULT_INTERVAL = 0.1
# 所有监听音箱合计的对话读取预算（次/秒）；多选时按台数分摊，不放大总请求量。
POLL_BUDGET_PER_SECOND = 10.0
MIN_INTERVAL = 0.05
MAX_INTERVAL = 2.0

# ---- 小米接口 ----
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
ACCOUNT = "https://account.xiaomi.com"
MINA = "https://api.mina.mi.com"
MINA_PROFILE = "https://userprofile.mina.mi.com"
MIOT = "https://api.io.mi.com/app"

# serviceToken 24 小时过期，超过这个秒数就主动刷新
TOKEN_REFRESH_AGE = 6 * 3600

# ---- 事件 ----
EVENT_COMMAND = f"{DOMAIN}_command"

# ---- 运行时行为 ----
# 掐断小爱原生回答的候选手段（按顺序试，第一个生效就停）
KILL_VARIANTS = (
    ("player_play_operation", "mediaplayer", {"action": "stop", "media": "app_ios"}),
    ("player_play_operation", "mediaplayer", {"action": "stop", "media": "common"}),
    ("player_play_operation", "mediaplayer", {"action": "stop"}),
    ("player_pause", "mediaplayer", {"action": "pause", "media": "app_ios"}),
)
POLL_TIMEOUT = 2.0          # 单次轮询超时，避免一条僵死连接拖住整轮
AFTER_WATCH_SEC = 6.0       # 回复播完后继续盯多久，抓小爱残余回答
DURING_WATCH_SEC = 12.0     # 执行动作期间盯多久
REPLY_GUARD_SEC = 1.2       # "+0.22*字数" 是回复本身占用的时间窗，窗口内不判为原生回答
