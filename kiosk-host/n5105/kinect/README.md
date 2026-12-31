# Kinect capture service (kitchen kiosk)

Source of what runs on the kitchen kiosk, kept here so it is no longer only on the machine. Install under `~/nina-kinect/` (the `stream`
binary is built from `stream.cpp` against libfreenect2 and is not committed); `kinect-watchdog.py` goes to `/usr/local/bin/`, the two units to `/etc/systemd/system/`.

* `stream_http.py` serves the newest RGB frame on port 8768: `/snapshot.jpg` and `/health` (JSON, 503 when the newest frame is over 2 s old)
  for loopback and for hosts listed in `NINA_AUTHORIZED_HOSTS` (empty by default: loopback only); `/detect.mjpeg` is loopback only.
  Frames live in memory only; nothing is written to disk.
* `snapshot` is the one-line wrapper Nina's server runs over SSH, so the camera is never exposed to the LAN.
* `kinect-watchdog.py` restarts capture or the echo-cancelled mic after a USB re-enumeration.
