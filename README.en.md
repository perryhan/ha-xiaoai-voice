# Xiaoai Voice Bridge (小爱语音桥)

Turn what you say to your Xiaomi Xiaoai smart speaker into real Home Assistant actions — and have the speaker read HA's reply back to you.

Say **"Xiaoai, turn on the living room light"** to the speaker in your living room. Instead of blindly forwarding to Mi Home, Home Assistant handles the command directly using its own entities and replies through the Xiaoai speaker you choose.

- **Sign in by QR or Xiaomi account and password.** No token pasting, no YAML. A confirmed QR scan finishes automatically.
- **A pure integration that runs inside Home Assistant.** No add-on, no external bridge process or script — as long as HA can reach Xiaomi cloud.
- Works with **all lights, switches, covers, fans and climate entities** in HA, matched by their names or aliases.
- Tells the time and answers read-only battery questions from HA battery sensors, e.g. "how much battery does the bathroom light have?".
- Other commands it cannot map (e.g. "how's the weather?") are delegated to Home Assistant's Assist.

> Unofficial: this integration talks to Xiaomi cloud endpoints that are not publicly documented. It is a personal hobby project, not affiliated with Xiaomi or Home Assistant. The endpoints may change or break at any time.

## Installation

### Home Assistant 2026.12 and newer (built-in Marketplace)

1. If this repository was already added to this Home Assistant instance, simply open **Marketplace → Browse**, search for **Xiaoai Voice / 小爱语音桥**, install it and skip to step 3. For a first-time setup, open **Marketplace → Browse → Add from GitHub link** (top right) and paste `https://github.com/perryhan/ha-xiaoai-voice`.
2. The first time you use Marketplace you must accept the risk notice. Adding a custom repository also requires connecting GitHub as prompted (open `https://github.com/login/device`, enter the one-time code and authorize). This is a requirement of Home Assistant's official Marketplace; it only reads public information and never gives this integration access to your GitHub account.
3. Find **Xiaoai Voice (小爱语音桥)** in the list, install it and restart Home Assistant.
4. **Settings → Devices & services → Add integration → Xiaoai Voice**. On the first setup you choose a sign-in method directly:
   - **QR sign-in (recommended)**: the dialog shows the official Xiaomi login QR image. Follow Xiaomi's tip (on a Xiaomi phone, open Settings → Mi Account → scan) or use another scanner, then confirm on the phone. The integration polls the login status; **after confirmation it exchanges the token and finishes automatically — no manual submit**.
   - **Account and password**: enter your Xiaomi account (phone number, email or Mi ID) and password. The password is used only for this sign-in and is not stored. If Xiaomi asks for SMS/email two-factor verification or an image captcha, the dialog asks you to use QR sign-in instead.

If you already have a Xiaomi account configured, opening **Add integration** again first shows your **existing accounts**. Each Xiaomi account is a separate config entry, labelled with its account ID and number of speakers:

- Selecting an existing account only shows a read-only explanation for that account. It does not sign in again, add a duplicate or change its devices or settings.
- Select **＋ 添加新的小米账号** (Add a new Xiaomi account) to reach the QR / password sign-in above and create a separate new entry. Signing in with an account that is already configured is rejected before any request is sent to Xiaomi cloud.

> Once added, the repository stays in Marketplace and can be found by searching for **Xiaoai Voice / 小爱语音桥**. On a fresh instance that does not show it in the default list yet, add it once via **Add from GitHub link** above. After a browser refresh, Home Assistant checks this repository for new versions automatically.

### Older Home Assistant releases (HACS custom repository)

1. In HACS → **Integrations** → top-right **⋮ → Custom repositories** → paste `https://github.com/perryhan/ha-xiaoai-voice`, category **Integration** → Add.
2. Search for **Xiaoai Voice / 小爱语音桥** in HACS, install it and restart Home Assistant.
3. Add the integration and scan the QR code as described in step 4 above.

## Usage

1. Name your devices (or give them aliases) in Home Assistant, e.g. a light called "Living room light".
2. Say to Xiaoai: **"Xiaoai, turn on the living room light"** / **"turn off the humidifier"**.
3. A vague command such as "turn on the light" without naming a device gets a follow-up question.
4. Simple questions like "what time is it?" are answered, as are read-only battery-sensor questions such as "how much battery does the bathroom light have?" or "PMX110 battery level" (state only; no device is changed). Other questions are handed to HA Assist.

Choose one of three modes in **Settings → Devices & services → Xiaoai Voice → Configure** (the default is Selective takeover):

| Mode | Behaviour |
| --- | --- |
| Selective takeover | Only take over commands that map to a light / switch / cover / fan / climate in HA; everything else stays with Xiaoai |
| Full takeover | Handle every command in HA and reply, including questions passed to HA Assist |
| Silent takeover | Still execute recognised commands, but never speak a reply |

