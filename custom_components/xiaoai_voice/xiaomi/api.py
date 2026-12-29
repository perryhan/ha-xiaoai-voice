"""小米云接口：扫码/账号密码登录、token 换发、MiNA（小爱）与 MIoT（米家）。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import math
import os
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import aiohttp

from ..const import ACCOUNT, MINA, MINA_PROFILE, MIOT, UA
from . import sign as sg

# 测试/代理用：四个基址可以在配置条目里覆盖（默认走真实小米云）
_BASES = {"account": ACCOUNT, "mina": MINA, "profile": MINA_PROFILE, "miot": MIOT}


def set_bases(**kwargs) -> None:
    """覆盖接口基址，仅供自建代理或离线测试使用。"""
    for key, value in kwargs.items():
        if value and key in _BASES:
            _BASES[key] = str(value).rstrip("/")


def _b(key: str) -> str:
    return _BASES[key]


__all__ = [
    "QRLogin",
    "XiaoaiAuthError",
    "PasswordLoginError",
    "ConversationError",
    "ConversationRecords",
    "password_login",
    "MiniSession",
    "MinaClient",
    "MiotClient",
]


class ConversationError(RuntimeError):
    """读取对话记录失败；HTTP 429 时带上服务端要求的最短等待时间。"""

    def __init__(
        self, message: str, *, status: int | None = None, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class ConversationRecords(list):
    """对话记录列表，附带云端本次返回的限流剩余配额（若有）。"""

    def __init__(self, records=(), *, rate_remaining: int | None = None) -> None:
        super().__init__(records)
        self.rate_remaining = rate_remaining


def _rate_remaining(headers: dict[str, str]) -> int | None:
    """读取 X-Rate-Limit-Remaining；字段缺失或不是非负整数时返回 None。"""
    for key, value in headers.items():
        if key.lower() != "x-rate-limit-remaining":
            continue
        try:
            remaining = int(str(value).strip())
        except (TypeError, ValueError):
            return None
        return remaining if remaining >= 0 else None
    return None


def _retry_after_seconds(raw: object) -> float | None:
    """解析 Retry-After 的秒数或 HTTP 日期；只接受有限非负数，封顶 60 秒。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        seconds = moment.timestamp() - time.time()
    if not math.isfinite(seconds):
        return None
    return min(60.0, max(0.0, seconds))


# 账号登录端点沿用 MiService 验证过的移动端 UA（只用于 serviceLogin/Auth2）
_LOGIN_UA = (
    "APP/com.xiaomi.mihome APPV/11.3.203 iosPassportSDK/4.2.50 iOS/26.3.1 "
    "MK/aVBob25lMTcsMg== DEVT/aVBob25l DEVS/aU9T BRA/QXBwbGU= L/zh_CN"
)

# 与生产桥接 refresh_sid() 一致的米家 Android UA。passToken 换 serviceToken
# 时必须使用这套客户端标识；桌面浏览器 UA 虽然偶尔也能换到第一份 token，
# 但随后 passToken 会立刻失效（70016），导致第二个 sid 换不到。
_SERVICE_UA = (
    "Android-7.1.1-1.0.0-ONEPLUS A3010-136-80548f4f0a2b3c4d-APP/"
    "xiaom.smarthome APPV/62830"
)


class XiaoaiAuthError(RuntimeError):
    """小米登录或刷新凭证失效；调用方应停止重试并请求用户重新登录。"""


class PasswordLoginError(Exception):
    """账号密码登录失败；reason 用于配置流程的本地化错误提示。"""

    def __init__(self, reason: str, code: int | None = None) -> None:
        super().__init__(f"账号密码登录失败: {reason}")
        self.reason = reason
        self.code = code


def _strip(text: str) -> str:
    """去掉小米接口的 &&&START&&& 前缀。"""
    text = text.strip()
    if text.startswith("&&&START&&&"):
        text = text[len("&&&START&&&") :]
    return text


def _rand_device_id() -> str:
    return binascii.hexlify(os.urandom(8)).decode().upper()


