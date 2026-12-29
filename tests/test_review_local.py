"""Local, dependency-light checks for the review fixes.

These tests use small stubs because Home Assistant/voluptuous are not installed
in this review sandbox. They exercise the real xiaoai_voice source files.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMP = ROOT / "custom_components" / "xiaoai_voice"


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- stubs
class _FakeCookieJar:
    pass


class FakeSession:
    def __init__(self, hass, kwargs=None):
        self.hass = hass
        self.kwargs = dict(kwargs or {})
        self.cookie_jar = self.kwargs.get("cookie_jar") or _FakeCookieJar()
        self.closed = False
        self.detach_calls = 0

    def detach(self):
        self.detach_calls += 1
        self.closed = True


class SessionFactory:
    def __init__(self):
        self.sessions = []
        self.calls = []

    def __call__(self, hass, **kwargs):
        self.calls.append(kwargs)
        session = FakeSession(hass, kwargs)
        self.sessions.append(session)
        return session


SESSION_FACTORY = SessionFactory()


def install_stubs():
    # ---- homeassistant + voluptuous stubs (only for this local sandbox)
    ha = types.ModuleType("homeassistant")
    ha.__path__ = []
    sys.modules["homeassistant"] = ha

    class ConfigEntry:
        pass

    class HomeAssistant:
        pass

    class ConfigEntryAuthFailed(Exception):
        pass

    class ConfigEntryNotReady(Exception):
        pass

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

        def __init__(self):
            self.hass = None
            self.context = {}
            self.flow_id = ""
            self.unique_id = ""

        def _async_current_entries(self):
            return []

        def _get_reauth_entry(self):
            return self.hass.config_entries.async_get_entry(self.context["entry_id"])

        async def async_set_unique_id(self, unique_id):
            self.unique_id = unique_id

        def _abort_if_unique_id_configured(self):
            return None

        def async_show_menu(self, step_id, menu_options, description_placeholders=None):
            return {
                "type": "menu",
                "step_id": step_id,
                "menu_options": menu_options,
                "description_placeholders": description_placeholders,
            }

        def async_show_form(self, **kwargs):
            return {"type": "form", **kwargs}

        def async_show_progress(self, **kwargs):
            return {"type": "progress", **kwargs}

        def async_show_progress_done(self, next_step_id):
            return {"type": "progress_done", "next_step_id": next_step_id}

        def async_create_entry(self, *, title, data, options=None):
            return {"type": "create_entry", "title": title, "data": data, "options": options}

        def async_abort(self, reason):
            return {"type": "abort", "reason": reason}

    class OptionsFlow:
        def __init__(self, config_entry=None):
            self._entry = config_entry

    class _ConfigEntries:
        pass

    ce = types.ModuleType("homeassistant.config_entries")
    ce.ConfigEntry = ConfigEntry
    ce.ConfigFlow = ConfigFlow
    ce.OptionsFlow = OptionsFlow
    sys.modules["homeassistant.config_entries"] = ce

    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = HomeAssistant
    core.callback = lambda func: func
    sys.modules["homeassistant.core"] = core

    exc = types.ModuleType("homeassistant.exceptions")
    exc.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exc.ConfigEntryNotReady = ConfigEntryNotReady
    sys.modules["homeassistant.exceptions"] = exc

    def_ = types.ModuleType("homeassistant.data_entry_flow")
    def_.FlowResult = dict
    sys.modules["homeassistant.data_entry_flow"] = def_

    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    sys.modules["homeassistant.helpers"] = helpers

    aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aio.async_create_clientsession = SESSION_FACTORY
    sys.modules["homeassistant.helpers.aiohttp_client"] = aio

    net = types.ModuleType("homeassistant.helpers.network")

    class NoURLAvailableError(Exception):
        pass

    def get_url(hass, **kwargs):
        return "http://ha.local:8123"

    net.NoURLAvailableError = NoURLAvailableError
    net.get_url = get_url
    sys.modules["homeassistant.helpers.network"] = net

    sel = types.ModuleType("homeassistant.helpers.selector")

    class _Dummy:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    class SelectOptionDict(dict):
        pass

    class SelectSelectorMode:
        LIST = "list"
        DROPDOWN = "dropdown"

    class TextSelectorType:
        TEXT = "text"
        PASSWORD = "password"

    sel.SelectOptionDict = SelectOptionDict
    sel.SelectSelector = _Dummy
    sel.SelectSelectorConfig = _Dummy
    sel.SelectSelectorMode = SelectSelectorMode
    sel.TextSelector = _Dummy
    sel.TextSelectorConfig = _Dummy
    sel.TextSelectorType = TextSelectorType
    sys.modules["homeassistant.helpers.selector"] = sel

    components = types.ModuleType("homeassistant.components")
    components.__path__ = []
    sys.modules["homeassistant.components"] = components
    http = types.ModuleType("homeassistant.components.http")

    class HomeAssistantView:
        requires_auth = False
        url = ""
        name = ""

    http.HomeAssistantView = HomeAssistantView
    sys.modules["homeassistant.components.http"] = http
    auth = types.ModuleType("homeassistant.components.http.auth")
    auth.calls = []

    def async_sign_path(hass, path, expiration):
        auth.calls.append((hass, path, expiration))
        return f"{path}?authSig=test"

    auth.async_sign_path = async_sign_path
    sys.modules["homeassistant.components.http.auth"] = auth

    vol = types.ModuleType("voluptuous")

    class Schema:
        def __init__(self, schema):
            self.schema = schema

    def Required(key, **kwargs):
        return ("required", key, kwargs)

    def Optional(key, **kwargs):
        return ("optional", key, kwargs)

    vol.Schema = Schema
    vol.Required = Required
    vol.Optional = Optional
    sys.modules["voluptuous"] = vol


install_stubs()

# ---- load the real xiaoai_voice modules through an isolated package name
pkg = types.ModuleType("xi_test")
pkg.__path__ = [str(COMP)]
sys.modules["xi_test"] = pkg

api = importlib.import_module("xi_test.xiaomi.api")
qr = importlib.import_module("xi_test.qr")


class FakeEngine:
    def __init__(self, hass, **kwargs):
        self.hass = hass
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.reauth_callback = kwargs.get("reauth_callback")
        self.stop_calls = 0

    async def async_start(self):
        self.started = True

    async def async_stop(self):
        self.stopped = True
        self.stop_calls += 1


async def _noop(*args, **kwargs):
    return None


engine_mod = types.ModuleType("xi_test.engine")
engine_mod.VoiceEngine = FakeEngine
sys.modules["xi_test.engine"] = engine_mod
ctrl_mod = types.ModuleType("xi_test.control_logic")
ctrl_mod.async_handle_entry_update = _noop
sys.modules["xi_test.control_logic"] = ctrl_mod
legacy_mod = types.ModuleType("xi_test.legacy_entities")
legacy_mod.async_remove_legacy_entities = lambda hass, entry: 0
sys.modules["xi_test.legacy_entities"] = legacy_mod
panel_mod = types.ModuleType("xi_test.panel")
panel_mod.async_register_websocket = lambda hass: None
panel_mod.async_register_frontend = _noop
sys.modules["xi_test.panel"] = panel_mod
services_mod = types.ModuleType("xi_test.services")
services_mod.async_register = _noop
sys.modules["xi_test.services"] = services_mod

spec = importlib.util.spec_from_file_location(
    "xi_test",
    COMP / "__init__.py",
    submodule_search_locations=[str(COMP)],
)
init_mod = importlib.util.module_from_spec(spec)
sys.modules["xi_test"] = init_mod
spec.loader.exec_module(init_mod)

config_flow = importlib.import_module("xi_test.config_flow")


# --------------------------------------------------------------------------- fakes
class FakeEntry:
    def __init__(self, entry_id="entry-1", unique_id="u1"):
        from importlib import import_module

        const = import_module("xi_test.const")
        self.entry_id = entry_id
        self.unique_id = unique_id
        self.users = {}
        self.data = {
            const.CONF_USER_ID: "u1",
            const.CONF_PASS_TOKEN: "pass-old",
            const.CONF_DEVICE_ID: "dev-1",
            const.CONF_SSECURITY: "sec",
            const.CONF_MINA_TOKEN: "mina-old",
            const.CONF_MINA_SAVED: 1.0,
            const.CONF_MIOT_TOKEN: "miot-old",
            const.CONF_MIOT_SAVED: 2.0,
            const.CONF_SPEAKERS: [
                {"uuid": "spk-1", "hw": "L17A", "name": "Test", "miot": "123"}
            ],
        }
        self.options = {
            const.CONF_MODE: "select",
            const.CONF_INTERVAL: 0.1,
            const.CONF_REPLY_DID: "spk-1",
            const.CONF_RECEIVE_UUIDS: ["spk-1"],
        }
        self.update_listeners = []
        self.unload_callbacks = []
        self.reauth_started = 0
        self.updated = []

    def async_on_unload(self, callback):
        self.unload_callbacks.append(callback)
        return lambda: None

    def add_update_listener(self, callback):
        self.update_listeners.append(callback)
        return lambda: None

    def async_start_reauth(self, hass):
        self.reauth_started += 1


class FakeConfigEntries:
    def __init__(self, entry=None):
        self.entry = entry
        self.updates = []
        self.reloads = []
        self.unload_calls = 0
        self.forward_calls = 0
        self.forward_error = None

    def async_get_entry(self, entry_id):
        if self.entry is not None and self.entry.entry_id == entry_id:
            return self.entry
        return None

    def async_update_entry(self, entry, **kwargs):
        self.updates.append((entry, dict(kwargs)))
        for key, value in kwargs.items():
            setattr(entry, key, value)
        return True

    def async_schedule_reload(self, entry_id):
        self.reloads.append(entry_id)

    async def async_unload_platforms(self, entry, platforms):
        self.unload_calls += 1
        return True

    async def async_forward_entry_setups(self, entry, platforms):
        self.forward_calls += 1
        if self.forward_error is not None:
            raise self.forward_error


class FakeHass:
    def __init__(self, entry=None):
        self.data = {}
        self.config_entries = FakeConfigEntries(entry)
        self.config = types.SimpleNamespace(
            internal_url="http://ha.local:8123", external_url=""
        )
        self.views = []
        self.http = types.SimpleNamespace(register_view=self.views.append)


class FakeMiniBase:
    raise_on_ensure = None
    devices_error = None
    devices = [
        {"deviceID": "spk-1", "hardware": "L17A", "name": "Test", "miotDID": "123"}
    ]

    def __init__(self, session, **kwargs):
        self.session = session
        self.kwargs = kwargs
        self.mina_token = kwargs.get("mina_token", "")
        self.mina_saved = kwargs.get("mina_saved", 0)
        self.miot_token = kwargs.get("miot_token", "")
        self.miot_saved = kwargs.get("miot_saved", 0)
        self.ssecurity = kwargs.get("ssecurity", "")
        self.ensure_calls = []

    async def ensure(self, sid, force=False, max_age=0):
        self.ensure_calls.append((sid, force, max_age))
        if self.raise_on_ensure is not None:
            raise self.raise_on_ensure
        return "tok"

    def snapshot(self):
        return {
            "pass_token": self.kwargs.get("pass_token", ""),
            "ssecurity": self.ssecurity,
            "mina_token": self.mina_token,
            "mina_saved_at": self.mina_saved,
            "miot_token": self.miot_token,
            "miot_saved_at": self.miot_saved,
        }


class FakeMina:
    def __init__(self, mini):
        self.mini = mini

    async def device_list(self):
        if self.mini.devices_error is not None:
            raise self.mini.devices_error
        return self.mini.devices


class FakeMiot:
    def __init__(self, mini):
        self.mini = mini


@pytest.fixture
def api_fakes(monkeypatch):
    monkeypatch.setattr(api, "MiniSession", FakeMiniBase)
    monkeypatch.setattr(api, "MinaClient", FakeMina)
    monkeypatch.setattr(api, "MiotClient", FakeMiot)
    return api


# --------------------------------------------------------------------------- API tests
class FakeResponse:
    def __init__(self, text="", status=200, headers=None):
        self._text = text
        self.status = status
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def text(self):
        return self._text

    async def read(self):
        return self._text.encode()


class SequenceSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, *args, **kwargs):
        self.calls.append(("GET", args, kwargs))
        return self.responses.pop(0)

    def post(self, *args, **kwargs):
        self.calls.append(("POST", args, kwargs))
        return self.responses.pop(0)


def test_service_token_rejects_invalid_credentials_without_body_leak():
    session = SequenceSession(
        [FakeResponse('{"code":70016,"desc":"SECRET_DESC","location":"http://x"}')]
    )
    with pytest.raises(api.XiaoaiAuthError) as excinfo:
        run(
            api.service_token(
                session, user_id="u", pass_token="p", device_id="d"
            )
        )
    assert "SECRET_DESC" not in str(excinfo.value)
    assert "重新登录" in str(excinfo.value)


def test_qr_request_malformed_response_does_not_echo_body():
    session = SequenceSession([FakeResponse("SECRET_BODY")])
    with pytest.raises(RuntimeError) as excinfo:
        run(api.QRLogin(session).request())
    assert "SECRET_BODY" not in str(excinfo.value)


def test_mina_get_second_401_raises_auth_error():
    mini = types.SimpleNamespace(
        ensure=lambda sid, force=False, max_age=0: _async_return("tok"),
        user_id="u1",
        session=SequenceSession([FakeResponse("SECRET_BODY", 401), FakeResponse("SECRET_BODY", 401)]),
    )
    client = api.MinaClient(mini)
    with pytest.raises(api.XiaoaiAuthError):
        run(client._get("http://mina.example/test"))
    assert len(mini.session.calls) == 2


def test_miot_refresh_failure_propagates_auth_error():
    calls = {"n": 0}

    async def ensure(sid, force=False, max_age=0):
        calls["n"] += 1
        if force:
            raise api.XiaoaiAuthError("小米登录凭证无效，请重新登录")
        return "tok"

    mini = types.SimpleNamespace(
        ensure=ensure,
        session=SequenceSession([FakeResponse("SECRET_BODY", 401)]),
        ssecurity=base64.b64encode(b"0123456789abcdef").decode(),
        user_id="u1",
    )
    client = api.MiotClient(mini)
    with pytest.raises(api.XiaoaiAuthError):
        run(client.request("/miotspec/action", {"x": 1}))
    assert calls["n"] == 2


def test_speaker_miot_auth_error_is_not_hidden_by_tts_fallback():
    speaker_module = importlib.import_module("xi_test.speaker")

    class AuthMiot:
        async def play_text(self, *args, **kwargs):
            raise api.XiaoaiAuthError("小米登录凭证无效，请重新登录")

    class MinaFallback:
        def __init__(self):
            self.speak_calls = 0

        async def speak(self, *args, **kwargs):
            self.speak_calls += 1
            return {"data": {"code": 0}}

    async def scenario():
        mina = MinaFallback()
        speaker = speaker_module.Speaker(types.SimpleNamespace(), mina, AuthMiot())
        preempt = asyncio.get_running_loop().create_future()
        preempt.set_result(None)
        with pytest.raises(api.XiaoaiAuthError):
            await speaker.say(
                {"miot": "did", "hw": "L05C", "uuid": "uuid", "name": "test"},
                "回复",
                preempt=preempt,
            )
        assert mina.speak_calls == 0

    run(scenario())


def test_speaker_ubus_auth_error_propagates():
    speaker_module = importlib.import_module("xi_test.speaker")

    class RejectedMiot:
        async def play_text(self, *args, **kwargs):
            return {"code": 1, "result": {"code": 1}}

    class AuthMina:
        def __init__(self):
            self.speak_calls = 0

        async def speak(self, *args, **kwargs):
            self.speak_calls += 1
            raise api.XiaoaiAuthError("小米登录凭证无效，请重新登录")

    async def scenario():
        mina = AuthMina()
        speaker = speaker_module.Speaker(types.SimpleNamespace(), mina, RejectedMiot())
        preempt = asyncio.get_running_loop().create_future()
        preempt.set_result(None)
        with pytest.raises(api.XiaoaiAuthError):
            await speaker.say(
                {"miot": "did", "hw": "L05C", "uuid": "uuid", "name": "test"},
                "回复",
                preempt=preempt,
            )
        assert mina.speak_calls == 1

    run(scenario())


def test_engine_say_stops_polling_for_auth_failure():
    core = sys.modules["homeassistant.core"]
    if not hasattr(core, "Context"):
        core.Context = type("Context", (), {})
    helpers = sys.modules["homeassistant.helpers"]
    if not hasattr(helpers, "entity_registry"):
        helpers.entity_registry = types.ModuleType("homeassistant.helpers.entity_registry")
    name = "xi_test.real_engine"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, COMP / "engine.py")
        real_engine = importlib.util.module_from_spec(spec)
        sys.modules[name] = real_engine
        spec.loader.exec_module(real_engine)
    real_engine = sys.modules[name]

    class AuthSpeaker:
        async def say(self, *args, **kwargs):
            raise api.XiaoaiAuthError("小米登录凭证无效，请重新登录")

    stopped = []
    fake = types.SimpleNamespace(
        speaker=AuthSpeaker(),
        counters={"spoke": 0},
        notify=lambda: None,
        _stop_for_auth_failure=lambda err: stopped.append(err),
    )
    run(real_engine.VoiceEngine._say(fake, {"name": "test"}, "回复"))
    assert len(stopped) == 1
    assert fake.counters["spoke"] == 0


async def _async_return(value):
    return value


# --------------------------------------------------------------------------- QR tests
def test_qr_view_serves_memory_only_and_is_not_found_after_clear():
    qr.clear_flow_qr("flow-qr")
    qr.remember_flow_qr("flow-qr", b"\x89PNG\r\n\x1a\nrest")
    view = qr.XiaoaiQrView()
    response = run(view.get(None, "flow-qr"))
    assert response.status == 200
    assert response.body == b"\x89PNG\r\n\x1a\nrest"
    assert response.content_type == "image/png"
    assert response.headers.get("Cache-Control") == "no-store"
    qr.clear_flow_qr("flow-qr")
    missing = run(view.get(None, "flow-qr"))
    assert missing.status == 404


def test_qr_view_is_registered_once_and_signed_url_is_used():
    hass = FakeHass()
    hass.data = {}
    qr.async_ensure_qr_view(hass)
    qr.async_ensure_qr_view(hass)
    assert len(hass.views) == 1
    assert isinstance(hass.views[0], qr.XiaoaiQrView)
    path = qr.async_signed_qr_url(hass, "flow-1")
    assert path == "/api/xiaoai_voice/qr/flow-1?authSig=test"


# --------------------------------------------------------------------------- config flow tests
def test_config_flow_sessions_are_per_flow_and_detach():
    hass = FakeHass()

    async def scenario():
        flow1 = config_flow.XiaoaiVoiceConfigFlow()
        flow2 = config_flow.XiaoaiVoiceConfigFlow()
        flow1.hass = flow2.hass = hass
        flow1.flow_id = "flow-1"
        flow2.flow_id = "flow-2"
        s1 = flow1._ensure_session()
        s2 = flow2._ensure_session()
        assert s1 is not s2
        assert s1.cookie_jar is not s2.cookie_jar
        assert "cookie_jar" in s1.kwargs and "cookie_jar" in s2.kwargs
        flow1._detach_session()
        assert s1.closed and s1.detach_calls == 1
        assert flow1._session is None
        assert not s2.closed
        flow2._detach_session()
        assert s2.closed

    run(scenario())


def test_publish_qr_is_memory_signed_and_does_not_write_files():
    hass = FakeHass()
    flow = config_flow.XiaoaiVoiceConfigFlow()
    flow.hass = hass
    flow.flow_id = "flow-pub"
    flow._qr_md = ""
    run(flow._publish_qr(b"\x89PNG\r\n\x1a\nhello"))
    assert "http://ha.local:8123/api/xiaoai_voice/qr/flow-pub?authSig=test" in flow._qr_md
    assert qr._PENDING_FLOW_QR["flow-pub"] == b"\x89PNG\r\n\x1a\nhello"
    qr.clear_flow_qr("flow-pub")
    assert not (COMP / "www").exists()
    assert "www" not in (COMP / "config_flow.py").read_text(encoding="utf-8")


def test_reauth_flow_opens_menu_for_existing_entry():
    entry = FakeEntry()
    hass = FakeHass(entry)
    flow = config_flow.XiaoaiVoiceConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id}
    result = run(flow.async_step_reauth({}))
    assert result["type"] == "menu"
    assert result["step_id"] == "reauth_confirm"
    assert result["menu_options"] == ["qr", "password"]
    assert flow._reauth_entry is entry


def test_reauth_finish_updates_existing_entry_and_reloads(api_fakes):
    entry = FakeEntry(unique_id="u1")
    hass = FakeHass(entry)
    flow = config_flow.XiaoaiVoiceConfigFlow()
    flow.hass = hass
    flow.flow_id = "flow-reauth"
    flow._reauth_entry = entry
    flow._who = {
        "user_id": "u1",
        "pass_token": "pass-new",
        "device_id": "dev-2",
        "ssecurity": "sec-new",
        "service_token": "mina-new",
    }
    result = run(flow.async_step_finish())
    assert result == {"type": "abort", "reason": "reauth_successful"}
    assert entry.data["pass_token"] == "pass-new"
    assert entry.data["device_id"] == "dev-2"
    assert entry.data["user_id"] == "u1"
    assert len(hass.config_entries.updates) == 1
    assert hass.config_entries.reloads == [entry.entry_id]
    assert flow._session is None
    assert not any(s.closed is False for s in SESSION_FACTORY.sessions[-1:])


def test_reauth_finish_rejects_different_account_without_update(api_fakes):
    entry = FakeEntry(unique_id="other-account")
    hass = FakeHass(entry)
    flow = config_flow.XiaoaiVoiceConfigFlow()
    flow.hass = hass
    flow.flow_id = "flow-mismatch"
    flow._reauth_entry = entry
    flow._who = {
        "user_id": "u1",
        "pass_token": "pass-new",
        "device_id": "dev-2",
        "ssecurity": "sec-new",
        "service_token": "mina-new",
    }
    result = run(flow.async_step_finish())
    assert result == {"type": "abort", "reason": "reauth_account_mismatch"}
    assert hass.config_entries.updates == []
    assert entry.data["pass_token"] == "pass-old"


def test_reauth_finish_rejects_legacy_entry_without_unique_id(api_fakes):
    entry = FakeEntry(unique_id=None)
    entry.data["user_id"] = "other-account"
    hass = FakeHass(entry)
    flow = config_flow.XiaoaiVoiceConfigFlow()
    flow.hass = hass
    flow.flow_id = "flow-mismatch-legacy"
    flow._reauth_entry = entry
    flow._who = {
        "user_id": "u1",
        "pass_token": "pass-new",
        "device_id": "dev-2",
        "ssecurity": "sec-new",
        "service_token": "mina-new",
    }
    result = run(flow.async_step_finish())
    assert result == {"type": "abort", "reason": "reauth_account_mismatch"}
    assert hass.config_entries.updates == []
    assert entry.data["pass_token"] == "pass-old"


def test_reauth_finish_updates_legacy_entry_without_unique_id(api_fakes):
    entry = FakeEntry(unique_id=None)
    hass = FakeHass(entry)
    flow = config_flow.XiaoaiVoiceConfigFlow()
    flow.hass = hass
    flow.flow_id = "flow-reauth-legacy"
    flow._reauth_entry = entry
    flow._who = {
        "user_id": "u1",
        "pass_token": "pass-new",
        "device_id": "dev-2",
        "ssecurity": "sec-new",
        "service_token": "mina-new",
    }
    result = run(flow.async_step_finish())
    assert result == {"type": "abort", "reason": "reauth_successful"}
    assert entry.data["pass_token"] == "pass-new"
    assert len(hass.config_entries.updates) == 1
    assert hass.config_entries.reloads == [entry.entry_id]


def test_config_flow_no_shared_session_or_file_qr_code():
    source = (COMP / "config_flow.py").read_text(encoding="utf-8")
    assert "async_get_clientsession" not in source
    assert "aiohttp.ClientSession(" not in source
    assert "async_create_clientsession(" in source
    assert "_write_qr" not in source
    assert "os.makedirs" not in source


# --------------------------------------------------------------------------- setup/unload tests
def test_setup_uses_own_session_and_unload_detaches(api_fakes):
    entry = FakeEntry()
    hass = FakeHass(entry)
    before = len(SESSION_FACTORY.sessions)
    assert run(init_mod.async_setup_entry(hass, entry)) is True
    assert len(SESSION_FACTORY.sessions) == before + 1
    runtime = hass.data[init_mod.DOMAIN][entry.entry_id]
    session = runtime.mini.session
    assert session is SESSION_FACTORY.sessions[-1]
    assert session.cookie_jar is not SESSION_FACTORY.sessions[-2].cookie_jar
    assert runtime.engine.started
    assert hass.config_entries.forward_calls == 1
    assert run(init_mod.async_unload_entry(hass, entry)) is True
    assert session.closed and session.detach_calls == 1
    assert entry.entry_id not in hass.data[init_mod.DOMAIN]
    assert runtime.engine.stopped


def test_setup_failure_on_auth_detaches_session(api_fakes, monkeypatch):
    entry = FakeEntry()
    hass = FakeHass(entry)
    monkeypatch.setattr(api_fakes, "MiniSession", type(
        "AuthFailMini", (FakeMiniBase,), {"raise_on_ensure": api.XiaoaiAuthError("x")}
    ))
    before = len(SESSION_FACTORY.sessions)
    with pytest.raises(Exception) as excinfo:
        run(init_mod.async_setup_entry(hass, entry))
    assert "重新登录" in str(excinfo.value)
    session = SESSION_FACTORY.sessions[-1]
    assert len(SESSION_FACTORY.sessions) == before + 1
    assert session.closed and session.detach_calls == 1
    assert entry.entry_id not in hass.data.get(init_mod.DOMAIN, {})


def test_setup_failure_on_generic_error_detaches_session(api_fakes, monkeypatch):
    entry = FakeEntry()
    hass = FakeHass(entry)
    monkeypatch.setattr(api_fakes, "MinaClient", type(
        "FailMina", (FakeMina,), {"device_list": lambda self: _raise_runtime()}
    ))
    before = len(SESSION_FACTORY.sessions)
    with pytest.raises(Exception):
        run(init_mod.async_setup_entry(hass, entry))
    session = SESSION_FACTORY.sessions[-1]
    assert len(SESSION_FACTORY.sessions) == before + 1
    assert session.closed and session.detach_calls == 1


def test_setup_cancelled_detaches_session(api_fakes, monkeypatch):
    entry = FakeEntry()
    hass = FakeHass(entry)

    async def _cancel(self):
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        api_fakes,
        "MinaClient",
        type("CancelMina", (FakeMina,), {"device_list": _cancel}),
    )
    before = len(SESSION_FACTORY.sessions)
    with pytest.raises(asyncio.CancelledError):
        run(init_mod.async_setup_entry(hass, entry))
    assert len(SESSION_FACTORY.sessions) == before + 1
    session = SESSION_FACTORY.sessions[-1]
    assert session.closed and session.detach_calls == 1
    assert entry.entry_id not in hass.data.get(init_mod.DOMAIN, {})


def test_setup_failure_after_platforms_rolls_back_and_detaches(api_fakes):
    entry = FakeEntry()
    hass = FakeHass(entry)
    hass.config_entries.forward_error = RuntimeError("platform boom")
    before = len(SESSION_FACTORY.sessions)
    with pytest.raises(RuntimeError):
        run(init_mod.async_setup_entry(hass, entry))
    assert hass.config_entries.unload_calls == 1
    assert len(SESSION_FACTORY.sessions) == before + 1
    assert SESSION_FACTORY.sessions[-1].closed
    assert entry.entry_id not in hass.data.get(init_mod.DOMAIN, {})


async def _raise_runtime():
    raise RuntimeError("network boom")


def test_duplicate_setup_closes_old_session(api_fakes):
    entry = FakeEntry()
    hass = FakeHass(entry)
    assert run(init_mod.async_setup_entry(hass, entry)) is True
    first = hass.data[init_mod.DOMAIN][entry.entry_id]
    old_session = first.mini.session
    assert run(init_mod.async_setup_entry(hass, entry)) is True
    second = hass.data[init_mod.DOMAIN][entry.entry_id]
    assert second is not first
    assert old_session.closed
    assert second.mini.session is not old_session
    assert first.engine.stopped
    assert not second.engine.stopped


def test_setup_does_not_touch_auto_dashboard():
    init_source = (COMP / "__init__.py").read_text(encoding="utf-8")
    assert "auto_dashboard" not in init_source
    assert "retire_legacy_dashboard" not in init_source
    assert not (COMP / "auto_dashboard.py").exists()
