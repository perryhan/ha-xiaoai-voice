const WS_INFO = "xiaoai_voice/panel_info";
const WS_SAVE = "xiaoai_voice/panel_save";
const WS_TEST = "xiaoai_voice/test_speaker";
const OPEN_KEY = "xiaoai_voice_panel_open_v1";
const SECTION_KEYS = ["route", "mode", "test"];
const HW_LABELS = {
  L17A: "Xiaomi Sound Pro",
  L05C: "小爱音箱 Play 增强版",
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function draftFrom(entry) {
  const firstOnline = (entry.speakers || []).find((item) => item.online);
  const reply = (entry.speakers || []).find(
    (item) => item.uuid === entry.reply_uuid,
  );
  return {
    entry_id: entry.entry_id,
    mode: entry.mode,
    receive: (entry.receive_uuids || []).filter((uuid) =>
      (entry.speakers || []).some((item) => item.uuid === uuid && item.online),
    ),
    reply:
      (reply && reply.online ? reply.uuid : "") ||
      (firstOnline ? firstOnline.uuid : ""),
  };
}

function friendlyError(err) {
  if (err && typeof err === "object") {
    if (typeof err.message === "string" && err.message) return err.message;
  }
  if (typeof err === "string" && err) return err;
  return "操作失败，请稍后重试。";
}

class XiaoaiVoiceCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = null;
    this._hass = null;
    this._connected = false;
    this._started = false;
    this._loading = true;
    this._loadError = "";
    this._data = null;
    this._selectedEntry = "";
    this._draft = null;
    this._dirty = false;
    this._saving = false;
    this._testing = {};
    this._testStatus = {};
    this._notice = null;
    this._ticking = false;
    this._pollTimer = null;
    this._loadSeq = 0;
    this._open = { route: true, mode: true, test: true };
    try {
      const saved = JSON.parse(localStorage.getItem(OPEN_KEY) || "{}");
      for (const key of SECTION_KEYS) {
        if (typeof saved[key] === "boolean") this._open[key] = saved[key];
      }
    } catch (_err) {
      // localStorage 不可用时只保留默认展开状态。
    }
    this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
    this.shadowRoot.addEventListener("change", (event) => this._onChange(event));
  }

  setConfig(config) {
    if (!config || typeof config !== "object" || Array.isArray(config)) {
      throw new Error("小爱语音桥卡片不需要配置项，请使用空配置 {}。");
    }
    this._config = { ...config };
  }

  static getStubConfig() {
    return {};
  }

  static getConfigForm() {
    return { schema: [] };
  }

  getCardSize() {
    return 18;
  }

  getGridOptions() {
    return { columns: 12, rows: "auto", min_columns: 6 };
  }

  set hass(value) {
    this._hass = value;
    if (value && this._connected && !this._started) {
      this._started = true;
      this._load();
    }
  }

  get hass() {
    return this._hass;
  }

  connectedCallback() {
    this._connected = true;
    if (this._hass && !this._started) {
      this._started = true;
      this._load();
    }
    this._pollTimer = setInterval(() => this._tick(), 5000);
  }

  disconnectedCallback() {
    this._connected = false;
    if (this._pollTimer) clearInterval(this._pollTimer);
    this._pollTimer = null;
  }

  _persistOpen() {
    try {
      localStorage.setItem(OPEN_KEY, JSON.stringify(this._open));
    } catch (_err) {
      // 忽略浏览器存储限制。
    }
  }

  _isTesting() {
    return Object.values(this._testing).some(Boolean);
  }

  _currentEntry() {
    if (!this._data || !Array.isArray(this._data.entries)) return null;
    return (
      this._data.entries.find((item) => item.entry_id === this._selectedEntry) ||
      this._data.entries[0] ||
      null
    );
  }

  _applySnapshot(data, force) {
    const entries = Array.isArray(data.entries) ? data.entries : [];
    const entry =
      entries.find((item) => item.entry_id === this._selectedEntry) ||
      entries[0] ||
      null;
    this._selectedEntry = entry ? entry.entry_id : "";
    if (!entry) {
      this._draft = null;
      this._dirty = false;
      return;
    }
    const shouldReplace =
      force ||
      !this._dirty ||
      !this._draft ||
      this._draft.entry_id !== entry.entry_id;
    if (shouldReplace) {
      this._draft = draftFrom(entry);
      this._dirty = false;
    }
  }

  async _load() {
    const seq = ++this._loadSeq;
    this._loading = true;
    this._loadError = "";
    this._render();
    try {
      const data = await this._hass.callWS({ type: WS_INFO });
      if (seq !== this._loadSeq) return;
      this._data = data;
      this._applySnapshot(data, true);
      this._loading = false;
      this._render();
    } catch (err) {
      if (seq !== this._loadSeq) return;
      this._loading = false;
      this._loadError = friendlyError(err);
      this._render();
    }
  }

  async _tick() {
    if (
      !this._connected ||
      !this._hass ||
      this._loading ||
      this._saving ||
      this._ticking ||
      this._isTesting()
    ) {
      return;
    }
    this._ticking = true;
    try {
      const data = await this._hass.callWS({ type: WS_INFO });
      this._data = data;
      this._applySnapshot(data, false);
      if (this._connected) this._render();
    } catch (_err) {
      // 后台刷新失败不打断当前编辑，保留上次画面。
    } finally {
      this._ticking = false;
    }
  }

  _doRefresh() {
    if (!this._dirty && this._data) this._load();
  }

  _markDirty() {
    this._dirty = true;
    this._notice = null;
  }

  async _onClick(event) {
    const button = event.target.closest("[data-action]");
    if (!button || button.disabled) return;
    const action = button.dataset.action;
    if (action === "expand-all" || action === "collapse-all") {
      for (const key of SECTION_KEYS) this._open[key] = action === "expand-all";
      this._persistOpen();
      this._render();
    } else if (action === "retry") {
      this._load();
    } else if (action === "defaults") {
      this._applyDefaults();
    } else if (action === "discard") {
      const entry = this._currentEntry();
      if (entry) {
        this._draft = draftFrom(entry);
        this._dirty = false;
        this._notice = { kind: "ok", text: "已恢复到上次保存的设置。" };
        this._render();
      }
    } else if (action === "save") {
      this._save();
    } else if (action === "test") {
      this._test(button.dataset.uuid || "");
    }
  }

  _onChange(event) {
    const input = event.target;
    if (!this._draft || !input || !input.dataset) return;
    const role = input.dataset.role;
    if (role === "entry") {
      const entry = (this._data.entries || []).find(
        (item) => item.entry_id === input.value,
      );
      if (!entry) return;
      this._selectedEntry = entry.entry_id;
      this._draft = draftFrom(entry);
      this._dirty = false;
      this._notice = null;
      this._render();
      return;
    }
    if (role === "receive") {
      this._draft.receive = Array.from(
        this.shadowRoot.querySelectorAll(
          'input[data-role="receive"]:checked',
        ),
      ).map((item) => item.value);
      this._markDirty();
      this._render();
    } else if (role === "mode") {
      this._draft.mode = input.value;
      this._markDirty();
      this._render();
    } else if (role === "reply") {
      this._draft.reply = input.value;
      this._markDirty();
      this._render();
    }
  }

  _applyDefaults() {
    const entry = this._currentEntry();
    if (!entry || !this._draft) return;
    const online = (entry.speakers || []).filter((item) => item.online);
    this._draft.receive = online.map((item) => item.uuid);
    this._draft.reply = online.length ? online[0].uuid : "";
    this._markDirty();
    this._render();
  }

  async _test(uuid) {
    if (!uuid || this._testing[uuid] || !this._hass) return;
    this._testing[uuid] = true;
    delete this._testStatus[uuid];
    this._render();
    try {
      const result = await this._hass.callWS({
        type: WS_TEST,
        entry_id: this._draft ? this._draft.entry_id : undefined,
        speaker_uuid: uuid,
      });
      this._testStatus[uuid] = {
        kind: result && result.ok ? "ok" : "err",
        text:
          (result && result.message) ||
          (result && result.ok ? "试音语音已发送。" : "试音失败。"),
      };
    } catch (err) {
      this._testStatus[uuid] = { kind: "err", text: friendlyError(err) };
    } finally {
      delete this._testing[uuid];
      if (this._connected) this._render();
    }
  }

  async _save() {
    const draft = this._draft;
    const entry = this._currentEntry();
    if (!draft || !entry || this._saving || !this._dirty) return;
    if (!draft.receive.length) {
      this._notice = {
        kind: "err",
        text: "至少保留一台在线的收音音箱。",
      };
      this._render();
      return;
    }
    this._saving = true;
    this._notice = null;
    this._render();
    const oldToken = entry.engine_token;
    try {
      const result = await this._hass.callWS({
        type: WS_SAVE,
        entry_id: draft.entry_id,
        mode: draft.mode,
        receive_uuids: [...draft.receive],
        reply_uuid: draft.reply,
      });
      if (!result.changed) {
        this._dirty = false;
        this._saving = false;
        this._notice = {
          kind: "ok",
          text: "设置没有变化，当前分工已经是这样。",
        };
        this._render();
        return;
      }
      let applied = false;
      for (let attempt = 0; attempt < 20; attempt += 1) {
        await sleep(700);
        if (!this._connected || !this._hass) break;
        try {
          const data = await this._hass.callWS({ type: WS_INFO });
          const fresh = (data.entries || []).find(
            (item) => item.entry_id === draft.entry_id,
          );
          if (fresh && fresh.engine_token && fresh.engine_token !== oldToken) {
            this._data = data;
            this._applySnapshot(data, true);
            this._notice = {
              kind: "ok",
              text: "已保存并应用，新的收音和回话分工已生效。",
            };
            applied = true;
            break;
          }
        } catch (_err) {
          // 集成重载瞬间可能短暂不可用，继续等下一轮。
        }
      }
      this._saving = false;
      if (applied) {
        this._dirty = false;
      } else {
        this._dirty = false;
        this._notice = {
          kind: "warn",
          text: "设置已提交，但尚未确认重载完成；稍后会自动刷新状态。",
        };
      }
      this._render();
      if (!applied) await this._load();
    } catch (err) {
      this._saving = false;
      this._notice = { kind: "err", text: friendlyError(err) };
      this._render();
    }
  }

  _render() {
    const sr = this.shadowRoot;
    if (!sr) return;
    const entry = this._currentEntry();
    const draft = this._draft;
    let body = "";

    if (this._loading && !this._data) {
      body = `
        <div class="state-card">
          <div class="spinner" aria-hidden="true"></div>
          <strong>正在读取小爱语音桥…</strong>
        </div>`;
    } else if (this._loadError && !this._data) {
      body = `
        <div class="state-card">
          <strong>暂时读不到设置</strong>
          <p>${escapeHtml(this._loadError)}</p>
          <button class="btn primary" data-action="retry">重新加载</button>
        </div>`;
    } else if (!entry || !draft) {
      body = `
        <div class="state-card">
          <strong>还没有可管理的小爱语音桥</strong>
          <p>请先在「设置 → 设备与服务」添加集成，等待集成加载完成后再回来。</p>
          <a class="btn link-btn" href="/config/integrations">前往设备与服务</a>
        </div>`;
    } else {
      body = this._renderEntry(entry, draft);
    }

    sr.innerHTML = `<style>${STYLES}</style><ha-card><div class="card-body">${body}</div></ha-card>`;
    for (const details of sr.querySelectorAll("details[data-section]")) {
      details.addEventListener("toggle", () => {
        this._open[details.dataset.section] = details.open;
        this._persistOpen();
      });
    }
  }

  _renderEntry(entry, draft) {
    const speakers = entry.speakers || [];
    const online = speakers.filter((item) => item.online);
    const recv = new Set(draft.receive);
    const recvCount = online.filter((item) => recv.has(item.uuid)).length;
    const reply = speakers.find((item) => item.uuid === draft.reply);
    const replyLabel = reply ? reply.label : "未选择";
    const modeInfo =
      (entry.modes || []).find((item) => item.value === draft.mode) ||
      (entry.modes || [])[0] ||
      { label: draft.mode, value: draft.mode, description: "" };
    const invalid = !draft.reply || recvCount === 0;
    const canSave = this._dirty && !this._saving && !invalid;
    const counters = entry.counters || {};
    const pollHint = this._pollHint(entry, recvCount, online.length);
    const entryOptions = (this._data.entries || [])
      .map((item) => {
        const identity = item.account
          ? `小米账号 ${item.account}`
          : `条目 ${item.entry_id.slice(0, 8)}…`;
        const onlineCount = Number(item.online_count || 0);
        const configuredCount = Number(item.configured_count || 0);
        return `<option value="${escapeHtml(item.entry_id)}" ${
          item.entry_id === entry.entry_id ? "selected" : ""
        }>${escapeHtml(identity)} · ${onlineCount}/${configuredCount} 台在线</option>`;
      })
      .join("");
    const entryPicker =
      (this._data.entries || []).length > 1
        ? `<label class="entry-picker">管理账号
             <select data-role="entry">
               ${entryOptions}
             </select>
           </label>`
        : "";

    return `
      <header class="hero">
        <div class="hero-main">
          <div class="hero-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="26" height="26" fill="currentColor">
              <path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2Z"/>
            </svg>
          </div>
          <div class="hero-copy">
            <div class="title-line">
              <h1>小爱语音桥</h1>
              <span class="version">v${escapeHtml(entry.version || this._data.version || "")}</span>
            </div>
            <p>分开安排「听哪台、用哪台答」，每台音箱都能单独试音。</p>
          </div>
          ${entryPicker}
        </div>
        <div class="chips" aria-label="当前已生效的设置摘要">
          <span class="chip">小米账号 <b>${escapeHtml(entry.account || "未提供")}</b></span>
          <span class="chip"><span class="dot ${online.length ? "ok" : "off"}"></span>${online.length} 台在线</span>
          <span class="chip">监听 <b>${recvCount}</b> / ${online.length} 台</span>
          <span class="chip">回话 <b>${escapeHtml(replyLabel)}</b></span>
          <span class="chip mode">${escapeHtml(modeInfo.label)}</span>
        </div>
        <div class="activity">
          本次加载：听到 <b>${Number(counters.heard || 0)}</b> 条
          · 执行 <b>${Number(counters.acted || 0)}</b> 次
          · 发声 <b>${Number(counters.spoke || 0)}</b> 次
          ${entry.last_text ? `<span class="last-text">最近：${escapeHtml(entry.last_text)}</span>` : ""}
        </div>
      </header>

      <div class="content">
      <div class="toolbar">
        <span class="toolbar-hint">点每个标题可以单独展开或收起</span>
        <button class="text-btn" data-action="expand-all">展开全部</button>
        <span class="sep">·</span>
        <button class="text-btn" data-action="collapse-all">全部收起</button>
      </div>

      <details class="section" data-section="route" ${this._open.route ? "open" : ""}>
        <summary>
          <span class="section-icon route-icon" aria-hidden="true">听</span>
          <span class="summary-copy">
            <span class="summary-title">听谁说、用谁答</span>
            <span class="summary-sub">收音和回话分别选择，可以让一台听、另一台答。</span>
          </span>
          <span class="summary-meta">听 ${recvCount} 台 · 答 ${escapeHtml(replyLabel)}</span>
          <span class="chevron" aria-hidden="true">›</span>
        </summary>
        <div class="section-body">
          <div class="route-groups">
            <fieldset class="group-box">
              <legend>
                <span class="legend-title">监听哪些音箱</span>
                <span class="pill">可多选</span>
              </legend>
              <p class="group-desc">只轮询勾选的音箱；它们收到的指令由语音桥接管。</p>
              ${pollHint ? `<div class="rate-note" role="note">${escapeHtml(pollHint)}</div>` : ""}
              <div class="option-grid">
                ${speakers.map((spk) => this._optionCard(spk, "receive", recv.has(spk.uuid))).join("")}
              </div>
              ${
                recvCount === 0
                  ? `<div class="field-hint err">至少勾选一台在线音箱来收音。</div>`
                  : ""
              }
            </fieldset>

            <fieldset class="group-box">
              <legend>
                <span class="legend-title">用哪台音箱回话</span>
                <span class="pill">单选</span>
              </legend>
              <p class="group-desc">回答、确认和结果播报交给这一台；它不必在监听列表里。</p>
              <div class="option-grid">
                ${speakers.map((spk) => this._optionCard(spk, "reply", spk.uuid === draft.reply)).join("")}
              </div>
              ${!draft.reply ? `<div class="field-hint err">请选择一台在线音箱来回话。</div>` : ""}
            </fieldset>
          </div>
        </div>
      </details>

      <details class="section" data-section="mode" ${this._open.mode ? "open" : ""}>
        <summary>
          <span class="section-icon mode-icon" aria-hidden="true">模</span>
          <span class="summary-copy">
            <span class="summary-title">工作模式</span>
            <span class="summary-sub">决定接管范围，以及要不要开口回答。</span>
          </span>
          <span class="summary-meta">${escapeHtml(modeInfo.label)}</span>
          <span class="chevron" aria-hidden="true">›</span>
        </summary>
        <div class="section-body">
          <div class="mode-grid" role="radiogroup" aria-label="工作模式">
            ${(entry.modes || []).map((mode) => this._modeCard(mode, draft.mode === mode.value)).join("")}
          </div>
        </div>
      </details>

      <details class="section" data-section="test" ${this._open.test ? "open" : ""}>
        <summary>
          <span class="section-icon test-icon" aria-hidden="true">试</span>
          <span class="summary-copy">
            <span class="summary-title">逐台试音</span>
            <span class="summary-sub">每台一个按钮，直接让它念出自己的界面名称，方便分辨。</span>
          </span>
          <span class="summary-meta">${online.length} 台可试音</span>
          <span class="chevron" aria-hidden="true">›</span>
        </summary>
        <div class="section-body test-list">
          ${speakers.length ? speakers.map((spk) => this._testRow(spk, entry, recv, draft)).join("") : `<div class="empty">还没有已配置的音箱。</div>`}
        </div>
      </details>

      <footer class="save-bar">
        <div class="save-info">
          <span class="save-state ${this._dirty ? "dirty" : this._saving ? "busy" : "clean"}">
            ${this._saving ? "正在保存并等待生效…" : this._dirty ? "有尚未应用的更改" : "当前显示的是已生效设置"}
          </span>
          ${
            this._notice
              ? `<div class="notice ${escapeHtml(this._notice.kind)}" role="${this._notice.kind === "err" ? "alert" : "status"}">${escapeHtml(this._notice.text)}</div>`
              : ""
          }
        </div>
        <div class="save-actions">
          <button class="btn ghost" data-action="discard" ${!this._dirty || this._saving ? "disabled" : ""}>撤销</button>
          <button class="btn ghost" data-action="defaults" ${this._saving ? "disabled" : ""}>恢复默认分工</button>
          <button class="btn primary" data-action="save" ${canSave ? "" : "disabled"}>${this._saving ? "保存中…" : "保存并应用"}</button>
        </div>
      </footer>
      </div>
    `;
  }

  _optionCard(spk, kind, checked) {
    const isReceive = kind === "receive";
    const disabled = !spk.online;
    const meta = spkMeta(spk);
    return `
      <label class="option ${checked ? "selected" : ""} ${disabled ? "disabled" : ""}">
        <input
          type="${isReceive ? "checkbox" : "radio"}"
          name="${isReceive ? "xiaoai-receive" : "xiaoai-reply"}"
          data-role="${kind}"
          value="${escapeHtml(spk.uuid)}"
          ${checked ? "checked" : ""}
          ${disabled ? "disabled" : ""}
        />
        <span class="option-copy">
          <span class="option-title">${escapeHtml(spk.label)}</span>
          <span class="option-meta">${escapeHtml(meta)}</span>
        </span>
        <span class="small-pill ${spk.online ? "online" : "offline"}">${spk.online ? (isReceive ? "可收音" : "可回话") : "离线"}</span>
      </label>`;
  }

  _modeCard(mode, checked) {
    const icons = { select: "选", all: "全", silent: "默" };
    return `
      <label class="mode-card ${checked ? "selected" : ""}">
        <input type="radio" name="xiaoai-mode" data-role="mode" value="${escapeHtml(mode.value)}" ${checked ? "checked" : ""} />
        <span class="mode-badge mode-${escapeHtml(mode.value)}" aria-hidden="true">${icons[mode.value] || "模"}</span>
        <span class="mode-copy">
          <span class="mode-title">${escapeHtml(mode.label)}</span>
          <span class="mode-desc">${escapeHtml(mode.description)}</span>
        </span>
      </label>`;
  }

  _testRow(spk, entry, recv, draft) {
    const busy = Boolean(this._testing[spk.uuid]);
    const status = this._testStatus[spk.uuid];
    const badges = [];
    if (spk.online && recv.has(spk.uuid)) badges.push('<span class="tiny-badge recv">监听</span>');
    if (spk.online && draft.reply === spk.uuid) badges.push('<span class="tiny-badge reply">回话</span>');
    if (!spk.online) badges.push('<span class="tiny-badge offline">离线</span>');
    return `
      <div class="test-item">
        <div class="test-row">
          <div class="test-who">
            <span class="speaker-avatar ${spk.online ? "" : "offline"}" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor"><path d="M3 10v4h4l5 4V6l-5 4H3Zm13.5 2a4.5 4.5 0 0 0-2.5-4.03v8.06A4.5 4.5 0 0 0 16.5 12Zm-2.5-8.5v2.04a7 7 0 0 1 0 12.92v2.04a9 9 0 0 0 0-17Z"/></svg>
            </span>
            <span class="test-copy">
              <span class="test-name">${escapeHtml(spk.label)}</span>
              <span class="test-meta">${escapeHtml(spkMeta(spk))} ${badges.join(" ")}</span>
            </span>
          </div>
          <button class="btn test-btn" data-action="test" data-uuid="${escapeHtml(spk.uuid)}" ${!spk.online || busy ? "disabled" : ""}>
            ${busy ? "正在发送试音…" : spk.online ? "试音" : "离线"}
          </button>
        </div>
        ${
          status
            ? `<div class="test-result ${escapeHtml(status.kind)}" role="${status.kind === "err" ? "alert" : "status"}">${escapeHtml(status.text)}</div>`
            : ""
        }
      </div>`;
  }

  _pollHint(entry, recvCount, onlineCount) {
    const plan = (entry && entry.polling) || {};
    const budget = Number(plan.budget_per_second);
    const interval = Number(plan.interval);
    if (!(budget > 0) || !(interval > 0) || recvCount <= 0) return "";
    // 总预算固定；多台监听按台数分摊，因此每台的读取间隔随台数变长。
    const period = Math.max(interval, recvCount / budget);
    const seconds =
      period >= 10
        ? period.toFixed(0)
        : period >= 1
          ? period.toFixed(1).replace(/\.0$/, "")
          : period.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
    const budgetText = Number.isInteger(budget) ? String(budget) : budget.toFixed(1);
    return recvCount === 1
      ? `当前只监听这台，可独享每秒 ${budgetText} 次的读取预算，响应最快，读取间隔约每 ${seconds} 秒一次。`
      : `当前选 ${recvCount} 台同时监听：每台约每 ${seconds} 秒读取一次。多台会分摊每秒 ${budgetText} 次的总预算，所以每台比单选慢；总请求量不会随台数成倍增加。`;
  }
}