class QRLogin:
    """扫码登录：申请并下载官方二维码 PNG + 长轮询等待扫码确认。"""

    def __init__(self, session: aiohttp.ClientSession, sid: str = "micoapi") -> None:
        self._session = session
        self._sid = sid
        self.qr_url: str = ""
        self.login_url: str = ""
        self.poll_url: str = ""
        self.qr_bytes: bytes = b""

    async def request(self) -> dict:
        url = (
            f"{_b('account')}/longPolling/loginUrl?sid={self._sid}"
            "&_locale=zh_CN&_json=true"
        )
        async with asyncio.timeout(15):
            async with self._session.get(url, headers={"User-Agent": UA}) as resp:
                text = await resp.text()
        try:
            data = json.loads(_strip(text))
        except ValueError:
            raise RuntimeError("申请二维码失败：响应无法解析") from None
        if not isinstance(data, dict) or data.get("code") != 0 or not data.get("qr"):
            raise RuntimeError("申请二维码失败")
        self.qr_url = data["qr"]
        self.login_url = data.get("loginUrl", "")
        self.poll_url = data.get("lp", "")
        if not self.poll_url:
            raise RuntimeError("申请二维码失败：未返回状态轮询地址")

        # 小米的 qr 字段是「官方二维码图片」的地址，直接 GET 就得到 PNG，
        # 不能再把这个地址交给 qrcode 二次编码（那样扫出来只是图片链接）。
        async with asyncio.timeout(15):
            async with self._session.get(
                self.qr_url, headers={"User-Agent": UA}
            ) as img:
                png = await img.read()
                ctype = img.headers.get("Content-Type", "")
                status = img.status
        if status != 200 or not ctype.lower().startswith("image/"):
            raise RuntimeError(f"下载二维码图片失败: HTTP {status}")
        if not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("下载二维码图片失败：返回内容不是 PNG")
        self.qr_bytes = png
        return data

    async def wait(self, timeout: float = 180.0) -> dict:
        """长轮询直到扫码完成，返回含 passToken/userId/ssecurity 的字典。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            left = max(5.0, min(120.0, deadline - time.time()))
            try:
                async with asyncio.timeout(left + 5):
                    resp = await self._session.get(
                        self.poll_url, headers={"User-Agent": UA}
                    )
                    data = json.loads(_strip(await resp.text()))
            except (TimeoutError, aiohttp.ClientError, ValueError):
                continue
            # 手机刚扫到码时轮询接口就可能先返回 userId/passToken，但此时
            # 用户还没在手机上点「确认登录」，立刻拿它换 token 会失败。
            # 旧桥接一直以出现 location 作为“已确认、可以换 token”的信号；
            # 这里必须等同一个最终状态，否则会把一次扫码浪费在中间态上。
            if (
                isinstance(data, dict)
                and data.get("location")
                and data.get("passToken")
            ):
                return data
            await asyncio.sleep(1.0)
        raise TimeoutError("二维码超时，请重新生成")


async def password_login(
    session: aiohttp.ClientSession,
    *,
    username: str,
    password: str,
    device_id: str | None = None,
    sid: str = "micoapi",
) -> dict:
    """小米账号（手机号/邮箱/小米 ID）+ 密码登录，返回换取 token 所需凭据。

    协议字段与 MiService 的 MiAccount._serviceLogin / serviceLoginAuth2 一致：
    serviceLogin 取 qs/sid/_sign/callback，再 POST Auth2（user + 大写 MD5 hash）。
    本函数不保存、不打印账号或密码；session 应由调用方用独立的 cookie jar 持有。
    """
    username = username.strip()
    if not username or not password:
        raise PasswordLoginError("missing_credentials")
    device_id = device_id or _rand_device_id()
    headers = {"User-Agent": _LOGIN_UA}
    cookies = f"sdkVersion=3.9; deviceId={device_id}"

    async def call(uri: str, data: dict | None = None) -> dict:
        url = f"{_b('account')}/pass/{uri}"
        try:
            async with asyncio.timeout(20):
                async with session.request(
                    "GET" if data is None else "POST",
                    url,
                    data=data,
                    headers={**headers, "Cookie": cookies},
                ) as resp:
                    raw = await resp.text()
            data = json.loads(_strip(raw))
        except ValueError:
            raise PasswordLoginError("network") from None
        except (TimeoutError, aiohttp.ClientError) as err:
            raise PasswordLoginError("network") from err
        if not isinstance(data, dict):
            raise PasswordLoginError("network")
        return data

    resp = await call(f"serviceLogin?sid={sid}&_json=true")
    if resp.get("code") != 0:
        required = ("qs", "sid", "_sign", "callback")
        if not all(resp.get(key) for key in required):
            raise PasswordLoginError("login_failed", resp.get("code"))
        resp = await call(
            "serviceLoginAuth2",
            {
                "_json": "true",
                "qs": resp["qs"],
                "sid": resp["sid"],
                "_sign": resp["_sign"],
                "callback": resp["callback"],
                "user": username,
                "hash": hashlib.md5(password.encode()).hexdigest().upper(),
            },
        )

    if resp.get("notificationUrl"):
        # 该账号被小米要求短信/邮箱二次验证；当前配置流程不收集验证码。
        raise PasswordLoginError("otp_required", resp.get("code"))
    code = resp.get("code")
    if code != 0:
        if resp.get("captchaUrl"):
            raise PasswordLoginError("captcha_required", code)
        if code == 70022:
            raise PasswordLoginError("rate_limited", code)
        if code in (70016, 70017, 87001):
            raise PasswordLoginError("invalid_auth", code)
        raise PasswordLoginError("login_failed", code)

    missing = [
        key
        for key in ("userId", "passToken", "location", "nonce", "ssecurity")
        if not resp.get(key)
    ]
    if missing:
        raise PasswordLoginError("login_failed", code)
    return {
        "user_id": str(resp["userId"]),
        "pass_token": str(resp["passToken"]),
        "ssecurity": str(resp["ssecurity"]),
        "c_user_id": str(resp.get("cUserId") or ""),
        "device_id": device_id,
    }


async def service_token(
    session: aiohttp.ClientSession,
    *,
    user_id: str,
    pass_token: str,
    device_id: str,
    sid: str = "micoapi",
) -> dict:
    """用 passToken 换 serviceToken（同时得到 ssecurity）。"""
    url = f"{_b('account')}/pass/serviceLogin?sid={sid}&_json=true"
    headers = {
        "User-Agent": _SERVICE_UA,
        "Cookie": (
            f"deviceId={device_id}; sdkVersion=3.9; userId={user_id}; "
            f"passToken={pass_token}"
        ),
    }
    async with asyncio.timeout(20):
        async with session.get(url, headers=headers) as resp:
            text = await resp.text()
    try:
        data = json.loads(_strip(text))
    except ValueError:
        raise RuntimeError("小米登录接口返回了无法解析的响应") from None
    if not isinstance(data, dict):
        raise RuntimeError("小米登录接口返回了无法解析的响应")
    if data.get("code") != 0:
        raise XiaoaiAuthError("小米登录凭证无效，请重新登录")

    location = data.get("location")
    nonce = data.get("nonce")
    ssecurity = data.get("ssecurity")
    if not location or not nonce or not ssecurity:
        raise XiaoaiAuthError("小米登录响应缺少必要凭证，请重新登录")

    nsec = f"nonce={nonce}&{ssecurity}"
    client_sign = quote(base64.b64encode(hashlib.sha1(nsec.encode()).digest()).decode())
    token = await _follow_for_token(session, location, client_sign, headers)
    if not token:
        raise XiaoaiAuthError("小米登录未返回服务令牌，请重新登录")
    return {"service_token": token, "ssecurity": ssecurity, "user_id": user_id}


async def token_from_location(
    session: aiohttp.ClientSession,
    location: str,
    *,
    user_id: str,
    pass_token: str,
    device_id: str,
) -> str | None:
    """直接用扫码最终态里的 location 换第一份 serviceToken。

    旧桥接验证过的路径：手机确认登录后的 location 本身已经带授权信息，
    只需跟随 302 收集 Set-Cookie，不需要再调用 serviceLogin(passToken)。
    这样可以保留一次性扫码得到的 passToken，用于随后换 xiaomiio（米家）token。
    返回 None 时由调用方回退到 serviceLogin(passToken) 路径。
    """
    if not location or not location.startswith("http"):
        return None
    cookie = f"deviceId={device_id}; sdkVersion=3.9; userId={user_id}; passToken={pass_token}"
    hdrs = {"User-Agent": _SERVICE_UA, "Cookie": cookie}
    url = location
    try:
        for _ in range(8):
            async with asyncio.timeout(20):
                async with session.get(url, headers=hdrs, allow_redirects=False) as resp:
                    for raw in resp.headers.getall("Set-Cookie", []):
                        for piece in raw.split(";"):
                            name, _, value = piece.strip().partition("=")
                            if name == "serviceToken" and value:
                                return value
                    if resp.status in (301, 302, 303, 307, 308):
                        nxt = resp.headers.get("Location")
                        if not nxt:
                            return None
                        url = nxt
                        continue
                    return None
    except (TimeoutError, aiohttp.ClientError):
        return None
    return None


async def _follow_for_token(
    session: aiohttp.ClientSession, location: str, client_sign: str, headers: dict
) -> str | None:
    """跟 302 并收集 Set-Cookie 里的 serviceToken。"""
    url = f"{location}&clientSign={client_sign}"
    hdrs = {"User-Agent": UA, "Cookie": headers["Cookie"]}
    for _ in range(6):
        async with session.get(url, headers=hdrs, allow_redirects=False) as resp:
            for raw in resp.headers.getall("Set-Cookie", []):
                for piece in raw.split(";"):
                    name, _, value = piece.strip().partition("=")
                    if name == "serviceToken" and value:
                        return value
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location")
                if not loc:
                    return None
                url = loc
                continue
            return None
    return None


class MiniSession:
    """持有账号凭据、按需刷新 MiNA / MIoT 两种 serviceToken。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        user_id: str,
        pass_token: str,
        device_id: str,
        ssecurity: str,
        mina_token: str,
        mina_saved: float,
        miot_token: str,
        miot_saved: float,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.pass_token = pass_token
        self.device_id = device_id
        self.ssecurity = ssecurity
        self.mina_token = mina_token
        self.mina_saved = mina_saved
        self.miot_token = miot_token
        self.miot_saved = miot_saved
        self._lock = asyncio.Lock()

    def snapshot(self) -> dict:
        return {
            "user_id": self.user_id,
            "pass_token": self.pass_token,
            "device_id": self.device_id,
            "ssecurity": self.ssecurity,
            "mina_token": self.mina_token,
            "mina_saved_at": self.mina_saved,
            "miot_token": self.miot_token,
            "miot_saved_at": self.miot_saved,
        }

    async def ensure(self, sid: str, force: bool = False, max_age: float = 0) -> str:
        async with self._lock:
            current = self.mina_token if sid == "micoapi" else self.miot_token
            saved = self.mina_saved if sid == "micoapi" else self.miot_saved
            # max_age<=0 表示"只要已有 token 就用，不按时间判过期"
            if current and not force and (
                max_age <= 0 or (time.time() - saved) < max_age
            ):
                return current
            data = await service_token(
                self.session,
                user_id=self.user_id,
                pass_token=self.pass_token,
                device_id=self.device_id,
                sid=sid,
            )
            if sid == "micoapi":
                self.mina_token = data["service_token"]
                self.mina_saved = time.time()
            else:
                self.miot_token = data["service_token"]
                self.miot_saved = time.time()
            self.ssecurity = data["ssecurity"] or self.ssecurity
            return data["service_token"]


