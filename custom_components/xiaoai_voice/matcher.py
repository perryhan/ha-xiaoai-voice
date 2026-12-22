"""把一句"对小爱说的话"翻译成：执行哪个设备、说什么、还是不管。

这里只有判定，没有任何副作用；设备名与别名一律来自 HA 实体注册表，
所以"叫什么"永远在 HA 里配置，集成本身不需要为任何设备改代码。
"""

from __future__ import annotations

import re
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

ON_WORDS = ["打开", "开启", "开开", "开一下", "开", "亮", "通电"]
OFF_WORDS = ["关闭", "关掉", "关上", "关一下", "关", "灭", "断电"]

# 参与"点名"匹配的实体域
DOMAINS = ("light", "switch", "cover", "fan", "climate")

# 这些查询用 HA 内置意图表达不出来，由集成自己回答
QUERY_WORDS = [
    "几点", "时间", "几号", "星期",
]

# 这些是 HA 里电池传感器的自然问法；只有真的匹配到传感器才会接管。
BATTERY_QUERY_WORDS = [
    "电量", "电池", "多少电", "有电", "剩余电",
]
BATTERY_SUFFIXES = (
    "剩余电量", "电池电量", "电量百分比", "电量", "电池",
)

LEADING = re.compile(r"^(小爱同学|小爱|请|帮我|麻烦你|麻烦)+")


def has(text: str, words) -> bool:
    return any(w in text for w in words)


def clean_name(name: str) -> str:
    """把 'X2D_20P5BJ680501195 客厅灯' 这种带设备前缀的名字裁成 '客厅灯'。"""
    parts = (name or "").split()
    if len(parts) >= 2 and len(parts[0]) >= 8 and any(c.isdigit() for c in parts[0]):
        return " ".join(parts[1:])
    return name


