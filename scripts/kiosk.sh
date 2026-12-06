#!/bin/bash
# Open Flight Tracker fullscreen on the round display.
# Wayland (Bookworm/Trixie labwc) and X11 are both attempted.
# Pi 4 / Trixie / Waveshare 4inch DSI LCD (C): Chromium drew a plain white
# page with GPU rendering on, so GPU and GPU compositing are off by default.
# Set FLIGHT_TRACKER_GPU=1 to turn them back on.
#
# 1.0.21 (white screen at a new location): Chromium opens a local start page
# (scripts/kiosk-boot.html) instead of the server URL. If the display server
# was not answering yet, Chromium used to show its own white error page, and
# Chromium does not reload that page while the unit has no network, which is
# exactly the case at a new location before Wi-Fi is set up. The start page
# needs no server or network and opens the radar or setup screen as soon as
# the server answers. A watchdog then restarts Chromium if the server is up
# but the round screen's page stops checking in (/api/kiosk/ping).
#
# 1.0.22 (white screen after the unit sits idle): Raspberry Pi OS can blank
# the panel after a few minutes with no touch (swayidle + wlopm). On this
# round DSI screen that blank often looks like a plain white page. With the
# output off, Chromium also treats the page as hidden and can stop its
# timers, so the 1.0.21 watchdog then killed the browser and left the
# desktop or a white Chromium frame on screen for several seconds. This
# build keeps the panel on, keeps those timers running, and if the browser
# must restart it does so at once on a dark start page, without exiting
# to systemd.
#
# 1.0.26 (white for about 30 seconds): the crashed page was still white on
# the Pi, because Chromium there follows the light desktop theme and
# --force-dark-mode does not change the crashed page with that theme. Now
# Chromium's own pages are pinned dark in its preferences, and a guard
# replaces a crashed or stuck radar tab in place, without closing the window.
#
# 1.0.27 (the radar page restarted every 49 minutes): the page's worker
# check-in never reached the server (a blob worker cannot resolve "/api/..."),
# so any 15 s pause in the page's own check-ins was taken for a crash. The
# worker now uses a full address, polls no longer pile up, the screen log
# says why check-ins stopped, and if the browser will not stay open under
# the guard it is opened without it.
#
# 1.0.25 (white for about 3 minutes, then the screen came back): when the
# radar page itself died (a crashed page shows as white in Chromium), the
# watchdog needed 90 s without a check-in plus three 10 s checks, then a
# browser restart, about 2 to 3 minutes of white. A worker in the page also
# kept checking in while the page itself was stuck, so a stuck page was never
# restarted at all. Now the page checks in every 3 s, the watchdog checks
# every 2 s, and a page that has gone silent while its browser is still open
# is restarted after about 15 to 20 s. Desktop screen blanking is checked on every
# pass (it can start after the kiosk does), the panel is switched back on if
# anything powers it off, Chromium draws its own pages (crash, error, new
# window) dark, and every restart and its cause goes to the screen log on the
# setup page.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
url="${FLIGHT_TRACKER_URL:-http://127.0.0.1:8741/?kiosk=1}"
boot_page="${FLIGHT_TRACKER_BOOT_PAGE:-${here}/scripts/kiosk-boot.html}"
watchdog="${FLIGHT_TRACKER_WATCHDOG:-1}"
watch_grace="${FLIGHT_TRACKER_WATCHDOG_GRACE:-40}"
watch_stale="${FLIGHT_TRACKER_WATCHDOG_STALE:-}"
watch_hang="${FLIGHT_TRACKER_WATCHDOG_HANG:-90}"
watch_every="${FLIGHT_TRACKER_WATCHDOG_EVERY:-2}"
watch_misses="${FLIGHT_TRACKER_WATCHDOG_MISSES:-2}"
keep_open="${FLIGHT_TRACKER_KEEP_OPEN:-1}"
config="${FLIGHT_TRACKER_CONFIG:-/etc/flight-tracker/config.json}"
wait_seconds="${FLIGHT_TRACKER_DISPLAY_WAIT:-40}"
health_url="${FLIGHT_TRACKER_HEALTH_URL:-http://127.0.0.1:8741/api/health}"
health_wait="${FLIGHT_TRACKER_HEALTH_WAIT:-90}"
uid="$(id -u)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/${uid}}"
# Chromium logs "Failed to connect to the bus" when no session bus address is
# set. Point it at the user bus when that socket exists.
if [[ -z "${DBUS_SESSION_BUS_ADDRESS:-}" && -S "${XDG_RUNTIME_DIR}/bus" ]]; then
  export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
