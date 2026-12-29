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
import time

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_create_clientsession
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
    CONF_RECEIVE_UUIDS,
    CONF_SPEAKERS,
    CONF_SSECURITY,
    CONF_USER_ID,
    DEFAULT_INTERVAL,
    DOMAIN,
    MODE_LABELS,
    MODE_SELECT,
    MODES,
    map_miot_devices,
    normalize_mode,
    resolve_receive_uuids,
    speaker_labels,
    speaker_uuid_for_id,
)
from .xiaomi import api
from . import qr

_LOGGER = logging.getLogger(__name__)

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
        # 每个配置项/每个登录流程单独持有一个 HA 管理的 aiohttp session；
        # async_create_clientsession 会创建独立 cookie jar，结束或移除流程时
        # 必须用 detach() 释放 HA 的清理钩子；不要 close 共享 connector。
        self._session: aiohttp.ClientSession | None = None
        self._reauth_entry = None

    def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = async_create_clientsession(
                self.hass,
                cookie_jar=aiohttp.CookieJar(unsafe=True),
            )
        return self._session

    def _detach_session(self) -> None:
        session = self._session
        self._session = None
        if session is not None:
            session.detach()

    @staticmethod
    def _consume_task(task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()

    @callback
    def async_remove(self) -> None:
        """流程关闭/取消/完成后清理二维码并 detach 条目 session。"""
        qr.clear_flow_qr(self.flow_id)
        task = self._task
        self._task = None
        self._login = None
        self._who = {}
        if task is not None and not task.done():
            task.cancel()
        self._detach_session()

    # ---------- 第一步：已有账号先列账号，新账号再登录 ----------
    async def async_step_user(self, user_input=None) -> FlowResult:
        """首装直接登录；已有账号时先展示账号列表，由用户决定查看还是新增。"""
        entries = self._async_current_entries()
        if entries:
            return self._accounts_menu(entries)
        return self._login_menu()

    def _login_menu(self) -> FlowResult:
        return self.async_show_menu(
            step_id="user",
            menu_options=["qr", "password"],
        )

    def _accounts_menu(self, entries) -> FlowResult:
        """给每个已有账号一个可点选项，另设一个明确的「添加新账号」入口。

        Home Assistant 的菜单支持 {step_id: 标签} 字典，并在选择后调用
        ``async_step_<step_id>``。这里按条目动态挂上只读说明步骤；不会自动
        触发登录，也不会把已有账号当成新账号再次添加。
        """
        menu_options: dict[str, str] = {}
        for entry in entries:
            account = str(
                entry.data.get(CONF_USER_ID) or entry.unique_id or "未知账号"
            )
            speakers = entry.data.get(CONF_SPEAKERS) or []
            key = f"account_{entry.entry_id}"

            async def _show_existing(user_input=None, selected=entry) -> FlowResult:
                current = next(
                    (
                        item
                        for item in self._async_current_entries()
                        if item.entry_id == selected.entry_id
                    ),
                    None,
                )
                if current is None:
                    return await self.async_step_user()
                return self._existing_account_form(current)

            setattr(self, f"async_step_{key}", _show_existing)
            menu_options[key] = f"已有账号 · {account}（{len(speakers)} 台音箱）"
        menu_options["add_account"] = "＋ 添加新的小米账号"
        return self.async_show_menu(
            step_id="accounts",
            menu_options=menu_options,
            description_placeholders={"count": str(len(entries))},
        )

    async def async_step_accounts(self, user_input=None) -> FlowResult:
        """Render the current account menu; HA requires a method for every shown step."""
        entries = self._async_current_entries()
        if not entries:
            return self._login_menu()
        return self._accounts_menu(entries)

    async def async_step_add_account(self, user_input=None) -> FlowResult:
        """用户明确选择添加新账号后，才进入扫码/账号密码登录。"""
        return self._login_menu()

    def _existing_account_form(self, entry) -> FlowResult:
        account = str(
            entry.data.get(CONF_USER_ID) or entry.unique_id or "未知账号"
        )
        speakers = entry.data.get(CONF_SPEAKERS) or []
        return self.async_show_form(
            step_id="existing_account",
            data_schema=vol.Schema({}),
            description_placeholders={
                "account": account,
                "speaker_count": str(len(speakers)),
            },
        )

    async def async_step_existing_account(self, user_input=None) -> FlowResult:
        """说明页的「返回账号列表」按钮。"""
        return await self.async_step_user()

    # ---------- 扫码登录：对话框直接显示官方二维码，自动轮询状态 ----------
    async def async_step_qr(self, user_input=None) -> FlowResult:
        """申请官方二维码 PNG，然后进入带二维码的进度页等待扫码确认。"""
        self._login = None
        self._task = None
        self._who = {}
        self._error = None
        self._qr_md = ""
        try:
            qr.async_ensure_qr_view(self.hass)
            session = self._ensure_session()
            self._login = api.QRLogin(session)
            await self._login.request()
            await self._publish_qr(self._login.qr_bytes)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("申请/保存二维码失败（%s）", type(err).__name__)
            qr.clear_flow_qr(self.flow_id)
            self._login = None
            self._detach_session()
            return self.async_abort(reason="qr_request_failed")
        self._task = self.hass.async_create_task(self._wait_scan())
        self._task.add_done_callback(self._consume_task)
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

    async def _publish_qr(self, png: bytes) -> None:
        """保存官方二维码 PNG 到内存，并把签名 markdown 图片串留给对话框。"""
        base = _base_url(self.hass)
        if not base:
            raise RuntimeError("Home Assistant 没有可用的内部/外部地址，无法显示二维码")
        self._qr_base = base
        qr.remember_flow_qr(self.flow_id, png)
        signed_path = qr.async_signed_qr_url(self.hass, self.flow_id)
        self._qr_md = f"![二维码]({base}{signed_path})"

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
            _LOGGER.warning("扫码未完成（%s）", type(err).__name__)
            qr.clear_flow_qr(self.flow_id)
            self._task = None
            self._login = None
            self._who = {}
            self._error = "qr_timeout"
            self._detach_session()
            # 当前处于 progress 步骤，只能转到 progress/progress_done，不能直接给表单
            return self.async_show_progress_done(next_step_id="retry")

        # 换 token
        session = self._ensure_session()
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
            _LOGGER.warning("换取 token 失败（%s）", type(err).__name__)
            qr.clear_flow_qr(self.flow_id)
            self._task = None
            self._login = None
            self._who = {}
            self._error = "token_failed"
            self._detach_session()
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
        session = self._ensure_session()
        try:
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
            _LOGGER.warning("账号密码登录失败（code=%s）", err.code)
            self._error = err.reason
            self._detach_session()
            return self._password_form()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("账号密码登录换取凭证失败: %s", type(err).__name__)
            self._error = "login_failed"
            self._detach_session()
            return self._password_form()
        self._who = {**creds, **tokens}
        self._who["device_id"] = creds["device_id"]
        return await self.async_step_finish()

    # ---------- 重新认证：只更新触发 reauth 的条目，不重复添加账号 ----------
    async def async_step_reauth(self, entry_data=None) -> FlowResult:
        getter = getattr(self, "_get_reauth_entry", None)
        if getter is not None:
            self._reauth_entry = getter()
        else:  # 兼容较旧 HA：reauth context 里带 entry_id
            entry_id = str(self.context.get("entry_id") or "")
            self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id)
        self._who = {}
        self._error = None
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None) -> FlowResult:
        return self.async_show_menu(
            step_id="reauth_confirm",
            menu_options=["qr", "password"],
        )

    # ---------- 自动完成：接管账号下所有小爱音箱 ----------
    async def async_step_finish(self, user_input=None) -> FlowResult:
        try:
            now = time.time()
            user_id = str(self._who["user_id"])
            reauth_entry = self._reauth_entry
            if reauth_entry is None:
                # 一个配置条目 = 一个小米账号。同账号不重复添加；不同账号可各自新增。
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_configured()
                # 兼容早期可能没有写入 unique_id 的条目，仍按已保存的账号 ID 去重。
                if any(
                    str(existing.data.get(CONF_USER_ID) or "") == user_id
                    for existing in self._async_current_entries()
                ):
                    return self.async_abort(reason="already_configured")
            else:
                # 一些旧条目没有写入 unique_id，但 data 里仍有原来的账号 ID；
                # 两处身份都要核对，避免把别的账号凭据写进原条目。
                if any(
                    str(saved_id) != user_id
                    for saved_id in (
                        reauth_entry.unique_id,
                        reauth_entry.data.get(CONF_USER_ID),
                    )
                    if saved_id
                ):
                    return self.async_abort(reason="reauth_account_mismatch")

            session = self._ensure_session()
            mini = api.MiniSession(
                session,
                user_id=user_id,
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
                _LOGGER.warning("拉取设备列表失败（%s）", type(err).__name__)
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
            now = time.time()
            data = {
                CONF_USER_ID: user_id,
                CONF_PASS_TOKEN: self._who["pass_token"],
                CONF_DEVICE_ID: self._who["device_id"],
                CONF_SSECURITY: mini.ssecurity,
                CONF_MINA_TOKEN: mini.mina_token,
                CONF_MINA_SAVED: mini.mina_saved or now,
                # _match_miot 可能已经换到小米云 token，不能把它丢掉
                CONF_MIOT_TOKEN: mini.miot_token,
                CONF_MIOT_SAVED: mini.miot_saved if mini.miot_token else 0,
                CONF_SPEAKERS: speakers,
            }
            if reauth_entry is None:
                return self.async_create_entry(
                    title=f"小爱语音桥 · {user_id}",
                    data=data,
                    options={
                        CONF_MODE: MODE_SELECT,
                        CONF_INTERVAL: DEFAULT_INTERVAL,
                        CONF_REPLY_DID: speakers[0]["uuid"],
                        CONF_RECEIVE_UUIDS: [s["uuid"] for s in speakers],
                    },
                )

            changed = self.hass.config_entries.async_update_entry(
                reauth_entry,
                data={**reauth_entry.data, **data},
            )
            # 更新监听器存在时，update_entry 已调度重载；否则（或凭据未变）
            # 显式安排一次重载，避免 reauth 成功后仍使用旧 session。
            if not changed or not reauth_entry.update_listeners:
                self.hass.config_entries.async_schedule_reload(reauth_entry.entry_id)
            return self.async_abort(reason="reauth_successful")
        finally:
            qr.clear_flow_qr(self.flow_id)
            self._detach_session()

    async def _match_miot(self, mini, devices: list[dict]) -> dict[str, str]:
        """把 MiNA 音箱映射到米家的数字 did。

        优先使用 MiNA device_list 自带的权威字段 miotDID；只有缺失时才查
        MIoT 列表并按型号+名称唯一匹配，绝不把同名同型号音箱混成一台。
        """
        mapping = map_miot_devices(devices, [])
        expected = {str(d.get("deviceID")) for d in devices if d.get("deviceID")}
        if len(mapping) >= len(expected):
            return mapping
        try:
            raw = await api.MiotClient(mini).device_list()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "拉取米家设备列表失败（%s），保留已按 miotDID 配好的映射",
                type(err).__name__,
            )
            return mapping
        mapping = map_miot_devices(devices, raw)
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
        speakers = self._entry.data.get(CONF_SPEAKERS) or []
        if user_input is not None:
            data = {**self._entry.options, **user_input}
            data[CONF_RECEIVE_UUIDS] = resolve_receive_uuids(
                speakers, data.get(CONF_RECEIVE_UUIDS)
            )
            return self.async_create_entry(data=data)

        current = {
            **{CONF_MODE: MODE_SELECT, CONF_REPLY_DID: "", CONF_RECEIVE_UUIDS: None},
            **self._entry.options,
        }
        current_mode = normalize_mode(current.get(CONF_MODE))
        labels = speaker_labels(speakers)
        mode_options = [SelectOptionDict(value=m, label=MODE_LABELS[m]) for m in MODES]
        current_receive = resolve_receive_uuids(speakers, current.get(CONF_RECEIVE_UUIDS))
        wanted_reply = current.get(CONF_REPLY_DID) or self._entry.data.get(CONF_REPLY_DID)
        default_reply = speaker_uuid_for_id(speakers, wanted_reply) or (
            str(speakers[0].get("uuid") or "") if speakers else ""
        )
        reply_field = (
            vol.Optional(CONF_REPLY_DID, default=default_reply)
            if default_reply
            else vol.Optional(CONF_REPLY_DID)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_MODE, default=current_mode
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=mode_options, mode=SelectSelectorMode.LIST
                        )
                    ),
                    reply_field: SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=s["uuid"], label=label)
                                for s, label in zip(speakers, labels)
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(
                        CONF_RECEIVE_UUIDS, default=current_receive
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=s["uuid"], label=label)
                                for s, label in zip(speakers, labels)
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                            multiple=True,
                        )
                    ),
                }
            ),
        )
