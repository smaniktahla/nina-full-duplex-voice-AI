# Nina kiosk client

Runs Nina on the kitchen kiosk as a boot-time service instead of a browser tab: it streams the microphone to the Nina voice server and plays the speech that comes
back. Same WebSocket protocol as the web page (`live/static/index.html`); the server still decides when Nina is asleep or awake and matches the wake word.
Single file `nina_kiosk.py` (numpy, sounddevice, aiohttp), no UI, reconnects forever, drops the first 2.5 s of every microphone start (the capture device's resume burst
is fully clipped).

**Install on the kiosk (Linux, PipeWire):**
1. `python3 -m venv ~/nina-kiosk/venv && ~/nina-kiosk/venv/bin/pip install -r requirements.txt`; clone this repo to `~/nina-kiosk/src`.
2. `~/.config/nina-kiosk/config.json` from `config.example.json`, and the service token in `~/.config/nina-kiosk/service_token` (chmod 600). The token is a secret: it is
   `~/.config/nina/service_token` on the voice server and grants app access (never admin). Pin the server certificate with `cert_sha256`.
3. **Required in practice:** `pipewire-echo-cancel.conf` (WebRTC echo cancellation, noise suppression, gain control), restart PipeWire, and name `nina_ec_source` / `nina_ec_sink` in config.json. Measured on the kitchen kiosk: the raw microphone's noise floor (-37 dBFS) is above the server's fixed speech threshold (-40 dBFS), so utterance boundaries are never seen and the wake phrase never matches; the cleaned microphone sits at -67 dBFS and matched "Hey Nina" 4 of 4 through the server's real wake decoder (raw: 4 of 8, with spurious fragments).
   For a dedicated kiosk, use `wpctl status` and `wpctl inspect <node-id>` to find the physical `node.name` values. Set the optional capture and playback targets in the PipeWire configuration to bind the filter to those devices. For HDMI, confirm PipeWire exposes the monitor as a sink under the same user account running Nina. Use `mic_gain: 1.0` when trying WebRTC automatic gain control, then test wake and interruption at the normal speaking distance.
4. `nina-kiosk.service` to `~/.config/systemd/user/`, `systemctl --user enable --now nina-kiosk.service`, `loginctl enable-linger $USER`.
`nina_kiosk.py --devices` lists audio devices; `--debug` logs transcripts. Tests: `tests/test_kiosk_client.py` (no audio hardware needed).

Update a kiosk: `scripts/deploy_kiosk_client.sh [ssh-host] [git-ref]` (default host `kiosk`, ref `origin/main`) fetches the repo on the kiosk and restarts the service.
If the microphone callback stops for 15 s (PipeWire restarted, device lost) the client exits and systemd restarts it.


Timer alarms: the client handles Nina's `timer_alarm` messages and mixes a repeating
three-tone alarm into the speaker stream until the server sends `active: false`.
Say "Nina, stop the timer" or tap Dismiss timer on the kiosk countdown to stop it.
Speech interruption does not dismiss the alarm. Volume and ducking still apply.
Disconnect clears local playback; the server restores an undismissed alarm on reconnect.

## Dashboard topics

Set `screen` in the kiosk client config to the screen's exact Browser Mod ID.
On the Nina server, include that ID in the existing `NINA_ROUTE_SCREENS` map.
For example, `{"named":{"office":"office_kiosk"},"peers":{}}` recognizes
`office_kiosk` from a service-token client. Browser voice clients can use a
configured peer IP mapping.

Nina sends completed utterances from mapped screens to Dashboard Manager via
Home Assistant's `script.dashboard_show_for_utterance` service. For a
display-only request Nina checks the kiosk's Browser Mod path sensor before
confirming the dashboard opened. Update both Nina and Dashboard Manager to
enable the acknowledgment. Configure topics like `weather, forecast` and
`kuma, server uptime` in Dashboard Manager.

## Waking the screen

If the machine runs the `kiosk-camera-wake` screen controller (see `kiosk-host/`), the client pings its loopback
`/wake` endpoint so a blanked screen lights up and stays lit while Nina is in use: on "Hey Nina", on each
conversation turn (at most every 3 s) and every 20 s while a timer alarm rings. Set `screen_wake_url`
(default `http://127.0.0.1:8777/wake`); an empty string turns it off. A missing controller is ignored.