class Matcher:
    """设备名单 + 判定。名单缓存 5 秒，避免每句话都读一次注册表。"""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._at = 0.0
        self._items: list[dict] = []

    # ---------------------------------------------------------------- 名单
    def devices(self) -> list[dict]:
        now = time.monotonic()
        if self._items and now - self._at < 5:
            return self._items
        reg = er.async_get(self.hass)
        items: list[dict] = []
        for state in self.hass.states.async_all():
            domain, _, _obj = state.entity_id.partition(".")
            if domain not in DOMAINS:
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
                    "state": state.state,
                }
            )
        self._items, self._at = items, now
        return items

    def find_device(self, text: str) -> tuple[dict | None, int, str]:
        """找出被点名的设备；命中多个时取别名最长的那个。"""
        best, best_len, best_alias = None, 0, ""
        for dev in self.devices():
            for alias in dev["aliases"]:
                if alias in text and len(alias) > best_len:
                    best, best_len, best_alias = dev, len(alias), alias
        return best, best_len, best_alias

    def light_labels(self) -> list[str]:
        """追问时能报出来的名单：优先最短的含"灯"别名，其次实体名。"""
        out: list[str] = []
        for dev in self.devices():
            name = dev["name"] or ""
            cand = [a for a in dev["aliases"] if "灯" in a]
            if not cand and not (dev["domain"] == "light" or "灯" in name):
                continue
            label = min(cand, key=len) if cand else name
            if label and label not in out:
                out.append(label)
        return out

    def battery_sensors(self) -> list[dict]:
        """HA 中可查询的电池/电量传感器，以及用户可能叫出的设备名。

        「厕所灯 电量」这类实体既可能被叫全名，也可能只叫前面的设备名；
        两种都收作别名。其它没有电池语义的传感器不参与。
        """
        reg = er.async_get(self.hass)
        items: list[dict] = []
        for state in self.hass.states.async_all():
            if not state.entity_id.startswith("sensor."):
                continue
            attrs = state.attributes or {}
            raw_name = attrs.get("friendly_name")
            raw = raw_name.strip() if isinstance(raw_name, str) else ""
            name = clean_name(raw) if raw else ""
            if not name:
                continue
            is_battery = (
                attrs.get("device_class") == "battery"
                or "电量" in name
                or "电池" in name
            )
            if not is_battery:
                continue
            def strip_battery_suffix(value: str) -> str:
                for suffix in BATTERY_SUFFIXES:
                    if value.endswith(suffix) and len(value) > len(suffix):
                        return value[:-len(suffix)].strip(" -_·:：")
                return value

            clean_label = strip_battery_suffix(name)
            raw_label = strip_battery_suffix(raw)
            # 「X2D_… 客厅灯 电量」裁掉设备前缀后叫「客厅灯」；但
            # 「DC:04:… 电池电量」裁掉后只剩泛词，此时保留原始设备标识。
            label = clean_label if clean_label not in BATTERY_SUFFIXES else raw_label
            aliases = [name]
            for alias in (raw, clean_label, raw_label):
                if len(alias) >= 2 and alias not in aliases:
                    aliases.append(alias)
            entry = reg.async_get(state.entity_id)
            if entry is not None:
                for alias in entry.aliases or ():
                    if not isinstance(alias, str):
                        continue
                    alias = alias.strip()
                    if alias and alias not in aliases:
                        aliases.append(alias)
            items.append(
                {
                    "entity": state.entity_id,
                    "name": name,
                    "label": label or name,
                    "aliases": [a for a in aliases if len(a) >= 2],
                    "state": state.state,
                    "unit": str(attrs.get("unit_of_measurement") or ""),
                }
            )
        return items

    def find_battery_sensor(self, text: str) -> tuple[dict | None, str]:
        """按别名找电量传感器；多个命中取最长（最具体）的别名。"""
        best, best_len, best_alias = None, 0, ""
        for item in self.battery_sensors():
            for alias in item["aliases"]:
                if alias in text and len(alias) > best_len:
                    best, best_len, best_alias = item, len(alias), alias
        return best, best_alias

    def battery_report(self, text: str) -> tuple[str, object]:
        """回答电量查询；只读 HA 状态，不调用任何服务。"""
        sensors = self.battery_sensors()
        item, _hit = self.find_battery_sensor(text)
        if item is None:
            # 只说了「灯的电量」：家里只有一种带电池的灯时直接答它，多个再追问。
            lamps = [s for s in sensors if "灯" in s["label"]]
            if "灯" in text:
                if len(lamps) == 1:
                    item = lamps[0]
                elif lamps:
                    names = "、".join(s["label"] for s in lamps[:5])
                    return ("say", "你是要查哪个灯的电量？我能查%s。" % names)
                else:
                    return ("say", "我在 Home Assistant 里没有找到带电量传感器的灯。")
            else:
                names = "、".join(s["label"] for s in sensors[:5])
                if len(sensors) == 1:
                    item = sensors[0]
                elif sensors:
                    return ("say", "你是要查哪个设备的电量？我能查%s。" % names)
                else:
                    return ("say", "我在 Home Assistant 里没有找到电量传感器。")

        label = item["label"]
        state = str(item.get("state") or "").strip()
        if state in ("", "unknown", "unavailable", "none"):
            return ("say", "现在读不到%s的电量。" % label)
        value = state
        try:
            number = float(state)
        except ValueError:
            return ("say", "%s的电量显示为%s。" % (label, state))
        else:
            value = "%d" % int(number) if number.is_integer() else "%g" % round(number, 2)
        unit = item.get("unit") or ""
        if unit == "%":
            return ("say", "%s的电量是%s%%。" % (label, value))
        return ("say", "%s的电量是%s%s。" % (label, value, (" " + unit) if unit else ""))

    # ---------------------------------------------------------------- 状态
    def _state(self, entity_id: str):
        state = self.hass.states.get(entity_id)
        return None if state is None else state.state

    @staticmethod
    def now_report() -> str:
        lt = time.localtime()
        weekday = "一二三四五六日"[lt.tm_wday]
        return "现在是%s点%s分，%d月%d日，星期%s。" % (
            lt.tm_hour, "%02d" % lt.tm_min, lt.tm_mon, lt.tm_mday, weekday
        )

    # ---------------------------------------------------------------- 判定
    def prefilter(self, text: str) -> bool:
        """粗筛：这句话是否可能归我们管。

        判错最坏只是白问一次（零副作用），不会造成"掐断后沉默"；
        但也不能太宽——"开空调"这种 HA 里没有的设备不该被我们接管。
        """
        if has(text, QUERY_WORDS) or has(text, BATTERY_QUERY_WORDS):
            return True
        wants = has(text, ON_WORDS) or has(text, OFF_WORDS)
        if not wants:
            return False
        if self.find_device(text)[0] is not None:
            return True
        return "灯" in text

    def route(self, text: str) -> tuple[str, object]:
        """返回 (kind, payload)：action / say / none。"""
        q = LEADING.sub("", (text or "").strip()).strip()
        want_on = has(q, ON_WORDS)
        want_off = has(q, OFF_WORDS)

        dev, _hitlen, hitname = self.find_device(q)
        if dev and (want_on or want_off):
            label = hitname or dev["name"] or dev["entity"]
            if want_on and not want_off:
                on = True
            elif want_off and not want_on:
                on = False
            else:
                return ("say", "你是要打开还是关闭%s？" % label)
            return ("action", (dev, on, "%s%s。" % (label, "打开了" if on else "关掉了")))

        if "灯" in q and (want_on or want_off):
            names = self.light_labels()
            if names:
                return ("say", "你说的是哪个灯？我现在只认得%s。" % "、".join(names))
            return ("say", "你说的是哪个灯？请先在 Home Assistant 里给灯起个名字。")

        if has(q, ["几点", "时间"]):
            return ("say", self.now_report())

        if has(q, BATTERY_QUERY_WORDS):
            return self.battery_report(q)

        return ("none", None)