class MinaClient:
    """小爱（MiNA）云端接口。"""

    def __init__(self, mini: MiniSession) -> None:
        self._mini = mini

    async def _get(
        self,
        url: str,
        params: dict | None = None,
        cookies: dict | None = None,
        form: dict | None = None,
    ) -> tuple[int, str, dict[str, str]]:
        token = await self._mini.ensure("micoapi", max_age=0)
        cookie = {"userId": self._mini.user_id, "serviceToken": token}
        if cookies:
            cookie.update(cookies)
        headers = {
            "User-Agent": UA,
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookie.items()),
        }

        def _request():
            if form is None:
                return self._mini.session.get(url, params=params, headers=headers)
            return self._mini.session.post(url, params=params, data=form, headers=headers)

        async with asyncio.timeout(10):
            async with _request() as resp:
                response_headers = {
                    str(key): str(value) for key, value in resp.headers.items()
                }
                text = await resp.text()
                if resp.status == 401:
                    token = await self._mini.ensure("micoapi", force=True)
                    headers["Cookie"] = (
                        f"userId={self._mini.user_id}; serviceToken={token}"
                        + "".join(f"; {k}={v}" for k, v in (cookies or {}).items())
                    )
                    async with _request() as retry:
                        retry_headers = {
                            str(key): str(value) for key, value in retry.headers.items()
                        }
                        retry_status = retry.status
                        retry_text = await retry.text()
                    if retry_status == 401:
                        raise XiaoaiAuthError("小米接口登录已失效，请重新登录")
                    return retry_status, retry_text, retry_headers
                return resp.status, text, response_headers

    async def device_list(self) -> list:
        """账号下的小爱设备：每项含 deviceID(uuid) / hardware(型号) / name。"""
        status, text, _headers = await self._get(
            f"{_b('mina')}/admin/v2/device_list", params={"master": "0"}
        )
        if status != 200:
            return []
        try:
            payload = json.loads(text)
        except ValueError:
            return []
        return payload.get("data") or []

    async def conversation(
        self, hardware: str, device_uuid: str, limit: int = 3, *, strict: bool = False
    ):
        """读最近的对话记录。hardware 必须是型号（如 L17A），deviceId 必须是音箱 uuid。

        strict=True 时接口/解析失败会抛异常，供启动基线判断"确认读到了历史"，
        避免把失败误当成"没有历史"后开始重放。
        """
        params = {
            "source": "dialogu",
            "hardware": hardware,
            "timestamp": str(int(time.time() * 1000)),
            "limit": str(limit),
        }
        status, text, headers = await self._get(
            f"{_b('profile')}/device_profile/v2/conversation",
            params=params,
            cookies={"deviceId": device_uuid},
        )
        if status != 200:
            if strict:
                # 小爱的对话接口用 X-Rate-Limit-Retry-After-Seconds 下发最短等待秒数，
                # 标准 Retry-After 也要兼容。之前只认后者，导致服务端要求等 1 秒时
                # 我们仍在 0.5 秒后重试，反复撞 429。
                retry_values = [
                    seconds
                    for key, value in headers.items()
                    if key.lower()
                    in ("retry-after", "x-rate-limit-retry-after-seconds")
                    and (seconds := _retry_after_seconds(value)) is not None
                ]
                retry_after = max(retry_values, default=None)
                raise ConversationError(
                    "conversation HTTP %s" % status,
                    status=status,
                    retry_after=retry_after,
                )
            return []
        try:
            payload = json.loads(text)
        except ValueError as err:
            if strict:
                raise ConversationError("conversation invalid JSON") from err
            return []
        if not isinstance(payload, dict) or payload.get("code") != 0:
            if strict:
                raise ConversationError("conversation rejected")
            return []
        inner = payload.get("data")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError as err:
                if strict:
                    raise ConversationError("conversation invalid inner JSON") from err
                return []
        records = (inner or {}).get("records") or []
        if not isinstance(records, list):
            if strict:
                raise ConversationError("conversation records is not a list")
            return []
        return ConversationRecords(records, rate_remaining=_rate_remaining(headers))

    async def ubus(self, device_uuid: str, method: str, path: str, message: dict):
        params = {
            "deviceId": device_uuid,
            "method": method,
            "path": path,
            "requestId": "app_ios_" + binascii.hexlify(os.urandom(15)).decode(),
        }
        status, text, _headers = await self._get(
            f"{_b('mina')}/remote/ubus",
            params=params,
            cookies={"deviceId": device_uuid},
            # 实测：ubus 的 message 必须作为表单字段 POST，GET 会 HTTP 400。
            form={"message": json.dumps(message, ensure_ascii=False, separators=(",", ":"))},
        )
        if status != 200:
            return {"code": -1, "message": f"HTTP {status}"}
        try:
            data = json.loads(text)
        except ValueError:
            return {"code": -1, "message": "响应解析失败"}
        if not isinstance(data, dict):
            return {"code": -1, "message": "响应格式错误"}
        inner = data.get("data")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError:
                return {"code": -1, "message": "设备响应格式错误"}
        if not isinstance(inner, dict):
            inner = {}
        data["data"] = inner
        return data

    async def play_status(self, device_uuid: str) -> dict | None:
        """静默读取播放状态：{"status": 1 播放中 / 3 空闲, "volume": n}。"""
        data = await self.ubus(
            device_uuid, "player_get_play_status", "mediaplayer", {}
        )
        info = (data.get("data") or {}).get("info")
        if isinstance(info, str):
            try:
                return json.loads(info)
            except ValueError:
                return None
        if isinstance(info, dict):
            return info
        return None

    async def stop(self, device_uuid: str) -> bool:
        data = await self.ubus(
            device_uuid,
            "player_play_operation",
            "mediaplayer",
            {"action": "stop", "media": "app_ios"},
        )
        return (data.get("data") or {}).get("code") == 0

    async def speak(self, device_uuid: str, text: str) -> dict:
        """老固件走 ubus 的 TTS（Sound Pro 用 MIoT，这里是兜底）。"""
        return await self.ubus(device_uuid, "text_to_speech", "mibrain", {"text": text})


