"""配置流程：扫码或账号密码登录小米账号 → 自动完成。

面向外部用户：
  * 不预置任何 userId / passToken / deviceId；
  * 二维码由小米官方接口直接给出 PNG，扫码后 HA 自动轮询并在手机确认后完成；
  * 也可用小米账号（手机号/邮箱/小米 ID）+ 密码登录；
  * 凭据只用于换取 token，token 存在配置条目里，日志不打印；
  * 默认接管账号下所有小爱音箱，之后可在「选项」里改。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_DEVICE_ID,
    CONF_INTERVAL,
    CONF_MINA_SAVED,
    CONF_MINA_TOKEN,
    CONF_MIOT_SAVED,
    CONF_MIOT_TOKEN,
    CONF_MODE,
    CONF_PASS_TOKEN,
    CONF_REPLY_DID,
    CONF_SPEAKERS,
    CONF_SSECURITY,
    CONF_USER_ID,
    DEFAULT_INTERVAL,
    DOMAIN,
    MODE_LABELS,
    MODE_SELECT,
    MODES,
)
from .xiaomi import api

_LOGGER = logging.getLogger(__name__)

QR_FILE = "xiaoai_voice_qr.png"
QR_PATH = f"/local/{QR_FILE}"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"


def _base_url(hass) -> str:
    """HA 的地址。markdown 图片必须用绝对地址：配置对话框里的 markdown 不允许相对 URL。"""
    for attr in ("internal_url", "external_url"):
        value = getattr(hass.config, attr, None)
        if value:
            return str(value).rstrip("/")
    try:
        return get_url(hass, allow_cloud=False, allow_external=False, allow_ip=True).rstrip("/")
    except NoURLAvailableError:
        return ""


def _write_qr(png: bytes, path: str) -> None:
    """把小米接口返回的官方二维码 PNG 原样落盘。"""
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as fp:
        fp.write(png)
    os.replace(tmp, path)


class XiaoaiVoiceConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """扫一次码就完成添加。"""

    VERSION = 1

    def __init__(self) -> None:
        self._login: api.QRLogin | None = None
        self._task: asyncio.Task | None = None
        self._who: dict = {}
        self._error: str | None = None
        self._qr_md = ""
        self._qr_base = ""
        self._username = ""

    # ---------- 第一步：选择登录方式 ----------
    async def async_step_user(self, user_input=None) -> FlowResult:
        """提供「扫码登录」和「账号密码登录」两种方式。"""
        return self.async_show_menu(
            step_id="user",
            menu_options=["qr", "password"],
        )

    # ---------- 扫码登录：对话框直接显示官方二维码，自动轮询状态 ----------
    async def async_step_qr(self, user_input=None) -> FlowResult:
        """申请官方二维码 PNG，然后进入带二维码的进度页等待扫码确认。"""
        self._login = None
        self._task = None
        self._who = {}
        self._error = None
        self._qr_md = ""
        session = async_get_clientsession(self.hass)
        self._login = api.QRLogin(session)
        try:
            data = await self._login.request()
            await self._publish_qr(self._login.qr_bytes, data.get("qr", ""))
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("申请/保存二维码失败: %s", err)
            self._login = None
            return self.async_abort(reason="qr_request_failed")
        self._task = self.hass.async_create_task(self._wait_scan())
        return await self.async_step_scan()

    async def _wait_scan(self) -> None:
        assert self._login is not None
        raw = await self._login.wait(timeout=240)
        if isinstance(raw, str):
            raw = json.loads(api._strip(raw))
        # 小米返回的是驼峰字段，统一换成内部用的下划线键，避免两套命名混用
        self._who = {
            "user_id": str(raw.get("userId") or ""),
            "pass_token": str(raw.get("passToken") or ""),
            "ssecurity": str(raw.get("ssecurity") or ""),
            "c_user_id": str(raw.get("cUserId") or ""),
            "location": str(raw.get("location") or ""),
            "device_id": api._rand_device_id(),
        }

    async def _publish_qr(self, png: bytes, _url: str = "") -> None:
        """把官方二维码 PNG 放到 /config/www，并把 markdown 图片串留给对话框。"""
        www = self.hass.config.path("www")
        await self.hass.async_add_executor_job(os.makedirs, www, 0o755, True)
        path = os.path.join(www, QR_FILE)
        stamp = int(self.hass.loop.time())
        base = _base_url(self.hass)
        if not base:
            raise RuntimeError("Home Assistant 没有可用的内部/外部地址，无法显示二维码")
        self._qr_base = base
        await self.hass.async_add_executor_job(_write_qr, png, path)
        self._qr_md = f"![二维码]({base}{QR_PATH}?t={stamp})"

    def _progress(self) -> FlowResult:
        return self.async_show_progress(
            step_id="scan",
            progress_action="waiting_for_scan",
            progress_task=self._task,
            description_placeholders={
                "qr_image": self._qr_md,
            },
        )

    async def async_step_scan(self, user_input=None) -> FlowResult:
        if self._task is None:
            return self.async_abort(reason="unknown")
        if not self._task.done():
            return self._progress()

        err = self._task.exception()
        if err is not None:
            _LOGGER.warning("扫码未完成: %s", err)
            self._task = None
            self._login = None
            self._who = {}
            self._error = "qr_timeout"
            # 当前处于 progress 步骤，只能转到 progress/progress_done，不能直接给表单
            return self.async_show_progress_done(next_step_id="retry")

        # 换 token
        session = async_get_clientsession(self.hass)
        device_id = self._who.get("device_id") or api._rand_device_id()
        direct = None
        try:
            direct = await api.token_from_location(
                session,
                self._who.get("location") or "",
                user_id=self._who["user_id"],
                pass_token=self._who["pass_token"],
                device_id=device_id,
            )
            if direct:
                tokens = {
                    "service_token": direct,
                    "ssecurity": self._who.get("ssecurity") or "",
                    "user_id": self._who["user_id"],
                }
            else:
                # location 缺字段/过期时的兼容路径。注意这一步会消耗 passToken；
                # 正常新流程都应走上面的直接跟随，才能再换到 xiaomiio token。
                tokens = await api.service_token(
                    session,
                    user_id=self._who["user_id"],
                    pass_token=self._who["pass_token"],
                    device_id=device_id,
                    sid="micoapi",
                )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("换取 token 失败: %s", err)
            self._task = None
            self._login = None
            self._who = {}
            self._error = "token_failed"
            return self.async_show_progress_done(next_step_id="retry")

        self._who.update(tokens)
        # 后续续期必须沿用首次换 token 时的 deviceId，不能另生成一个
        self._who["device_id"] = device_id
        self._who["_mina_via_location"] = bool(direct)
        return self.async_show_progress_done(next_step_id="finish")

    # ---------- 失败重试 ----------
    async def async_step_retry(self, user_input=None) -> FlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="retry",
                data_schema=vol.Schema({}),
                errors={"base": self._error or "unknown"},
            )
        self._error = ""
        return await self.async_step_qr()

    # ---------- 账号密码登录 ----------
    def _password_form(self) -> FlowResult:
        errors = {"base": self._error} if self._error else {}
        return self.async_show_form(
            step_id="password",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=self._username): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.TEXT)
                    ),
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_password(self, user_input=None) -> FlowResult:
        """小米账号 + 密码登录；密码只在本次请求内使用，不保存。"""
        if user_input is None:
            return self._password_form()
        username = str(user_input.get(CONF_USERNAME, "")).strip()
        password = str(user_input.get(CONF_PASSWORD, ""))
        self._username = username
        if not username or not password:
            self._error = "missing_credentials"
            return self._password_form()
        self._error = None
        try:
            async with aiohttp.ClientSession(
                cookie_jar=aiohttp.CookieJar(unsafe=True)
            ) as session:
                creds = await api.password_login(
                    session, username=username, password=password
                )
                tokens = await api.service_token(
                    session,
                    user_id=creds["user_id"],
                    pass_token=creds["pass_token"],
                    device_id=creds["device_id"],
                    sid="micoapi",
                )
        except api.PasswordLoginError as err:
            _LOGGER.warning("账号密码登录失败: %s (code=%s)", err.reason, err.code)
            self._error = err.reason
            return self._password_form()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("账号密码登录换取凭证失败: %s", type(err).__name__)
            self._error = "login_failed"
            return self._password_form()
        self._who = {**creds, **tokens}
        self._who["device_id"] = creds["device_id"]
        return await self.async_step_finish()

    # ---------- 自动完成：接管账号下所有小爱音箱 ----------
    async def async_step_finish(self, user_input=None) -> FlowResult:
        session = async_get_clientsession(self.hass)
        now = time.time()
        mini = api.MiniSession(
            session,
            user_id=str(self._who["user_id"]),
            pass_token=self._who["pass_token"],
            device_id=self._who["device_id"],
            ssecurity=self._who["ssecurity"],
            mina_token=self._who["service_token"],
            # 这个 token 是刚刚换到的，时间戳必须一并保存；写成 0 会让
            # 首次加载立刻判成过期并重新 serviceLogin。
            mina_saved=now,
            miot_token="",
            miot_saved=0,
        )
        try:
            raw = await api.MinaClient(mini).device_list()
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("拉取设备列表失败: %s", err)
            return self.async_abort(reason="speaker_list_failed")
        devices = [d for d in raw if d.get("deviceID") and d.get("hardware")]
        if not devices:
            return self.async_abort(reason="no_speaker")

        miot_map = await self._match_miot(mini, devices)
        speakers = [
            {
                "uuid": d["deviceID"],
                "hw": d.get("hardware", ""),
                "name": d.get("name", d["deviceID"]),
                "miot": miot_map.get(d["deviceID"], ""),
            }
            for d in devices
        ]
        await self.async_set_unique_id(str(self._who["user_id"]))
        self._abort_if_unique_id_configured()
        now = time.time()
        return self.async_create_entry(
            title=f"小爱语音桥 · {self._who['user_id']}",
            data={
                CONF_USER_ID: str(self._who["user_id"]),
                CONF_PASS_TOKEN: self._who["pass_token"],
                CONF_DEVICE_ID: self._who["device_id"],
                CONF_SSECURITY: mini.ssecurity,
                CONF_MINA_TOKEN: mini.mina_token,
                CONF_MINA_SAVED: mini.mina_saved or now,
                # _match_miot 可能已经换到小米云 token，不能把它丢掉
                CONF_MIOT_TOKEN: mini.miot_token,
                CONF_MIOT_SAVED: mini.miot_saved if mini.miot_token else 0,
                CONF_SPEAKERS: speakers,
                CONF_REPLY_DID: speakers[0]["uuid"],
            },
            options={
                CONF_MODE: MODE_SELECT,
                CONF_INTERVAL: DEFAULT_INTERVAL,
            },
        )

    async def _match_miot(self, mini, devices: list[dict]) -> dict[str, str]:
        """把 MiNA 音箱映射到米家的数字 did（按型号+名称配对，配不上就留空）。"""
        try:
            raw = await api.MiotClient(mini).device_list()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("拉取米家设备列表失败，发声将只走 MiNA: %s", err)
            return {}
        exact: dict[tuple, str] = {}
        loose: dict[str, str] = {}
        for d in raw:
            did = d.get("did") or d.get("deviceID")
            if not did:
                continue
            model = (d.get("model") or "").lower()
            name = d.get("name") or ""
            if model and name:
                exact[(model, name)] = str(did)
            if name:
                loose.setdefault(name, str(did))
        mapping: dict[str, str] = {}
        for d in devices:
            hw = (d.get("hardware") or "").lower()
            name = d.get("name") or ""
            mapping[d["deviceID"]] = (
                exact.get((f"xiaomi.wifispeaker.{hw}", name))
                or loose.get(name)
                or ""
            )
        return mapping

    # ---------- 选项 ----------
    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return XiaoaiVoiceOptionsFlow(config_entry)


class XiaoaiVoiceOptionsFlow(config_entries.OptionsFlow):
    """工作模式、用哪台音箱回答。

    选项保存后由 __init__.py 里注册的 update listener 负责重载条目；
    HA 的 OptionsFlowWithReload 与 update listener 互斥，因此这里用普通 OptionsFlow。
    """

    def __init__(self, config_entry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input=None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(data={**self._entry.options, **user_input})

        current = {**{CONF_MODE: MODE_SELECT, CONF_REPLY_DID: ""}, **self._entry.options}
        speakers = self._entry.data.get(CONF_SPEAKERS) or []
        mode_options = [SelectOptionDict(value=m, label=MODE_LABELS[m]) for m in MODES]
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_MODE, default=current.get(CONF_MODE, MODE_SELECT)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=mode_options, mode=SelectSelectorMode.LIST
                        )
                    ),
                    vol.Optional(
                        CONF_REPLY_DID,
                        default=self._entry.options.get(CONF_REPLY_DID)
                        or self._entry.data.get(CONF_REPLY_DID),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=s["uuid"], label=s.get("name") or s["uuid"]
                                )
                                for s in speakers
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )
