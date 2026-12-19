# Xiaoai Voice Bridge (小爱语音桥)

Turn what you say to your Xiaomi Xiaoai smart speaker into real Home Assistant actions — and have the speaker read HA's reply back to you.

Say **"Xiaoai, turn on the living room light"** to the speaker in your living room. Instead of blindly forwarding to Mi Home, Home Assistant handles the command directly using its own entities and replies through the Xiaoai speaker you choose.

- **Sign in by QR or Xiaomi account and password.** No token pasting, no YAML. A confirmed QR scan finishes automatically.
- **A pure integration that runs inside Home Assistant.** No add-on, no external bridge process or script — as long as HA can reach Xiaomi cloud.
- Works with **all lights, switches, covers, fans and climate entities** in HA, matched by their names or aliases.
- Anything it cannot map to a device (e.g. "what time is it?") is delegated to Home Assistant's Assist.

> Unofficial: this integration talks to Xiaomi cloud endpoints that are not publicly documented. It is a personal hobby project, not affiliated with Xiaomi or Home Assistant. The endpoints may change or break at any time.

## Installation

### Home Assistant 2026.12 and newer (built-in Marketplace)

1. Open **Marketplace → Browse → Add from GitHub link** (top right) and paste `https://github.com/perryhan/ha-xiaoai-voice`.
2. The first time you use Marketplace you must accept the risk notice. Adding a custom repository also requires connecting GitHub as prompted (open `https://github.com/login/device`, enter the one-time code and authorize). This is a requirement of Home Assistant's official Marketplace; it only reads public information and never gives this integration access to your GitHub account.
3. Find **Xiaoai Voice (小爱语音桥)** in the list, install it and restart Home Assistant.
4. **Settings → Devices & services → Add integration → Xiaoai Voice** and choose a sign-in method:
   - **QR sign-in (recommended)**: the dialog shows the official Xiaomi login QR image. Follow Xiaomi's tip (on a Xiaomi phone, open Settings → Mi Account → scan) or use another scanner, then confirm on the phone. The integration polls the login status; **after confirmation it exchanges the token and finishes automatically — no manual submit**.
   - **Account and password**: enter your Xiaomi account (phone number, email or Mi ID) and password. The password is used only for this sign-in and is not stored. If Xiaomi asks for SMS/email two-factor verification or an image captcha, the dialog asks you to use QR sign-in instead.

> This repository is not in the Marketplace default catalog yet, so for now use the **Add from GitHub link** custom-repository entry.

### Older Home Assistant releases (HACS custom repository)

1. In HACS → **Integrations** → top-right **⋮ → Custom repositories** → paste `https://github.com/perryhan/ha-xiaoai-voice`, category **Integration** → Add.
2. Search for **Xiaoai Voice / 小爱语音桥** in HACS, install it and restart Home Assistant.
3. Add the integration and scan the QR code as described in step 4 above.

## Usage

1. Name your devices (or give them aliases) in Home Assistant, e.g. a light called "Living room light".
2. Say to Xiaoai: **"Xiaoai, turn on the living room light"** / **"turn off the humidifier"**.
3. A vague command such as "turn on the light" without naming a device gets a follow-up question.
4. Simple questions like "what time is it?" are answered; other questions are handed to HA Assist.

Choose one of three modes in **Settings → Devices & services → Xiaoai Voice → Configure** (the default is Selective takeover):

| Mode | Behaviour |
| --- | --- |
| Selective takeover | Only take over commands that map to a light / switch / cover / fan / climate in HA; everything else stays with Xiaoai |
| Full takeover | Handle every command in HA and reply, including questions passed to HA Assist |
| Silent takeover | Still execute recognised commands, but never speak a reply |

In the same dialog you can pick which Xiaoai speaker should speak the replies and which speakers it should listen to. All Xiaoai speakers on the account are discovered automatically; speakers with the same name are numbered and mapped to their own device IDs. Old entries saved as `observe` are treated as Silent takeover.

### Automatic voice-control dashboard (0.7.0+)

After you add Xiaoai Voice and finish signing in, version 0.7.0 and newer automatically creates a standard, editable dashboard in the left sidebar called **语音控制** ("Voice control"), with the **小爱语音桥 / Xiaoai Voice Bridge** card already placed inside. Open it and choose speakers, change the mode or test a speaker right away — no need to create a dashboard, enter edit mode or search for the card manually. You can still edit it and rearrange or resize the card like any normal dashboard. The built-in **Overview** is a generated dashboard and does not accept custom cards, which is why the integration creates its own standard dashboard.

Existing installations that already have this card on any dashboard keep their layout and no second page is created; older installations without the card get one automatically after upgrading. If `voice-control` is already used by other content, the integration falls back to another path such as `xiaoai-voice` without overwriting anything. Setup is recorded once it succeeds or finds an existing card; **if you deliberately delete the auto-created page it will not be recreated**. To add it manually, open any editable dashboard → **Edit → Add card** → search for **小爱语音桥** (YAML type `custom:xiaoai-voice-card`). The card has three independently collapsible sections (their open/closed state is remembered):