function spkMeta(spk) {
  const parts = [];
  const hardware = HW_LABELS[spk.hardware] || spk.hardware;
  if (hardware) parts.push(hardware);
  parts.push(spk.online ? "在线" : "离线");
  return parts.join(" · ");
}

const STYLES = `
  :host {
    display: block;
    color: var(--primary-text-color, #1f2937);
    font-family: var(--paper-font-body1_-_font-family, "Roboto", "Noto Sans SC", "Microsoft YaHei", sans-serif);
  }
  ha-card { overflow: hidden; }
  .card-body { display: block; }
  * { box-sizing: border-box; }
  button, select { font: inherit; }
  button { color: inherit; }
  .content { padding: 0 18px 18px; }
  .hero {
    background: var(--card-background-color, #fff);
    background: linear-gradient(135deg, color-mix(in srgb, var(--primary-color, #03a9f4) 13%, var(--card-background-color, #fff)), var(--card-background-color, #fff) 64%);
    border: 0;
    border-bottom: 1px solid var(--divider-color, #e5e7eb);
    border-radius: 0;
    padding: 22px;
    box-shadow: none;
  }
  .hero-main { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  .hero-icon {
    width: 48px; height: 48px; border-radius: 14px; flex: 0 0 auto;
    display: grid; place-items: center;
    color: var(--text-primary-color, #fff);
    background: var(--primary-color, #03a9f4);
    box-shadow: 0 4px 12px color-mix(in srgb, var(--primary-color, #03a9f4) 32%, transparent);
  }
  .hero-copy { flex: 1 1 260px; min-width: 0; }
  .title-line { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; }
  h1 { font-size: 25px; line-height: 1.25; margin: 0; font-weight: 750; letter-spacing: .2px; }
  .version { font-size: 12px; color: var(--secondary-text-color, #6b7280); background: var(--secondary-background-color, rgba(127,127,127,.12)); border-radius: 999px; padding: 3px 9px; }
  .hero-copy p { margin: 5px 0 0; color: var(--secondary-text-color, #6b7280); font-size: 14px; line-height: 1.55; }
  .entry-picker { display: flex; align-items: center; gap: 8px; color: var(--secondary-text-color, #6b7280); font-size: 13px; }
  select { background: var(--card-background-color, #fff); color: inherit; border: 1px solid var(--divider-color, #d1d5db); border-radius: 9px; padding: 6px 9px; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 18px; }
  .chip { display: inline-flex; align-items: center; gap: 7px; padding: 6px 11px; border-radius: 999px; background: var(--secondary-background-color, rgba(127,127,127,.10)); font-size: 13px; line-height: 1.3; }
  .chip b { font-weight: 650; }
  .chip.mode { background: color-mix(in srgb, var(--primary-color, #03a9f4) 13%, transparent); color: var(--primary-text-color, #1f2937); font-weight: 650; }
  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; background: var(--warning-color, #ed6c02); }
  .dot.ok { background: var(--success-color, #2e9d58); box-shadow: 0 0 0 3px color-mix(in srgb, var(--success-color, #2e9d58) 16%, transparent); }
  .dot.off { background: var(--error-color, #d32f2f); }
  .activity { margin-top: 12px; padding-top: 12px; border-top: 1px dashed var(--divider-color, #e5e7eb); font-size: 12.5px; color: var(--secondary-text-color, #6b7280); line-height: 1.6; }
  .activity b { color: var(--primary-text-color, #1f2937); }
  .last-text { margin-left: 7px; }
  .toolbar { display: flex; align-items: center; gap: 6px; padding: 15px 5px 8px; font-size: 13px; color: var(--secondary-text-color, #6b7280); flex-wrap: wrap; }
  .toolbar-hint { margin-right: auto; }
  .text-btn { border: 0; background: transparent; color: var(--primary-color, #0288d1); padding: 3px 5px; cursor: pointer; font-size: 13px; font-weight: 600; border-radius: 5px; }
  .text-btn:hover { background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, transparent); }
  .sep { opacity: .45; }
  .section {
    background: var(--card-background-color, #fff);
    border: 1px solid var(--divider-color, #e5e7eb);
    border-radius: 16px;
    margin-top: 12px;
    overflow: hidden;
    box-shadow: 0 3px 12px rgba(15, 23, 42, .035);
  }
  summary { list-style: none; display: flex; align-items: center; gap: 12px; padding: 15px 17px; cursor: pointer; user-select: none; }
  summary::-webkit-details-marker { display: none; }
  summary:hover { background: color-mix(in srgb, var(--primary-color, #03a9f4) 5%, transparent); }
  summary:focus-visible { outline: 2px solid var(--primary-color, #03a9f4); outline-offset: -2px; }
  .section-icon {
    width: 36px; height: 36px; flex: 0 0 auto; border-radius: 11px;
    display: grid; place-items: center; font-size: 14px; font-weight: 750; color: #fff;
  }
  .route-icon { background: #2f80ed; }
  .mode-icon { background: #7c5ce5; }
  .test-icon { background: #dd8a24; }
  .summary-copy { display: flex; flex-direction: column; gap: 3px; flex: 1 1 auto; min-width: 0; }
  .summary-title { font-size: 16px; font-weight: 700; line-height: 1.35; }
  .summary-sub { font-size: 12.5px; color: var(--secondary-text-color, #6b7280); line-height: 1.5; }
  .summary-meta { font-size: 12px; color: var(--secondary-text-color, #6b7280); white-space: nowrap; max-width: 35%; overflow: hidden; text-overflow: ellipsis; }
  .chevron { color: var(--secondary-text-color, #6b7280); font-size: 24px; line-height: 1; transform: rotate(0deg); transition: transform .18s ease; width: 18px; text-align: center; flex: 0 0 auto; }
  details[open] > summary .chevron { transform: rotate(90deg); }
  .section-body { padding: 3px 17px 19px; border-top: 1px solid var(--divider-color, #e5e7eb); }
  .route-groups { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(320px, 100%), 1fr)); gap: 13px; padding-top: 15px; }
  .group-box { border: 0; border-radius: 13px; margin: 0; padding: 13px; background: var(--secondary-background-color, rgba(127,127,127,.075)); min-width: 0; }
  legend { padding: 0; display: flex; align-items: center; gap: 8px; width: 100%; }
  .legend-title { font-size: 14px; font-weight: 700; }
  .pill { font-size: 11px; color: var(--secondary-text-color, #6b7280); border: 1px solid var(--divider-color, #d1d5db); padding: 1px 7px; border-radius: 999px; font-weight: 500; }
  .group-desc { font-size: 12px; line-height: 1.55; color: var(--secondary-text-color, #6b7280); margin: 7px 0 10px; }
  .rate-note { font-size: 12px; line-height: 1.65; color: var(--primary-text-color, #374151); background: color-mix(in srgb, var(--primary-color, #03a9f4) 8%, transparent); border-left: 3px solid color-mix(in srgb, var(--primary-color, #03a9f4) 55%, transparent); border-radius: 6px; padding: 8px 10px; margin: 0 0 10px; }
  .option-grid { display: grid; gap: 8px; }
  .option {
    display: flex; align-items: flex-start; gap: 9px; cursor: pointer;
    background: var(--card-background-color, #fff);
    border: 1.5px solid var(--divider-color, #e5e7eb);
    border-radius: 11px; padding: 10px 10px;
    transition: border-color .15s ease, background .15s ease;
    position: relative;
  }
  .option:hover:not(.disabled) { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 55%, var(--divider-color, #e5e7eb)); }
  .option.selected { border-color: var(--primary-color, #03a9f4); background: color-mix(in srgb, var(--primary-color, #03a9f4) 8%, var(--card-background-color, #fff)); }
  .option.disabled { opacity: .52; cursor: not-allowed; }
  .option input { width: 18px; height: 18px; margin: 1px 0 0; accent-color: var(--primary-color, #03a9f4); flex: 0 0 auto; cursor: pointer; }
  .option.disabled input { cursor: not-allowed; }
  .option-copy { display: flex; flex-direction: column; gap: 4px; flex: 1 1 auto; min-width: 0; }
  .option-title { font-size: 13.5px; font-weight: 650; line-height: 1.4; overflow-wrap: anywhere; }
  .option-meta { font-size: 11.5px; line-height: 1.4; color: var(--secondary-text-color, #6b7280); overflow-wrap: anywhere; }
  .small-pill { font-size: 10.5px; line-height: 1.3; border-radius: 999px; padding: 2px 6px; white-space: nowrap; flex: 0 0 auto; background: var(--secondary-background-color, rgba(127,127,127,.12)); color: var(--secondary-text-color, #6b7280); margin-top: 1px; }
  .small-pill.online { color: var(--success-color, #267a47); background: color-mix(in srgb, var(--success-color, #2e9d58) 12%, transparent); }
  .field-hint { font-size: 12px; margin-top: 9px; line-height: 1.5; }
  .field-hint.err { color: var(--error-color, #c62828); }
  .mode-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr)); gap: 10px; padding-top: 15px; }
  .mode-card {
    display: flex; align-items: flex-start; gap: 9px; cursor: pointer;
    padding: 13px; border-radius: 13px; border: 1.5px solid var(--divider-color, #e5e7eb);
    background: var(--card-background-color, #fff); position: relative;
  }
  .mode-card:hover { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 50%, var(--divider-color, #e5e7eb)); }
  .mode-card.selected { border-color: var(--primary-color, #03a9f4); background: color-mix(in srgb, var(--primary-color, #03a9f4) 8%, var(--card-background-color, #fff)); box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-color, #03a9f4) 26%, transparent); }
  .mode-card input { width: 18px; height: 18px; margin: 2px 0 0; accent-color: var(--primary-color, #03a9f4); flex: 0 0 auto; }
  .mode-badge { width: 30px; height: 30px; flex: 0 0 auto; border-radius: 9px; display: grid; place-items: center; color: #fff; font-size: 12px; font-weight: 750; }
  .mode-select { background: #2f80ed; }
  .mode-all { background: #7c5ce5; }
  .mode-silent { background: #64748b; }
  .mode-copy { display: flex; flex-direction: column; gap: 5px; min-width: 0; flex: 1; }
  .mode-title { font-size: 14px; font-weight: 700; line-height: 1.4; }
  .mode-desc { font-size: 12px; line-height: 1.6; color: var(--secondary-text-color, #6b7280); }
  .test-list { padding-top: 7px; }
  .test-item { padding: 11px 0; border-bottom: 1px dashed var(--divider-color, #e5e7eb); }
  .test-item:last-child { border-bottom: 0; padding-bottom: 2px; }
  .test-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .test-who { display: flex; align-items: center; gap: 10px; flex: 1 1 220px; min-width: 0; }
  .speaker-avatar { width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center; background: color-mix(in srgb, #dd8a24 13%, transparent); color: #b36a10; flex: 0 0 auto; }
  .speaker-avatar.offline { background: var(--secondary-background-color, rgba(127,127,127,.1)); color: var(--secondary-text-color, #6b7280); }
  .test-copy { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
  .test-name { font-size: 13.5px; font-weight: 650; line-height: 1.4; overflow-wrap: anywhere; }
  .test-meta { font-size: 11.5px; color: var(--secondary-text-color, #6b7280); line-height: 1.5; display: flex; align-items: center; flex-wrap: wrap; gap: 5px; }
  .tiny-badge { display: inline-block; font-size: 10.5px; line-height: 1.35; padding: 1px 5px; border-radius: 5px; font-weight: 600; }
  .tiny-badge.recv { color: #1d5fb8; background: color-mix(in srgb, #2f80ed 12%, transparent); }
  .tiny-badge.reply { color: #5b3eb5; background: color-mix(in srgb, #7c5ce5 13%, transparent); }
  .tiny-badge.offline { color: var(--secondary-text-color, #6b7280); background: var(--secondary-background-color, rgba(127,127,127,.12)); }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    border: 1px solid var(--divider-color, #d1d5db); border-radius: 10px;
    padding: 8px 14px; min-height: 36px; font-size: 13px; font-weight: 650; line-height: 1.3;
    background: var(--card-background-color, #fff); cursor: pointer; text-decoration: none;
    transition: background .15s ease, border-color .15s ease, transform .1s ease;
  }
  .btn:hover:not(:disabled) { border-color: var(--primary-color, #03a9f4); }
  .btn:active:not(:disabled) { transform: translateY(1px); }
  .btn:focus-visible, .text-btn:focus-visible, select:focus-visible, .option:focus-within, .mode-card:focus-within { outline: 2px solid var(--primary-color, #03a9f4); outline-offset: 2px; }
  .btn:disabled { opacity: .48; cursor: not-allowed; }
  .btn.primary { color: var(--text-primary-color, #fff); background: var(--primary-color, #03a9f4); border-color: transparent; box-shadow: 0 3px 8px color-mix(in srgb, var(--primary-color, #03a9f4) 25%, transparent); }
  .btn.ghost { background: transparent; }
  .test-btn { min-width: 116px; color: var(--primary-color, #0277bd); border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, var(--divider-color, #d1d5db)); }
  .test-btn:hover:not(:disabled) { background: color-mix(in srgb, var(--primary-color, #03a9f4) 8%, transparent); }
  .test-result { margin: 8px 0 0 44px; font-size: 12px; line-height: 1.55; padding: 6px 9px; border-radius: 8px; }
  .test-result.ok { color: var(--success-color, #267a47); background: color-mix(in srgb, var(--success-color, #2e9d58) 10%, transparent); }
  .test-result.err { color: var(--error-color, #b71c1c); background: color-mix(in srgb, var(--error-color, #d32f2f) 9%, transparent); }
  .empty { padding: 10px 0 4px; font-size: 13px; color: var(--secondary-text-color, #6b7280); }
  .save-bar {
    position: sticky; bottom: 12px; z-index: 5; margin-top: 16px;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    padding: 13px 15px; border-radius: 15px;
    background: color-mix(in srgb, var(--card-background-color, #fff) 93%, transparent);
    backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
    border: 1px solid var(--divider-color, #d1d5db);
    box-shadow: 0 8px 26px rgba(15, 23, 42, .13);
  }
  .save-info { flex: 1 1 190px; min-width: 0; }
  .save-state { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--secondary-text-color, #6b7280); line-height: 1.5; }
  .save-state::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--success-color, #2e9d58); display: inline-block; }
  .save-state.dirty { color: #9a5a00; font-weight: 650; }
  .save-state.dirty::before { background: #dd8a24; }
  .save-state.busy::before { background: var(--primary-color, #03a9f4); animation: pulse 1s infinite alternate; }
  .notice { margin-top: 6px; font-size: 12px; line-height: 1.55; border-radius: 7px; padding: 5px 8px; }
  .notice.ok { color: var(--success-color, #267a47); background: color-mix(in srgb, var(--success-color, #2e9d58) 10%, transparent); }
  .notice.err { color: var(--error-color, #b71c1c); background: color-mix(in srgb, var(--error-color, #d32f2f) 9%, transparent); }
  .notice.warn { color: #8a5200; background: rgba(221, 138, 36, .13); }
  .save-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .state-card { padding: 34px 22px; text-align: center; display: flex; flex-direction: column; align-items: center; gap: 10px; }
  .state-card p { margin: 0; color: var(--secondary-text-color, #6b7280); font-size: 13px; line-height: 1.7; max-width: 480px; }
  .link-btn { margin-top: 3px; }
  .spinner { width: 26px; height: 26px; border-radius: 50%; border: 3px solid color-mix(in srgb, var(--primary-color, #03a9f4) 20%, transparent); border-top-color: var(--primary-color, #03a9f4); animation: spin .8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  @keyframes pulse { from { opacity: .4; } to { opacity: 1; } }
  @media (max-width: 620px) {
    .content { padding: 0 11px 13px; }
    .hero { padding: 16px; }
    h1 { font-size: 22px; }
    summary { padding: 13px 12px; gap: 9px; }
    .summary-meta { display: none; }
    .section-body { padding: 3px 11px 14px; }
    .save-actions { width: 100%; }
    .save-actions .btn { flex: 1 1 auto; }
    .test-btn { min-width: 92px; }
    .test-result { margin-left: 0; }
    .toolbar-hint { width: 100%; }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation-duration: .01ms !important; transition-duration: .01ms !important; }
  }
`;

if (!customElements.get("xiaoai-voice-card")) {
  customElements.define("xiaoai-voice-card", XiaoaiVoiceCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "xiaoai-voice-card")) {
  window.customCards.push({
    type: "xiaoai-voice-card",
    name: "小爱语音桥",
    description: "在仪表盘卡片里选择听哪台、用哪台回话、工作模式，并可逐台试音。",
    preview: true,
    documentationURL: "https://github.com/perryhan/ha-xiaoai-voice",
  });
}
