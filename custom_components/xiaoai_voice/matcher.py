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
        """只问一件事：这句话有没有点名 HA 里实际存在的实体。

        不从问法、动词或设备泛称猜测助手能力。小爱原生能答的天气、时间、
        常识问答，只要没有提到 HA 里真实存在的名称或别名，就完全不接管。
        """
        q = (text or "").strip()
        if not q:
            return False
        return self.find_device(q)[0] is not None