fi

chrome=""
for candidate in chromium chromium-browser chromium-browser-stable google-chrome google-chrome-stable; do
  if command -v "$candidate" >/dev/null 2>&1; then
    chrome="$candidate"
    break
  fi
done
if [[ -z "$chrome" ]]; then
  echo "Chromium is not installed." >&2
  exit 1
fi

have_display() {
  [[ -S "${XDG_RUNTIME_DIR}/wayland-0" || -n "${DISPLAY:-}" || -S /tmp/.X11-unix/X0 ]]
}

# If the compositor is not up yet, do not fall through to a missing X11
# display. Exit so systemd can try again once labwc is running.
displayed=0
for _ in $(seq 1 "$wait_seconds"); do
  if have_display; then
    displayed=1
    break
  fi
  sleep 1
done
if [[ "$displayed" -eq 0 ]]; then
  echo "The desktop session is not up yet." >&2
  exit 1
fi

# After a power loss Chromium can refuse to start (stale SingletonLock) or
# show the "Restore pages?" / start page instead of the radar. Clear those.
# 1.0.26: also pin Chromium's own pages (crashed page, error page, new
# window) to the dark scheme with the plain built-in theme. On Raspberry Pi
# OS Chromium follows the desktop (GTK) theme, which is light, and with that
# theme --force-dark-mode does not darken the crashed page: it stayed white.
chrome_config="${XDG_CONFIG_HOME:-$HOME/.config}"
case "$chrome" in
  google-chrome*) own_profile="google-chrome" ;;
  *) own_profile="chromium" ;;
esac
for profile in chromium chromium-browser google-chrome; do
  dir="${chrome_config}/${profile}"
  if [[ "$profile" == "$own_profile" ]]; then
    mkdir -p "$dir/Default" 2>/dev/null || true
  fi
  [[ -d "$dir" ]] || continue
  rm -f "$dir/SingletonLock" "$dir/SingletonSocket" "$dir/SingletonCookie"
  pref="$dir/Default/Preferences"
  if [[ -d "$dir/Default" ]] && command -v python3 >/dev/null 2>&1; then
    python3 - "$pref" << 'PY' || true