class MiotClient:
    """MIoT（米家）云端接口，负责 Play Text 等动作。"""

    def __init__(self, mini: MiniSession) -> None:
        self._mini = mini

    async def request(self, path: str, data: dict) -> dict:
        token = await self._mini.ensure("xiaomiio", max_age=0)
        url = f"{_b('miot')}{path}"
        params = {"data": json.dumps(data, separators=(",", ":"))}
        nonce = sg.gen_nonce()
        signed = sg.signed_nonce(self._mini.ssecurity, nonce)
        body = sg.generate_enc_params(
            url, "POST", signed, nonce, params, self._mini.ssecurity
        )
        headers = {
            "User-Agent": UA,
            "Accept-Encoding": "identity",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
            "content-type": "application/x-www-form-urlencoded",
            "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            "Cookie": (
                f"userId={self._mini.user_id}; serviceToken={token}; "
                f"yetAnotherServiceToken={token}; locale=zh_CN; timezone=GMT+08:00; "
                "is_daylight=0; dst_offset=0; channel=MI_APP_STORE"
            ),
        }
        async with asyncio.timeout(10):
            async with self._mini.session.post(
                url, data=body, headers=headers
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    await self._mini.ensure("xiaomiio", force=True)
                    return {"code": resp.status, "message": "token 失效"}
        try:
            plain = sg.response_decrypt(signed, text)
            return json.loads(plain)
        except (ValueError, binascii.Error):
            # 有些反向代理/中转会直接返回明文 JSON，容错一次
            try:
                return json.loads(text)
            except ValueError:
                return {"code": -1, "message": "响应解析失败"}

    async def play_text(
        self, did: str, text: str, *, siid: int = 7, aiid: int = 3
    ) -> dict:
        """让设备念出文字；siid/aiid 由调用方按硬件型号选取，默认兼容 Sound Pro。"""
        return await self.request(
            "/miotspec/action",
            {"params": {"did": did, "siid": siid, "aiid": aiid, "in": [text]}},
        )

    async def device_list(self) -> list:
        data = await self.request(
            "/home/device_list",
            {"getVirtualModel": False, "getHuamiDevices": 0},
        )
        return ((data.get("result") or {}).get("list")) or []
