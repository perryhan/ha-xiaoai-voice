"""二维码查看端点：通过 HA 签名 URL 返回内存里的 PNG，不写 /config/www。"""

from __future__ import annotations

from datetime import timedelta

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path

from .const import DOMAIN

# 仅保存登录流程进行中的二维码（key = flow_id），流程结束或取消时清除。
_PENDING_FLOW_QR: dict[str, bytes] = {}


class XiaoaiQrView(HomeAssistantView):
    """返回当前配置项或进行中的登录流程持有的二维码 PNG。"""

    url = "/api/xiaoai_voice/qr/{key}"
    name = "api:xiaoai_voice:qr"
    requires_auth = True

    async def get(self, request, key: str):
        png = _PENDING_FLOW_QR.get(key)
        if not png:
            return web.Response(status=404, text="QR code not found")
        return web.Response(
            body=png,
            content_type="image/png",
            headers={"Cache-Control": "no-store"},
        )


def async_ensure_qr_view(hass) -> None:
    """每个 HA 实例只注册一次二维码查看端点。"""
    flag = f"{DOMAIN}_qr_view_registered"
    if hass.data.get(flag):
        return
    hass.http.register_view(XiaoaiQrView())
    hass.data[flag] = True


def async_signed_qr_url(hass, key: str) -> str:
    """生成短期有效的签名 URL 路径（HA 会自动附加 authSig 查询参数）。"""
    return async_sign_path(
        hass,
        f"/api/xiaoai_voice/qr/{key}",
        timedelta(minutes=10),
    )


def remember_flow_qr(flow_id: str, png: bytes) -> None:
    _PENDING_FLOW_QR[flow_id] = png


def clear_flow_qr(flow_id: str) -> None:
    _PENDING_FLOW_QR.pop(flow_id, None)
