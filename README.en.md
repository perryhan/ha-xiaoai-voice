# Xiaoai Voice Bridge (小爱语音桥)

Turn what you say to your Xiaomi Xiaoai smart speaker into real Home Assistant actions — and have the speaker read HA's reply back to you.

Say **"Xiaoai, turn on the living room light"** to the speaker in your living room. Instead of blindly forwarding to Mi Home, Home Assistant handles the command directly using its own entities and replies through the Xiaoai speaker you choose.

- **One QR scan to set up.** No token pasting, no YAML.
- **A pure integration that runs inside Home Assistant.** No add-on, no external bridge process or script — as long as HA can reach Xiaomi cloud.
- Works with **all lights, switches, covers, fans and climate entities** in HA, matched by their names or aliases.
- Anything it cannot map to a device (e.g. "what time is it?") is delegated to Home Assistant's Assist.

> Unofficial: this integration talks to Xiaomi cloud endpoints that are not publicly documented. It is a personal hobby project, not affiliated with Xiaomi or Home Assistant. The endpoints may change or break at any time.

## Installation (HACS custom repository)

1. In HACS → **Integrations** → top-right **⋮ → Custom repositories** → paste `https://github.com/perryhan/ha-xiaoai-voice`, category **Integration** → Add.
2. Search for **Xiaoai Voice / 小爱语音桥** in HACS, install it and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Xiaoai Voice**. Scan the QR code shown in the dialog with the 「小爱音箱」 app or your phone camera, confirm the login on your phone, then press **Submit** in the dialog (you may press it before scanning; HA will wait for the scan and continue automatically).

> Not in the HACS default store yet — install it as a custom repository for now.

## Usage

1. Name your devices (or give them aliases) in Home Assistant, e.g. a light called "Living room light".
2. Say to Xiaoai: **"Xiaoai, turn on the living room light"** / **"turn off the humidifier"**.
3. A vague command such as "turn on the light" without naming a device gets a follow-up question.
4. Simple questions like "what time is it?" are answered; other questions are handed to HA Assist.

Choose one of three modes in **Settings → Devices & services → Xiaoai Voice → Configure**:

| Mode | Behaviour |
| --- | --- |
| Listen only | Log what was heard; never interrupt or reply (debug) |
| Respond to named devices only (default, recommended) | Only take over commands that name a light / switch / cover / fan / climate in HA; everything else stays with Xiaoai |
| Take over all commands | Handle every command in HA and reply — music and alarms included, use with care |

In the same dialog you can pick which Xiaoai speaker should speak the replies. All Xiaoai speakers on the account are discovered automatically.

A service `xiaoai_voice.say` is also provided so automations can make the speaker announce a piece of text.

## FAQ

**Do I have to give it my account password?**
No. Scan the QR code and confirm on your phone. Tokens are stored only in your own Home Assistant configuration and are never uploaded anywhere else.

**Will it interrupt Xiaoai's native answer?**
It tries to stop the native answer through a Xiaomi cloud call and then asks the speaker to read HA's answer via Mi Home. Behaviour differs by model and firmware: some models only play HA's reply, others may let you hear part of the native answer first or cannot be stopped at all.

**How does it know which device I mean?**
Every phrase is matched against the names and aliases in the Home Assistant entity registry (only light, switch, cover, fan and climate domains are handled). Rename an entity or add an alias in HA and the integration picks it up — nothing is hard-coded.

**How often does it poll?**
About 10 lightweight conversation-history requests per second by default. These are unofficial endpoints; use at your own discretion.

**Will my tokens appear in the logs?**
No. Tokens are never logged, and the repository contains no account, key or device IDs.

**Does it need an add-on or an external service?**
No. The integration runs inside the Home Assistant process; it only needs outbound access to Xiaomi cloud.

**Can it work completely offline / locally?**
No, it relies on Xiaomi's cloud conversation records and TTS.

## Uninstall

Remove it in HACS, or delete the Xiaomi Voice integration entry in Devices & services and restart. No background service is left behind.

## License

MIT
