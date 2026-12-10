"""Phase 3: read-only system check. Reports what is wrong and the exact BARE command that fixes it; it never runs a fix itself
(a web page that shells out to install units or fetch files is more power than a settings page should have)."""
import asyncio, os, re, time
from . import core, probes

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # the running release's live/
STATE = lambda: os.path.expanduser(os.environ.get("NINA_STATE") or "~/.local/share/nina")
UNIT = "nina-voice"


def _c(id_, label, status, detail, fix=None):
    return {"id": id_, "label": label, "status": status, "detail": detail, "fix": fix}


async def _run(*argv, timeout=6):
    try:
        p = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
        return p.returncode, out.decode(errors="replace").strip()
    except Exception as e:                                           # noqa: BLE001
        return 127, "%s: %s" % (type(e).__name__, str(e)[:80])


async def check_cert():
    cert = os.path.join(HERE, "cert.pem")
    if not os.path.exists(cert):
        return _c("cert", "TLS certificate", "fail", "no cert.pem: browsers will refuse the microphone over plain http", "cd %s && ./gen_cert.sh" % HERE)
    rc, out = await _run("openssl", "x509", "-enddate", "-noout", "-in", cert)
    m = re.match(r"notAfter=(.+)", out)
    if rc or not m:
        return _c("cert", "TLS certificate", "warn", "present but its expiry could not be read")
    left = (time.mktime(time.strptime(m.group(1).replace("  ", " "), "%b %d %H:%M:%S %Y %Z")) - time.time()) / 86400
    if left < 0:
        return _c("cert", "TLS certificate", "fail", "expired %d days ago" % -left, "cd %s && ./gen_cert.sh   # then restart the service" % HERE)
    if left < 30:
        return _c("cert", "TLS certificate", "warn", "expires in %d days" % left, "cd %s && ./gen_cert.sh   # then restart the service" % HERE)
    return _c("cert", "TLS certificate", "ok", "valid for %d more days" % left)


def check_voice():
    f = os.path.join(HERE, "voices", "en_US-lessac-medium.onnx")
    if os.path.exists(f) and os.path.getsize(f) > 1000:
        return _c("voice", "Piper fallback voice", "ok", "present")
    return _c("voice", "Piper fallback voice", "warn", "missing (only needed if Kokoro cannot load)", "cd %s/voices && ./fetch_voices.sh" % HERE)


def check_admin():
    try:
        import auth
        users = auth.load_users()
    except Exception as e:                                            # noqa: BLE001
        return _c("admin", "Admin account", "warn", "could not read users (%s)" % type(e).__name__)
    if any(u.get("role") == "admin" for u in users.values()):
        return _c("admin", "Admin account", "ok", "%d account(s)" % len(users))
    return _c("admin", "Admin account", "fail", "no admin yet: the first person to open /login can claim it", None)


def check_files():
    bad = []
    for p in (core.household_path(), core.env_path(), os.path.join(os.path.expanduser(os.environ.get("NINA_AUTH_DIR", "~/.config/nina")), "users.json")):
        if os.path.exists(p) and (os.stat(p).st_mode & 0o077):
            bad.append(p)
    if bad:
        return _c("perms", "Private file permissions", "warn", "readable by others: " + ", ".join(os.path.basename(b) for b in bad), "chmod 600 " + " ".join(bad))
    return _c("perms", "Private file permissions", "ok", "all 600")


def check_config():
    st = core.state()
    miss = []
    if not st["secrets"]["HA_TOKEN"]["set"]:
        miss.append("Home Assistant token")
    if st["values"]["ha_url"] == core.household.DEFAULTS["ha_url"]:
        miss.append("Home Assistant URL (still the placeholder)")
    if not st["household_exists"]:
        miss.append("household.json (nothing saved yet)")
    return _c("config", "Connection settings", "warn" if miss else "ok", ("missing: " + ", ".join(miss)) if miss else "Home Assistant URL and token set")


async def check_service():
    rc, en = await _run("systemctl", "--user", "is-enabled", UNIT)
    rc2, act = await _run("systemctl", "--user", "is-active", UNIT)
    if en == "enabled" and act == "active":
        rc3, lg = await _run("loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger", "--value")
        if lg.strip() == "yes":
            return _c("service", "Systemd service", "ok", "enabled, active, and starts at boot (linger on)")
        return _c("service", "Systemd service", "warn", "running, but without linger it will not start at boot", "sudo loginctl enable-linger $USER")
    if en in ("", "disabled", "not-found") or "No such" in en or rc:
        return _c("service", "Systemd service", "warn", "not installed as a service (a reboot leaves voice down)",
                  "mkdir -p ~/.config/systemd/user && cp %s/ops/%s.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now %s" % (HERE, UNIT, UNIT))
    return _c("service", "Systemd service", "warn", "enabled=%s active=%s" % (en, act), "systemctl --user status %s" % UNIT)


def check_speaker():
    py = os.path.expanduser(os.environ.get("SPEAKER_PY", "~/venvs/speaker-eval/bin/python"))
    if os.environ.get("SPEAKER_ID", "on") == "off":
        return _c("speaker", "Speaker recognition", "ok", "turned off")
    return _c("speaker", "Speaker recognition", "ok" if os.path.exists(py) else "warn",
              "enrollment environment found" if os.path.exists(py) else "enrollment python not found at %s (voiceprints cannot be built)" % py)


async def run_all(session):
    llama, wake = await asyncio.gather(probes.llama(session, {}, {}), probes.wake(session, {}, {}))
    results = list(await asyncio.gather(check_cert(), check_service()))
    results += [check_voice(), check_admin(), check_files(), check_config(), check_speaker(),
                _c("llama", "Local model (llama-server)", "ok" if llama["ok"] else "fail", llama["detail"]),
                _c("wake", "Wake-word service", "ok" if wake["ok"] else "warn", wake["detail"])]
    worst = "fail" if any(r["status"] == "fail" for r in results) else "warn" if any(r["status"] == "warn" for r in results) else "ok"
    return {"overall": worst, "checks": results}
