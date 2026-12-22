# Xiaoai Voice Bridge (小爱语音桥)

Let Home Assistant understand, act on and answer what you say to your Xiaomi Xiaoai smart speaker.

Say **"Xiaoai, turn on the living room light"** to the speaker in your living room. The bridge only listens, forwards the utterance and reads the answer aloud. Understanding intent, executing actions, querying state and composing the reply all belong to Home Assistant's conversation agent (Assist), which answers through the Xiaoai speaker you choose. Device names and aliases are read from HA only to decide whether Selective takeover should ask HA; there are no hard-coded device or intent rules in this integration.

- **Sign in by QR or Xiaomi account and password.** No token pasting, no YAML. A confirmed QR scan finishes automatically.
- **A pure integration that runs inside Home Assistant.** No add-on, no external bridge process or script — as long as HA can reach Xiaomi cloud.
- In Selective takeover, only an utterance that **names a known Home Assistant entity** is forwarded whole to HA's conversation agent, for example "turn on the living room light" or "how much battery does the bathroom light have?". Weather, time and general-knowledge questions that name no entity stay with Xiaoai. What HA understands depends on the conversation agent, exposed entities and intents you configure.
- The bridge no longer hard-codes on/off words, reads battery sensors directly, tells the time or asks follow-up questions itself. Selective takeover waits for a valid HA answer before stopping the native reply and speaking HA's reply. If HA does not understand, returns empty text or times out, the bridge does not touch the speaker and Xiaoai's native answer continues.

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

1. Name your devices (or give them aliases) in Home Assistant and expose the entities and battery sensors you want Assist to use, e.g. a light called "Living room light".
2. Say to Xiaoai: **"Xiaoai, turn on the living room light"** / **"turn off the humidifier"**. The bridge forwards the utterance to HA's conversation agent, which acts and replies; the bridge only reads that reply aloud.
3. Selective takeover only recognises real HA entity names and aliases. A vague command such as "turn on the light" names no entity, so it is not forwarded to HA and Xiaoai handles it natively; the bridge never guesses intent from generic verbs or nouns.
4. "How much battery does the bathroom light have?" and "PMX110 battery level" name real entities, so the whole utterance goes to HA's conversation agent. "What time is it?", "what is tomorrow's weather?" and "tell me a joke" name no entity and are left to Xiaoai. The built-in agent understands only a limited set of fixed phrasings; for more natural device questions configure a conversation agent, sentence templates or the right exposed entities in HA.

Choose one of three modes in **Settings → Devices & services → Xiaoai Voice → Configure** (the default is Selective takeover):

| Mode | Behaviour |
| --- | --- |
| Selective takeover | Only utterances naming a known HA entity/alias go to HA. Only a valid HA reply triggers serial stop-then-speak; if HA returns error, empty text or times out, the speaker is untouched and Xiaoai's native answer continues |
| Full takeover | Every utterance goes to HA's conversation agent and gets a reply; if HA does not understand, say explicitly "这个指令我还不认识。" |
| Silent takeover | Every utterance still goes to HA, but the bridge neither speaks nor replies |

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

Speaker tests and spoken replies choose the correct Mi Home Play Text action for the hardware model: Xiaomi Sound Pro (`L17A`) uses service 7 and Xiaoai Speaker Play Enhanced (`L05C`) uses service 5 (fixed in 0.5.3). Starting with 0.15.0, **Selective takeover** does not touch the speaker until HA returns a valid answer, then stops playback serially before reading the reply with Play Text; HA failures cause no replay or preemption. **Full and Silent takeover** keep the 0.13.0 path where early preemption overlaps with Play Text and replies do not wait for the cloud acknowledgement. Where speaking must fall back to UBUS TTS, the integration still waits for preemption to settle first. The background watchdog checks real playback state and tries fallback interruption methods when needed. If the device rejects speaking, the fallback channel is tried and failure is reported honestly instead of showing a false success.

Action commands also no longer wait a fixed 0.5 seconds after the service returns. The integration checks the Home Assistant state every 30 milliseconds and continues to the reply as soon as the target state is reached. Only a slow device waits until the original 0.5-second limit, and the reply then honestly reports “not sure yet” or “not connected”. Execution confirmation is kept without making lights and switches that are already in the target state wait needlessly.

A service `xiaoai_voice.say` is also provided so automations can make the speaker announce a piece of text.

## FAQ

**Do I have to give it my account password?**
No. You can simply scan the QR code and confirm on your phone, or choose account-and-password sign-in in the dialog. Either credential is used only to obtain a token from Xiaomi; the password is never stored. Tokens are stored only in your own Home Assistant configuration and are never uploaded anywhere else.

**The QR code is not recognized / sign-in does not finish. What should I try?**
Make sure you are scanning the image returned by Xiaomi's official endpoint, not the old QR that re-encoded a link (fixed in 0.4.1). On a Xiaomi phone, try Settings → Mi Account, or your system camera. If one app cannot read it, try another scanner or close the dialog and use account-and-password sign-in.

**Will it interrupt Xiaoai's native answer?**
Selective takeover never preempts. The bridge waits for a valid HA answer before stopping playback and reading HA's reply through the speaker. If the utterance names no HA entity, or HA returns an error, empty text or times out, the bridge leaves the speaker untouched and the native answer continues. Full and Silent takeover still preempt early. Actual stop and playback behaviour varies with model, firmware and Xiaomi's cloud.

**How does it know which device I mean?**
It parses neither actions nor categories such as weather, time or general knowledge. In Selective takeover it checks only the utterance against names, aliases and trailing entity-name fragments in the Home Assistant entity registry; a hit forwards the whole utterance to HA's conversation agent, which decides which device to control or whether to answer. Renaming an entity or adding an alias updates the filter hint without changing the integration; what can actually be controlled depends on which entities you expose to Assist.

**How often does it poll?**
Starting with 0.13.10, only speakers whose **收音 · speaker name** switch is on are polled, with a combined ceiling of about **3 lightweight conversation-history requests per second**. A speaker with normal quota polls about once per second; a low-quota speaker is slowed **individually**, without delaying the others. Production measurements showed three speakers on one account returning different `X-Rate-Limit-Remaining` values: two were persistently low while one stayed at 30–31, so quota pacing is per speaker. **For a speaker reporting 27 or below, its interval slows to 2 seconds; at 17 or below, 3 seconds; at 8 or below, 4 seconds (0.25 requests/second); a missing quota header conservatively uses 2 seconds for that speaker.** As its readings recover, it speeds up individually along the same table. Combined traffic still never exceeds 3 requests/second.

HTTP 429 is also **isolated to the speaker that received it**: its first pause is 300 seconds, and a repeat after that cooldown pauses it for up to 600 seconds, while other speakers keep polling. After the cooldown that speaker recovers gradually according to its own remaining-quota readings; it does not wait for every speaker to refill. Its penalty level clears only after 60 seconds of consecutive healthy polling. Ordinary timeouts or parse failures likewise make **only that speaker back off independently** (0.5, 1, 2, 4, up to 5 seconds). These are unofficial endpoints; use them at your own discretion.

**Will commands spoken during a cooldown be executed later when polling resumes?**
No. Starting with 0.15.1, a pending cloud record older than 15 seconds is only marked as seen and is never executed. If a speaker goes more than 30 seconds between successful polls (for example during a 429 cooldown or a long network outage), the entire first batch after recovery is used only to rebuild the baseline; this also covers old records without a timestamp. New real-time commands spoken after recovery are still executed once.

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