In the same dialog you can pick which Xiaoai speaker should speak the replies and which speakers it should listen to. All Xiaoai speakers on the account are discovered automatically; speakers with the same name are numbered and mapped to their own device IDs. Old entries saved as `observe` are treated as Silent takeover.

Starting with 0.10.0 you can add multiple Xiaomi accounts. One config entry represents one Xiaomi account, with its own credentials, devices and entities, listening tasks and settings. Listening, reply-speaker and test controls are not shared between accounts. The account ID appears in the configuration menu and in the control panel header. Existing single-account installations keep their original entry after upgrading — no need to sign in again.

### Native controls in Overview (0.8.0+)

Starting with 0.8.0, the integration no longer creates a separate sidebar dashboard. Its controls are **Home Assistant native entities** under the **小爱语音桥 / Xiaoai Voice Bridge** device. Add them to the built-in **Overview** or any other dashboard — no custom integration card is required. Each control can be a standalone tile or share a card with your lights and switches, and HA's dashboard editor lets you move, resize and rename it.

**Add them to Overview:** open **Overview** → **Edit** (pencil, top right) → **Add card** → **By entity** → search for **小爱语音桥** or the names below → select the switch, selects and buttons you want → **Add**. The same picker works on any other dashboard. You can also search the entity names ("收音", "用哪台音箱回答", "试音", "工作模式").

| Native entity | What it does |
| --- | --- |
| Switch **收音 · speaker name** | One per online speaker. On = listen to and poll that speaker; off = stop polling it. All are on by default and at least one must remain; turning off the last one shows an error and changes nothing. |
| Select **用哪台音箱回答** | Choose which online speaker speaks the replies. It does not have to be listening itself. |
| Select **工作模式** | Selective takeover / Full takeover / Silent takeover. Silent takeover still recognises and executes commands — it just does not speak a reply. |
| Button **试音 · speaker name** | Makes that one speaker read a test phrase containing its UI name, so same-name speakers can be told apart. It changes no settings. |

Listening switches save automatically and apply in place: only the toggled speaker's listener is stopped or started, while the other speakers and entities keep running. The integration is not reloaded, so the whole group no longer flashes. A speaker that is turned off stops being polled immediately; when turned back on it first records the latest history as a baseline and only handles later commands. Changes to the reply speaker, mode or other settings still save automatically and reload the integration once, with no manual Save button. Speaker tests do not reload anything. The device page also exposes these entities. Each **试音 · speaker name** button is shown; the old debugging buttons **立刻读一次** / **试听回话** were removed completely in 0.11.1.

### Sensors on the device page (0.11.1+)

The device page shows only the three sensors below. **听到的指令** (heard commands) and **最后一句话** (last utterance) duplicated the activity log and were removed completely in 0.11.1, so no disabled sensor entities remain on the device page. Upgrading from an older version automatically removes their old entity registry records; no manual cleanup is needed. The account sensor shows the ID of the Xiaomi account currently authorized (not a nickname or phone number). It uses the account ID already stored by the integration, makes no extra cloud request and never exposes tokens.

| Sensor | What it shows |
| --- | --- |
| **接管音箱** | Number of speakers currently being listened to, with their names, the active mode and the reply speaker in its attributes. |
| **小米账号** | ID of the Xiaomi account currently signed in and authorized, so you can confirm which account is bound. |
| **登录凭证时长** | How long the saved Xiaomi credentials have been held (hours), with separate MiNA and MIoT ages in its attributes. |

**Upgrading from 0.7.0:** the old auto-generated **语音控制** (Voice control) dashboard is hidden from the sidebar once. The page and its card are kept, not deleted or recreated. Only a page generated by 0.7.0 that still exactly matches the original template is handled; if you edited its layout it is left untouched. Fresh installs no longer create that page. The 0.7.0 custom card script is still shipped for already-added legacy cards; you can replace them with native entities at any time.

Speaker tests and spoken replies choose the correct Mi Home Play Text action for the hardware model: Xiaomi Sound Pro (`L17A`) uses service 7 and Xiaoai Speaker Play Enhanced (`L05C`) uses service 5 (fixed in 0.5.3). Starting with 0.12.0, a reply proceeds as soon as the cloud accepts the first stop-playback request; it is no longer sent twice or followed by a fixed confirmation wait. Starting with 0.13.0, the UBUS preemption sent when a command arrives overlaps with the Play Text reply instead of blocking on its cloud acknowledgement. On a real Sound Pro, Play Text immediately takes over playback and a late stop acknowledgement does not cut off the new reply. If speaking has to fall back to UBUS TTS, the integration still waits for preemption to settle first. The background watchdog continues to check real playback state and try fallback interruption methods when needed. If the device rejects speaking, the fallback channel is tried, and a failure is reported honestly instead of showing a false success.