- **Listen and reply**: the checkboxes choose which online speakers to listen to; the radio buttons choose which one speaks the replies. They are independent — for example, listen only to the living-room Sound Pro but reply through Xiaoai Play Enhanced. The replying speaker does not have to be in the listening list. By default every online speaker listens and the first online speaker replies. Only the selected listening speakers are polled.
- **Mode**: a Chinese radio choice for Selective takeover, Full takeover or Silent takeover. Silent takeover still recognises and executes commands — it just does not speak a reply.
- **Test each speaker**: every online speaker has its own “试音” button. It reads that speaker's own UI label aloud (so two speakers with the same name can be told apart), and the result is shown on that row.

Speaker tests and spoken replies choose the correct Mi Home Play Text action for the hardware model: Xiaomi Sound Pro (`L17A`) uses service 7 and Xiaoai Speaker Play Enhanced (`L05C`) uses service 5 (fixed in 0.5.3). Cloud acceptance is followed by a check of the device's execution result; if the device rejects the action, the fallback channel is tried, and a failure is reported honestly instead of showing a false success.

After changing the listening speakers, reply speaker or mode, click **保存并应用** at the bottom of the card. Wait for the reload confirmation. Settings saved from the 0.5.x sidebar are kept and take effect without reconfiguration.

A service `xiaoai_voice.say` is also provided so automations can make the speaker announce a piece of text.

## FAQ

**Do I have to give it my account password?**
No. You can simply scan the QR code and confirm on your phone, or choose account-and-password sign-in in the dialog. Either credential is used only to obtain a token from Xiaomi; the password is never stored. Tokens are stored only in your own Home Assistant configuration and are never uploaded anywhere else.

**Why am I seeing another QR code when the integration is already added?**
Starting with 0.6.1 the integration allows only one config entry. If one already exists, Home Assistant stops the duplicate add before opening a sign-in dialog, so you are not asked to scan again. To review or change the existing instance, open **Settings → Devices & services → Xiaoai Voice**.

**The QR code is not recognized / sign-in does not finish. What should I try?**
Make sure you are scanning the image returned by Xiaomi's official endpoint, not the old QR that re-encoded a link (fixed in 0.4.1). On a Xiaomi phone, try Settings → Mi Account, or your system camera. If one app cannot read it, try another scanner or close the dialog and use account-and-password sign-in.

**Will it interrupt Xiaoai's native answer?**
It tries to stop the native answer through a Xiaomi cloud call and then asks the speaker to read HA's answer via Mi Home. Behaviour differs by model and firmware: some models only play HA's reply, others may let you hear part of the native answer first or cannot be stopped at all.

**How does it know which device I mean?**
Every phrase is matched against the names and aliases in the Home Assistant entity registry (only light, switch, cover, fan and climate domains are handled). Rename an entity or add an alias in HA and the integration picks it up — nothing is hard-coded.

**How often does it poll?**
By default all listening speakers share a budget of about 10 lightweight conversation-history requests per second, and only the speakers selected in the control card are polled. The budget is shared fairly: **with a single speaker, it gets the whole budget and responds fastest**; with several speakers, each one is polled less often, but total requests do not grow with the speaker count. The card shows the estimated polling period for the current selection. If one speaker times out, fails or is rate-limited, **only that speaker backs off independently** (0.5, 1, 2, 4, up to 5 seconds), while healthy speakers keep polling. If the cloud explicitly returns `Retry-After`, that delay is respected up to 60 seconds. A failed speaker returns to the normal pace after recovery. These are unofficial endpoints; use at your own discretion.

**Will restarting Home Assistant re-run old commands?**
No. Since 0.4.6, every startup or reload treats existing conversation history as a read-only baseline and never executes it; only commands that appear afterward are handled. Late-arriving records from before the restart are also rejected by timestamp. If you are on 0.4.5 or older, restarting or saving integration options may re-run recent history commands — please upgrade to 0.4.6.

**Will my tokens appear in the logs?**
No. Tokens are never logged, and the repository contains no account, key or device IDs.

**Does it need an add-on or an external service?**
No. The integration runs inside the Home Assistant process; it only needs outbound access to Xiaomi cloud.

**Why does adding a custom repository ask me to connect GitHub?**
Home Assistant's built-in Marketplace only needs the GitHub connection to add custom repositories and fetch their updates; browsing and installing from the default catalog works without GitHub. If you are on an older release, HACS' **Custom repositories** flow is the alternative.

**Can it work completely offline / locally?**
No, it relies on Xiaomi's cloud conversation records and TTS.

## Uninstall

Remove it in Marketplace / HACS, or delete the Xiaoai Voice integration entry in Devices & services and restart. No background service is left behind.

## License

MIT
