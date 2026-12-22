"""粗筛一句话是否值得交给 Home Assistant 对话层。

这里不识别意图、不决定开关、不读传感器代答、也不调用任何服务。
设备名与别名只从 HA 的实体状态和实体注册表读取，用来判断一句话是否
可能和家里设备有关；真正的理解、执行、查询和回复全部由 HA 完成。
"""

from __future__ import annotations

import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

# 读取 friendly_name / aliases 的实体域。名单只服务于"这句话提到了谁"，
# 不表示桥会操作这些域。
NAMED_DOMAINS = (
    "light",
    "switch",
    "cover",
    "fan",
    "climate",
    "sensor",
    "binary_sensor",
    "media_player",
    "vacuum",
    "lock",
    "humidifier",
    "water_heater",
    "scene",
    "script",
    "button",
    "number",
    "select",
)

# 这些只是"值得问 HA 一句"的粗线索，不是意图分类。猜错最多多问一次 HA；
# HA 返回 error 时，桥会回退到小爱原答案或沉默，不会照着猜出来的意图执行。
ASSISTANT_CUES = (
    "几点", "时间", "几号", "星期", "日期", "天气", "温度", "湿度",
    "电量", "电池", "多少电", "有电", "剩余电", "状态", "情况",
    "你好", "你是谁", "笑话", "新闻", "闹钟", "提醒", "定时", "倒计时",
    "播放", "放首", "音乐",
    "什么", "怎么", "为什么", "如何", "多少", "哪", "谁", "吗", "呢",
)

# 没点名具体实体时，泛称设备 + 操作词才交给 HA；由 HA 判断能不能做。
GENERIC_TARGETS = ("灯", "空调", "风扇", "窗帘", "插座", "开关", "电视", "音箱")
ACTION_CUES = (
    "打开", "开启", "关掉", "关闭", "关上", "开一下", "关一下",
    "调", "设", "切换", "启动", "停止", "开", "关", "亮", "灭",
)


def has(text: str, words) -> bool:
    return any(word in text for word in words)


def clean_name(name: str) -> str:
    """把 'X2D_20P5BJ680501195 客厅灯' 这种带设备前缀的名字裁成 '客厅灯'。"""
    parts = (name or "").split()
    if len(parts) >= 2 and len(parts[0]) >= 8 and any(c.isdigit() for c in parts[0]):
        return " ".join(parts[1:])
    return name


class Matcher:
    """HA 实体名单 + 粗筛。名单缓存 5 秒，避免每句话都读一次注册表。"""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._at = 0.0
        self._items: list[dict] = []

    # ---------------------------------------------------------------- 名单
    def devices(self) -> list[dict]:
        """读取 HA 的实体名与别名；不读状态来生成答案，只用于点名筛选。"""
        now = time.monotonic()
        if self._items and now - self._at < 5:
            return self._items
        reg = er.async_get(self.hass)
        items: list[dict] = []
        for state in self.hass.states.async_all():
            domain, _, _obj = state.entity_id.partition(".")
            if domain not in NAMED_DOMAINS:
                continue
            raw_name = state.attributes.get("friendly_name")
            name = clean_name(raw_name.strip()) if isinstance(raw_name, str) else ""
            aliases = [name] if name else []
            # 「设备名 实体名」这种友好名，用户通常只说后半段，补一个尾段别名
            tail = name.rsplit(" ", 1)[-1] if " " in name else ""
            if len(tail) >= 2 and tail not in aliases:
                aliases.append(tail)
            entry = reg.async_get(state.entity_id)
            if entry is not None:
                for alias in entry.aliases or ():
                    # 2026.12 起别名可能含 ComputedNameType 哨兵（表示"用设备名"），只收字符串
                    if not isinstance(alias, str):
                        continue
                    alias = alias.strip()
                    if alias and alias not in aliases:
                        aliases.append(alias)
            items.append(
                {
                    "entity": state.entity_id,
                    "domain": domain,
                    "name": name,
                    "aliases": [a for a in aliases if len(a) >= 2],
                }
            )
        self._items, self._at = items, now
        return items

    def find_device(self, text: str) -> tuple[dict | None, int, str]:
        """找出被点名的实体；命中多个时取别名最长的那个。"""
        best, best_len, best_alias = None, 0, ""
        for dev in self.devices():
            for alias in dev["aliases"]:
                if alias in text and len(alias) > best_len:
                    best, best_len, best_alias = dev, len(alias), alias
        return best, best_len, best_alias

    # ---------------------------------------------------------------- 筛选
    def prefilter(self, text: str) -> bool:
        """只判断"要不要问 HA"，不判断这句话是什么意思。"""
        q = (text or "").strip()
        if not q:
            return False
        if self.find_device(q)[0] is not None:
            return True
        if has(q, ASSISTANT_CUES):
            return True
        return any(target in q for target in GENERIC_TARGETS) and has(q, ACTION_CUES)
