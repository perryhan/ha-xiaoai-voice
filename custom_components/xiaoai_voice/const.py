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
CONF_INTERVAL = "interval"
CONF_MODE = "mode"

# ---- 模式 ----
MODE_OBSERVE = "observe"
MODE_SELECT = "select"
MODE_ALL = "all"
MODES = (MODE_OBSERVE, MODE_SELECT, MODE_ALL)
MODE_LABELS = {
    MODE_OBSERVE: "只听不做：只记录听到的话，不打断小爱、不回话",
    MODE_SELECT: "只回应点名的设备（推荐）：说到家里的灯/开关等才接管",
    MODE_ALL: "接管所有指令：包括音乐、闹钟等，都会由 Home Assistant 回答",
}
# 设备页上下拉框直接显示的短标签；配置条目里仍保存 observe/select/all 原值。
MODE_UI_LABELS = {
    MODE_OBSERVE: "只听不做（只记录）",
    MODE_SELECT: "只回应点名的设备（推荐）",
    MODE_ALL: "接管所有指令",
}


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

DEFAULT_INTERVAL = 0.1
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