Action commands also no longer wait a fixed 0.5 seconds after the service returns. The integration checks the Home Assistant state every 30 milliseconds and continues to the reply as soon as the target state is reached. Only a slow device waits until the original 0.5-second limit, and the reply then honestly reports “not sure yet” or “not connected”. Execution confirmation is kept without making lights and switches that are already in the target state wait needlessly.

A service `xiaoai_voice.say` is also provided so automations can make the speaker announce a piece of text.

## FAQ

**Do I have to give it my account password?**
No. You can simply scan the QR code and confirm on your phone, or choose account-and-password sign-in in the dialog. Either credential is used only to obtain a token from Xiaomi; the password is never stored. Tokens are stored only in your own Home Assistant configuration and are never uploaded anywhere else.

**The QR code is not recognized / sign-in does not finish. What should I try?**
Make sure you are scanning the image returned by Xiaomi's official endpoint, not the old QR that re-encoded a link (fixed in 0.4.1). On a Xiaomi phone, try Settings → Mi Account, or your system camera. If one app cannot read it, try another scanner or close the dialog and use account-and-password sign-in.

**Will it interrupt Xiaoai's native answer?**
It tries to stop the native answer through a Xiaomi cloud call and then asks the speaker to read HA's answer via Mi Home. Behaviour differs by model and firmware: some models only play HA's reply, others may let you hear part of the native answer first or cannot be stopped at all.

**How does it know which device I mean?**
Every phrase is matched against the names and aliases in the Home Assistant entity registry (only light, switch, cover, fan and climate domains are handled). Rename an entity or add an alias in HA and the integration picks it up — nothing is hard-coded.

**How often does it poll?**
Starting with 0.13.9, all listening speakers share a normal budget of at most about **3 lightweight conversation-history requests per second** (at most one every 0.333 seconds). Only speakers whose **收音 · speaker name** switch is on are polled, in fair rotation: **a single speaker gets the whole budget** (one poll every 0.333 seconds); with three speakers, each one gets a turn about once per second, and total requests do not grow with the speaker count. With nobody using Xiaoai at night, 3 requests/second for 6 minutes completed 1080/1080 requests with 30–31 remaining. During the day, however, real voice commands also consume the same account's allowance, so a fixed full-speed poll can drain it. Each successful response reports the remaining allowance for that speaker: **at 27 or below polling first slows to a combined 1 request/second; lower values step down further to 0.5 requests/second at 17 or below and 0.25 requests/second (one request every 4 seconds) at 8 or below**. The pressure gear only steps down, never up, so one speaker reading higher cannot speed everyone up while the allowance is still recovering. It returns to 3 requests/second only after every listening speaker has reported 30 or above continuously for 30 seconds; any speaker dipping, or a missing quota header, restarts the timer.

HTTP 429 is treated as an **account-wide limit**: the first hit pauses every listener for 300 seconds; if a single probe after that cooldown is still rate-limited, the next pause is 600 seconds (the cap). After a cooldown only one probe request is sent while the other listeners wait for its result, and concurrent 429 responses from the same wave do not advance the penalty again. A successful probe first crawls at the lowest 0.25 requests/second; polling returns to 3 requests/second only after every listening speaker reports at least 30 remaining continuously for 30 seconds. The penalty level also clears only after 60 seconds of consecutive healthy polling. When remaining falls to 10 or fewer, polling yields for another 2 seconds; if the quota header is missing it stays in the current pressure gear and restarts the recovery timer. Ordinary timeouts or parse failures still make **only that speaker back off independently** (0.5, 1, 2, 4, up to 5 seconds), while healthy speakers keep polling. These are unofficial endpoints; use them at your own discretion.

**Will my tokens appear in the logs?**
No. Tokens are never logged, and the repository contains no account, key or device IDs.

**Does it need an add-on or an external service?**
No. The integration runs inside the Home Assistant process; it only needs outbound access to Xiaomi cloud.

**I can already find it in Marketplace / HACS. Do I still need to add the repository?**
If this Home Assistant instance already has this repository added, Marketplace / HACS can find **Xiaoai Voice / 小爱语音桥** by search, and you do not need to add it again. On a fresh instance that has never added it, add it once via **Add from GitHub link** or HACS **Custom repositories** as described above. The repository is not in the default catalog yet; it appears in search because it has been added as a custom repository. If it does not show up right after adding, refresh the page or restart Home Assistant.

**Why does adding a custom repository ask me to connect GitHub?**
Home Assistant's built-in Marketplace only needs the GitHub connection to add custom repositories and fetch their updates; browsing and installing from the default catalog works without GitHub. Once the repository has been added, you can search Marketplace directly and do not need to add it again. The connection uses GitHub's device authorization flow; this integration never receives access to your GitHub account. If you are on an older release, HACS' **Custom repositories** flow is the alternative.

**Can it work completely offline / locally?**
No, it relies on Xiaomi's cloud conversation records and TTS.

## Uninstall

Remove it in Marketplace / HACS, or delete the Xiaoai Voice integration entry in Devices & services and restart. No background service is left behind.

## License

MIT