import json, os, sys
path = sys.argv[1]
data = {}
if os.path.exists(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
changed = False

def section(parent, key):
    global changed
    value = parent.get(key)
    if not isinstance(value, dict):
        value = {}
        parent[key] = value
        changed = True
    return value

def pin(parent, key, value):
    global changed
    if parent.get(key) != value:
        parent[key] = value
        changed = True

profile = section(data, "profile")
pin(profile, "exited_cleanly", True)
pin(profile, "exit_type", "Normal")
# Dark color scheme (2) and the built-in theme instead of the desktop's.
theme = section(section(data, "browser"), "theme")
pin(theme, "color_scheme", 2)
pin(theme, "color_scheme2", 2)
ext_theme = section(section(data, "extensions"), "theme")
pin(ext_theme, "system_theme", 0)
pin(ext_theme, "use_system", False)
if not changed:
    sys.exit(0)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump(data, handle)
os.replace(tmp, path)
PY
  fi
done

health_ok() {
  python3 - "$health_url" << 'PY'
import sys, urllib.error, urllib.request
url = sys.argv[1]
try:
    with urllib.request.urlopen(url, timeout=1) as response:
        sys.exit(0 if getattr(response, "status", 200) == 200 else 1)
except Exception:
    sys.exit(1)
PY
}

# Do not open Chromium until the local display server answers. Otherwise it
# stays on "This site can't be reached" (or the desktop) and never reloads.
if [[ "$health_wait" != "0" ]]; then
  healthy=0
  for _ in $(seq 1 "$health_wait"); do
    if health_ok; then
      healthy=1
      break
    fi
    sleep 1
  done
  if [[ "$healthy" -eq 0 ]]; then
    # 1.0.16 exited here, so Chromium never opened and the panel stayed
    # white (compositor/backlight only) after an OTA when /api/health was
    # late or the display server was still waiting for network-online.
    # Open the screen anyway. The local start page keeps checking and opens
    # the display as soon as the server answers.
    echo "The display server is not answering at ${health_url}; opening the screen anyway so it can retry." >&2
  fi
fi

args=(
  --kiosk
  --noerrdialogs
  --disable-infobars
  --disable-session-crashed-bubble
  --hide-crash-restore-bubble
  --no-first-run
  --no-default-browser-check
  --disable-features=TranslateUI,IntensiveWakeUpThrottling,CalculateNativeWinOcclusion
  --disable-background-timer-throttling
  --disable-backgrounding-occluded-windows
  --disable-renderer-backgrounding
  --default-background-color=0xFF050607
  --force-dark-mode
  --check-for-update-interval=31536000
  --autoplay-policy=no-user-gesture-required
  --password-store=basic
  --touch-events=enabled
)
if [[ "${FLIGHT_TRACKER_GPU:-0}" != "1" ]]; then
  args+=(--disable-gpu --disable-gpu-compositing)
fi

if [[ -S "${XDG_RUNTIME_DIR}/wayland-0" ]]; then
  export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
  args+=(--ozone-platform=wayland --enable-features=UseOzonePlatform)
  # Rotate the panel (display.rotation, default 270 for the 4inch DSI LCD C).
  # kanshi normally does this at login; this covers a missing kanshi config.
  if command -v wlr-randr >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
    read -r out_name transform < <(python3 "$here/server/display_setup.py" --config "$config" --print-transform 2>/dev/null || echo "DSI-1 270") || true
    if [[ "$out_name" =~ ^[A-Za-z0-9_.-]+$ && "$transform" =~ ^(normal|90|180|270)$ ]]; then
      wlr-randr --output "$out_name" --transform "$transform" || echo "wlr-randr could not rotate ${out_name}." >&2
    fi
  fi
else
  export DISPLAY="${DISPLAY:-:0}"
  if command -v xset >/dev/null 2>&1; then
    xset s off || true
    xset -dpms || true
    xset s noblank || true
  fi
fi

# Keep the panel powered on while the kiosk is running. raspi-config Screen
# Blanking starts swayidle, which runs wlopm --off after about 10 minutes
# with no touch. That power-off is what shows as a white screen on this DSI
# panel. Pausing swayidle is reversed when the kiosk exits; the user's
# setting is not changed.
# 1.0.25: 1.0.22 looked for swayidle once, when the kiosk started. The kiosk
# service can start before the desktop runs its autostart, so swayidle was
# often not running yet and was never paused. keep_panel_on now runs on every
# watchdog pass: it pauses any swayidle of this user and turns the panel back
# on if anything powered it off.
blanking_paused=0
paused_pids=" "
keep_panel_on() {
  local pid state
  if command -v pgrep >/dev/null 2>&1; then
    for pid in $(pgrep -u "$uid" -x swayidle 2>/dev/null || true); do
      state="$(awk '{print $3}' "/proc/${pid}/stat" 2>/dev/null || true)"
      [[ "$state" == "T" || "$state" == "t" ]] && continue
      if kill -STOP "$pid" 2>/dev/null; then
        blanking_paused=1
        if [[ "$paused_pids" != *" ${pid} "* ]]; then
          paused_pids="${paused_pids}${pid} "
          echo "Paused desktop screen blanking (swayidle ${pid}) while the kiosk is on." >&2
          record_kiosk_event "blanking-paused"
        fi
      fi
    done
  fi
  if [[ -n "${WAYLAND_DISPLAY:-}" ]] && command -v wlopm >/dev/null 2>&1; then
    if wlopm 2>/dev/null | awk '$2 == "off" { found = 1 } END { exit found ? 0 : 1 }'; then
      wlopm --on '*' >/dev/null 2>&1 || true
      echo "The screen had been powered off; turned it back on." >&2
      record_kiosk_event "panel-off"
    fi
  fi
}
pause_screen_blanking() {
  if [[ -n "${WAYLAND_DISPLAY:-}" ]] && command -v wlopm >/dev/null 2>&1; then
    wlopm --on '*' >/dev/null 2>&1 || true
  fi
  keep_panel_on
}
resume_screen_blanking() {
  if [[ "$blanking_paused" -eq 1 ]]; then
    pkill -CONT -u "$uid" -x swayidle >/dev/null 2>&1 || true
    blanking_paused=0
    paused_pids=" "
  fi
}

# 1.0.25: a plain dark desktop behind Chromium while the kiosk runs, so the
# second or two between closing and reopening the browser is dark, not the
# desktop picture. Only when swaybg is installed; nothing is changed otherwise.
backdrop_pid=""
start_backdrop() {
  [[ -n "${WAYLAND_DISPLAY:-}" ]] || return 0
  [[ "${FLIGHT_TRACKER_BACKDROP:-1}" != "0" ]] || return 0
  command -v swaybg >/dev/null 2>&1 || return 0
  swaybg -c '#050607' -m solid_color >/dev/null 2>&1 &
  backdrop_pid=$!
}
stop_backdrop() {
  [[ -n "$backdrop_pid" ]] && kill "$backdrop_pid" 2>/dev/null || true
  backdrop_pid=""
}

# Tell the display server the browser was restarted, so the setup page can
# show it. Failures are ignored; a missing server must not block the screen.
record_kiosk_event() {
  local reason="$1" detail="${2:-}"
  command -v python3 >/dev/null 2>&1 || return 0
  python3 - "$health_url" "$reason" "$detail" << 'PY' >/dev/null 2>&1 || true
import json, sys, urllib.error, urllib.request
health, reason, detail = sys.argv[1], sys.argv[2], sys.argv[3]
event = health.rsplit("/", 1)[0] + "/kiosk/event" if health.endswith("/api/health") else "http://127.0.0.1:8741/api/kiosk/event"
data = json.dumps({"reason": reason, "detail": detail}).encode()
req = urllib.request.Request(event, data=data, method="POST", headers={"Content-Type": "application/json"})
try:
    urllib.request.urlopen(req, timeout=2).read()
except Exception:
    pass
PY
}

# Start on the local page so a late server never leaves Chromium on its own
# error page. Fall back to the server URL if the file is missing.
start_url="$url"
if [[ -n "$boot_page" && -f "$boot_page" ]] && command -v python3 >/dev/null 2>&1; then
  start_url="$(python3 -c 'import sys, urllib.parse
from pathlib import Path
page = Path(sys.argv[1]).resolve().as_uri()
print(page + "?next=" + urllib.parse.quote(sys.argv[2], safe=":/?="))' "$boot_page" "$url" 2>/dev/null || printf '%s' "$url")"
fi

# ok: the page checked in recently. unknown: the server is down, busy, or
# too old to say. crashed: neither the page nor its worker has checked in
# (a crashed, white or error page). stuck: the worker still checks in but the
# page itself has not for watch_hang seconds. busy: the page is late but its
# worker is alive; give it until watch_hang.
kiosk_state() {
  python3 - "$health_url" "$watch_stale" "$watch_hang" << 'PY'
import json, sys, urllib.request
url, stale, hang = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
try:
    with urllib.request.urlopen(url, timeout=3) as response:
        body = json.loads(response.read(262144).decode("utf-8"))
except Exception:
    print("unknown")
    sys.exit(0)
if not isinstance(body, dict) or body.get("ok") is not True or "kioskAge" not in body:
    print("unknown")
    sys.exit(0)
age = body.get("kioskAge")
worker = body.get("kioskWorkerAge")
if age is not None and float(age) <= stale:
    print("ok")
elif age is not None and float(age) > hang:
    print("stuck" if worker is not None and float(worker) <= stale else "crashed")
elif worker is not None and float(worker) <= stale:
    print("busy")
else:
    print("crashed")
PY
}

# Restart Chromium in this process. Exiting for systemd adds a multi-second
# gap where the desktop (often a light or white frame) is on screen.
# 1.0.26: Chromium runs under scripts/kiosk_guard.py, which talks to it over
# a private pipe (no network port). When the radar tab crashes or stops
# answering, the guard opens a fresh dark radar tab in the same window and
# closes the broken one, within about a second for a crash. The window never
# closes, so neither the crashed page nor the desktop is shown. The watchdog
# below stays as the backup. FLIGHT_TRACKER_GUARD=0 turns the guard off.
guard="${here}/scripts/kiosk_guard.py"
event_url="${health_url%/api/health}/api/kiosk/event"
[[ "$health_url" == */api/health ]] || event_url="http://127.0.0.1:8741/api/kiosk/event"
guard_on=0
if [[ "${FLIGHT_TRACKER_GUARD:-1}" != "0" && -f "$guard" ]] && command -v python3 >/dev/null 2>&1; then
  guard_on=1
fi
# With the guard on, the watchdog is only the backup (the guard replaces a
# crashed tab in under a second and a stuck one in about 10 to 16 s), so it
# waits 40 s; without the guard it acts after 15 s as in 1.0.25.
if [[ -z "$watch_stale" ]]; then
  if [[ "$guard_on" -eq 1 ]]; then watch_stale=40; else watch_stale=15; fi
fi
start_chrome() {
  if [[ "$guard_on" -eq 1 ]]; then
    python3 "$guard" --start-url "$start_url" --event-url "$event_url" -- "$chrome" "${args[@]}" "$start_url" &
  else
    "$chrome" "${args[@]}" "$start_url" &
  fi
  chrome_pid=$!
}
stop_chrome() {
  [[ -n "${chrome_pid:-}" ]] || return 0
  kill -TERM "$chrome_pid" 2>/dev/null || true
  for _ in 1 2 3 4 5 6; do
    kill -0 "$chrome_pid" 2>/dev/null || return 0
    sleep 0.5
  done
  kill -KILL "$chrome_pid" 2>/dev/null || true
}

stopping=0
on_stop() {
  stopping=1
  stop_chrome
  resume_screen_blanking
  stop_backdrop
  exit 0
}
trap on_stop TERM INT

quick_exits=0
pause_screen_blanking
start_backdrop
record_kiosk_event "kiosk-start"

# 1.0.22: keep the kiosk process running and reopen Chromium at once, both
# when the watchdog fires and when Chromium exits on its own.
while [[ "$stopping" -eq 0 ]]; do
  start_chrome
  launched="$(date +%s)"
  misses=0
  if [[ "$watchdog" != "0" ]] && command -v python3 >/dev/null 2>&1; then
    while kill -0 "$chrome_pid" 2>/dev/null; do
      sleep "$watch_every" &
      wait $! || true
      [[ "$stopping" -eq 0 ]] || break
      kill -0 "$chrome_pid" 2>/dev/null || break
      keep_panel_on
      now="$(date +%s)"
      (( now - launched < watch_grace )) && continue
      state="$(kiosk_state)"
      case "$state" in
        crashed|stuck) misses=$((misses + 1)) ;;
        *) misses=0 ;;
      esac
      if (( misses >= watch_misses )); then
        if [[ "$state" == "stuck" ]]; then
          echo "The radar page has stopped responding for over ${watch_hang}s. Restarting the browser." >&2
          record_kiosk_event "page-stuck"
        else
          echo "The display server is up, but the radar page has not checked in for over ${watch_stale}s. Restarting the browser." >&2
          record_kiosk_event "page-crashed"
        fi
        stop_chrome
        wait "$chrome_pid" 2>/dev/null || true
        chrome_pid=""
        break
      fi
    done
  fi
  if [[ -n "${chrome_pid:-}" ]]; then
    status=0
    wait "$chrome_pid" || status=$?
    chrome_pid=""
    if [[ "$keep_open" != "1" ]]; then
      resume_screen_blanking
      stop_backdrop
      exit "$status"
    fi
    if [[ "$stopping" -eq 0 ]]; then
      echo "The browser exited (${status}). Opening it again." >&2
      record_kiosk_event "browser-exited" "exit status ${status}"
      # 1.0.27: if the browser will not stay open under the guard (for
      # example a Chromium build that refuses the private pipe), open it
      # without the guard instead of retrying the same thing forever.
      if [[ "$guard_on" -eq 1 ]] && (( $(date +%s) - launched < 15 )); then
        quick_exits=$((quick_exits + 1))
        if (( quick_exits >= 2 )); then
          guard_on=0
          [[ -n "${FLIGHT_TRACKER_WATCHDOG_STALE:-}" ]] || watch_stale=15
          echo "The browser closed at once twice under the guard; opening it without the guard." >&2
          record_kiosk_event "guard-off" "the browser closed within 15 s twice"
        fi
      else
        quick_exits=0
      fi
    fi
  fi
  [[ "$stopping" -eq 0 ]] || break
  # Brief pause so a crash loop cannot pin the CPU, but no systemd delay.
  sleep 0.5
done
resume_screen_blanking
stop_backdrop
exit 0
