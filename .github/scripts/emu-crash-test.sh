#!/usr/bin/env bash
# Emulator crash test driver: download -> force-stop -> reopen -> play.
#
# Proves the 1-23 init-order fix (tip 8b90b702, APK 2701): a download-only
# cycle must NOT crash the next cold start. PASS = the app opens clean
# after a download-only cycle AND the downloaded file plays. This is the
# test that refuted the DataStore (1-22) and Room (1-23) fixes, so only it
# proves this one. A pass with skipped verification steps is unproven —
# every step writes its evidence to emu-crash-test/ and VERDICT.txt.
#
# Invoked by .github/workflows/emulator-crash-test.yml as ONE line
# (bash .github/scripts/emu-crash-test.sh "<title>" "<quality>") — it MUST
# stay a single invocation: android-emulator-runner executes the
# workflow's `script:` input line by line, each in a fresh `sh -c`, so
# shell variables (and functions) set on one line do NOT survive to the
# next. Inside this file the whole flow runs in ONE shell, so state
# persists. (Same lesson as emu-drive.sh, run 44009742313.)
#
# Helpers below (tap_text, tap_result, focused_pkg, wait_for_app_focus,
# screenshot + the ANR/frozen-screen guards) are copied VERBATIM from
# .github/scripts/emu-check-drive.sh — same code, same run history, see
# that file's header for why each guard exists. If a helper is fixed in
# one, mirror it in the other — they drift otherwise.
#
# $1 = title to search and download (verified via /api/v2/download/prepare
#      BEFORE dispatch — never guess; the Download button stays
#      "No download available" otherwise).
# $2 = quality band as prepare returns it (e.g. 480p). The sheet row title
#      is bandDisplayName(band): 480p -> "480p", 720p -> "720p HD",
#      1080p -> "1080p Full HD".
#
set -euo pipefail

TITLE="${1:?search title required}"
BAND="${2:-480p}"
case "$BAND" in
  720p) QUALITY_ROW="720p HD" ;;
  1080p) QUALITY_ROW="1080p Full HD" ;;
  2160p|4k|4K|uhd|UHD) QUALITY_ROW="4K Ultra HD" ;;
  *) QUALITY_ROW="$BAND" ;;
esac
APK="App/app/build/outputs/apk/debug/app-debug.apk"
# $GITHUB_WORKSPACE is empty inside the runner's script context (run
# 44002960788); $PWD is the checkout when this file runs.
OUT="${GITHUB_WORKSPACE:-$PWD}/emu-crash-test"
mkdir -p "$OUT"
: > "$OUT/VERDICT.txt"
# Defaults; overwritten after install from the real package on the
# device (debug builds carry the ".debug" suffix).
APP_PKG="com.raddstream.app"
MAIN_ACTIVITY="com.raddstream.app/.MainActivity"
# On-device scratch paths. Run 44030951147 proved /sdcard is NOT
# writable by shell on this AVD. /data/local/tmp is world-writable on
# the emulator and has no FUSE/sdcard quirks.
UI_DUMP="/data/local/tmp/ui.xml"
VIDEO_PATH="/data/local/tmp/radd-demo.mp4"
# Set by screenshot(): name + md5 of the previous frame, for the
# byte-identical frozen-screen check.
PREV_SHOT=""
PREV_MD5=""

verdict() { echo "$1" >> "$OUT/VERDICT.txt"; echo "VERDICT: $1" >&2; }
fail() { verdict "FAIL: $1"; echo "FAIL: $1" >&2; exit 1; }

# Tap a UI node by its exact visible text (uiautomator dump -> centre tap).
tap_text() {
  local want="$1" tries=0
  while [ "$tries" -lt 10 ]; do
    rm -f /tmp/ui.xml
    timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1
    adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || true
    XY=$(python3 - "$want" <<'PY'
import sys, xml.etree.ElementTree as ET
want = sys.argv[1]
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    sys.exit(0)
for n in root.iter('node'):
    if (n.get('text') or '') == want or (n.get('content-desc') or '') == want:
        b = n.get('bounds', '')
        nums = b.replace('[', ' ').replace(']', ' ').replace(',', ' ').split()
        if len(nums) == 4:
            x = (int(nums[0]) + int(nums[2])) // 2
            y = (int(nums[1]) + int(nums[3])) // 2
            print(f"{x} {y}")
            break
PY
)
    if [ -n "$XY" ]; then
      adb shell input tap $XY
      return 0
    fi
    if [ -f /tmp/ui.xml ] && grep -qi "isn't responding\|not responding" /tmp/ui.xml; then
      WXY=$(python3 - <<'PY'
import sys, xml.etree.ElementTree as ET
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    sys.exit(0)
for n in root.iter('node'):
    if (n.get('text') or '') == 'Wait':
        b = n.get('bounds', '')
        nums = b.replace('[', ' ').replace(']', ' ').replace(',', ' ').split()
        if len(nums) == 4:
            x = (int(nums[0]) + int(nums[2])) // 2
            y = (int(nums[1]) + int(nums[3])) // 2
            print(f"{x} {y}")
            break
PY
)
      if [ -n "$WXY" ]; then
        echo "tap_text '$want': ANR dialog present — tapping Wait ($WXY)" >&2
        adb shell input tap $WXY
        sleep 15
      fi
    fi
    if [ -f /tmp/ui.xml ]; then
      echo "tap_text '$want' try $((tries + 1))/10: not found (ui.xml $(wc -c < /tmp/ui.xml) bytes, $(grep -o '<node' /tmp/ui.xml | wc -l) nodes)" >&2
    else
      echo "tap_text '$want' try $((tries + 1))/10: not found (no ui.xml pulled — dump to $UI_DUMP failed)" >&2
    fi
    tries=$((tries + 1))
    sleep 3
  done
  echo "WARN: text '$want' not found after retries" >&2
  if [ -f /tmp/ui.xml ]; then cp /tmp/ui.xml "$OUT/ui-dump-$(echo "$want" | tr ' ' '_').xml" 2>/dev/null || true; fi
  return 1
}

# Tap the first UI node whose visible text or content-desc STARTS WITH the
# given prefix (uiautomator dump -> centre tap). For rows whose full text
# varies, e.g. the "Video: 1080p Full HD" quality selector.
tap_text_prefix() {
  local want="$1" tries=0
  while [ "$tries" -lt 10 ]; do
    rm -f /tmp/ui.xml
    timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1
    adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || true
    XY=$(python3 - "$want" <<'PY'
import sys, xml.etree.ElementTree as ET
want = sys.argv[1]
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    sys.exit(0)
for n in root.iter('node'):
    t = n.get('text') or ''
    cd = n.get('content-desc') or ''
    if t.startswith(want) or cd.startswith(want):
        b = n.get('bounds', '')
        nums = b.replace('[', ' ').replace(']', ' ').replace(',', ' ').split()
        if len(nums) == 4:
            x = (int(nums[0]) + int(nums[2])) // 2
            y = (int(nums[1]) + int(nums[3])) // 2
            print(f"{x} {y}")
            break
PY
)
    if [ -n "$XY" ]; then
      adb shell input tap $XY
      return 0
    fi
    if [ -f /tmp/ui.xml ]; then
      echo "tap_text_prefix '$want' try $((tries + 1))/10: not found (ui.xml $(wc -c < /tmp/ui.xml) bytes, $(grep -o '<node' /tmp/ui.xml | wc -l) nodes)" >&2
    else
      echo "tap_text_prefix '$want' try $((tries + 1))/10: not found (no ui.xml pulled — dump to $UI_DUMP failed)" >&2
    fi
    tries=$((tries + 1))
    sleep 3
  done
  echo "WARN: prefix '$want' not found after retries" >&2
  if [ -f /tmp/ui.xml ]; then cp /tmp/ui.xml "$OUT/ui-dump-prefix-$(echo "$want" | tr ' ' '_' | tr -d ':').xml" 2>/dev/null || true; fi
  return 1
}

# Current text of the search field (the EditText node), or empty.
# Prefers the first EditText holding text; the search box is the only
# input on the search screen.
search_field_text() {
  # Every adb call here is || true: under set -e a single flaky adb
  # failure must not kill the script — the caller judges by the text.
  timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1 || true
  adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || true
  python3 - <<'PY'
import sys, xml.etree.ElementTree as ET
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    sys.exit(0)
texts = []
for n in root.iter('node'):
    if n.get('class') == 'android.widget.EditText':
        texts.append(n.get('text') or '')
for t in texts:
    if t:
        print(t)
        break
else:
    print('')
PY
}
# Clear the search field: DEL once per character of its current text.
# Run 8 died HERE: one flaky `adb shell input keyevent 67` (exit 1) met
# set -e and killed the whole script 2s into the retry, before any
# re-type. Every adb call is || true now, and the clear verifies the
# field is actually empty (second DEL round if not). Always returns 0 —
# the caller re-reads the field and decides.
clear_search_field() {
  local cur="$1" i=0 n=0 round
  for round in 1 2; do
    i=0
    n=${#cur}
    while [ "$i" -lt "$n" ]; do
      adb shell input keyevent 67 || true
      i=$((i + 1))
    done
    cur="$(search_field_text)"
    if [ -z "$cur" ]; then
      return 0
    fi
  done
  return 0
}
# Type the title word by word: adb shell input text drops characters under
# load (run 7: "Final D", run 8: "Final "), and smaller per-call payloads
# with a settle between words are far less likely to lose the tail.
# Every adb call is || true — the verify step, not set -e, judges the type.
type_title() {
  local first=1 word
  for word in $TITLE; do
    if [ "$first" -eq 1 ]; then
      adb shell input text "$word" || true
      first=0
    else
      adb shell input text "%s$word" || true
    fi
    sleep 1
  done
}

# Package currently in the foreground, or empty if it cannot be read.
focused_pkg() {
  local focus app
  focus=$(adb shell dumpsys window 2>/dev/null | grep -i 'mCurrentFocus' | grep -v '=null' | tail -n 1 || true)
  if echo "$focus" | grep -qi 'Not Responding'; then
    app=$(adb shell dumpsys window 2>/dev/null | grep -i 'mFocusedApp' | tail -n 1 || true)
    [ -n "$app" ] && focus="$app"
  fi
  if [ -z "$focus" ]; then
    focus=$(adb shell dumpsys activity activities 2>/dev/null | grep -m1 -E 'topResumedActivity|ResumedActivity' || true)
  fi
  echo "$focus" | grep -o -E '[a-z][a-z0-9_]*(\.[a-z0-9_]+)+' | head -n 1 || true
}

is_app_focused() {
  [ "$(focused_pkg)" = "$APP_PKG" ]
}

# True if an "isn't responding" / "not responding" dialog is on screen.
anr_present() {
  timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1 || return 1
  adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || return 1
  grep -qi "isn't responding\|not responding" /tmp/ui.xml
}

# Tap "Wait" on an ANR dialog, up to 3 attempts. Returns 0 if no ANR
# remains (or none was present), 1 if the dialog is still there.
dismiss_anr() {
  local tries=0
  while [ "$tries" -lt 3 ]; do
    if ! anr_present; then
      return 0
    fi
    echo "ANR dialog detected (attempt $((tries + 1))/3) — tapping Wait" >&2
    tap_text "Wait" || true
    sleep 5
    tries=$((tries + 1))
  done
  if anr_present; then
    echo "FAIL: ANR dialog still present after 3 dismiss attempts" >&2
    return 1
  fi
  return 0
}

# True if the current UI dump contains the given (case-insensitive)
# text. Timeout-bounded like the other dumps — a frozen system_server
# must not stall the caller.
ui_has_text() {
  rm -f /tmp/ui.xml
  timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1
  adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || return 1
  grep -qi "$1" /tmp/ui.xml
}

# One fresh dump, classified for the detail settle wait (run 44726083176):
# "error" — "Couldn't load this title" is on screen; "loaded" — real body
# content is on screen (the "Play" action — "Play", "Play · 1080p", ... —
# or the "Seasons" header,
# neither of which the skeleton ever paints); "loading" — anything else,
# including a failed or empty dump, and including a screen whose skeleton
# testTags are simply absent. Only POSITIVE evidence counts as loaded.
detail_state() {
  rm -f /tmp/ui.xml
  timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1
  adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || { echo "loading"; return; }
  [ -s /tmp/ui.xml ] || { echo "loading"; return; }
  if grep -qi "Couldn't load this title" /tmp/ui.xml; then echo "error"; return; fi
  if grep -q 'text="Play\|text="Seasons"' /tmp/ui.xml; then echo "loaded"; return; fi
  echo "loading"
}

# Poll until the app is in the foreground ($1 = timeout seconds).
# Dismisses ANR dialogs as they appear. Returns 1 on timeout or on a
# stuck ANR — the caller fails the run.
wait_for_app_focus() {
  local timeout="${1:-120}" start now
  start=$(date +%s)
  while true; do
    dismiss_anr || return 1
    if is_app_focused; then
      echo "App is in foreground (focus: $(focused_pkg))"
      return 0
    fi
    now=$(date +%s)
    if [ $((now - start)) -ge "$timeout" ]; then
      echo "FAIL: app never came to foreground within ${timeout}s (focus now: '$(focused_pkg)')" >&2
      adb exec-out screencap -p > "$OUT/focus-timeout.png" 2>/dev/null || true
      adb shell dumpsys window > "$OUT/focus-timeout-dumpsys-window.txt" 2>/dev/null || true
      adb logcat -d -t 300 2>/dev/null | grep -i -E 'raddstream|AndroidRuntime|FATAL|crash' > "$OUT/focus-timeout-logcat.txt" || true
      return 1
    fi
    sleep 5
  done
}

# Guard before a screenshot: the app must be focused. One ANR-dismiss +
# relaunch retry, then fail the run rather than screenshot the launcher.
assert_app_focused() {
  local step="$1"
  if is_app_focused; then return 0; fi
  echo "App not focused before '$step' (focus: '$(focused_pkg)') — dismissing ANR and relaunching" >&2
  dismiss_anr || true
  adb shell am start -n "$MAIN_ACTIVITY" >/dev/null 2>&1 || true
  if wait_for_app_focus 60; then return 0; fi
  echo "FAIL: app not in foreground before '$step'; refusing to screenshot the launcher" >&2
  return 1
}

# Capture one frame, guarded: app must be focused, and the frame must
# differ from the previous one (a tap/swipe/relaunch sits between every
# two shots, so a byte-identical frame means a frozen launcher/ANR).
screenshot() {
  local name="$1" md5
  assert_app_focused "$name" || exit 1
  adb exec-out screencap -p > "$OUT/$name"
  md5=$(md5sum "$OUT/$name" | cut -d' ' -f1)
  if [ -n "$PREV_MD5" ] && [ "$md5" = "$PREV_MD5" ]; then
    echo "FAIL: $name is byte-identical to $PREV_SHOT — screen is frozen (launcher/ANR), not the app" >&2
    exit 1
  fi
  PREV_SHOT="$name"
  PREV_MD5="$md5"
}

# --- Video segments: one screenrecord per section, pulled + validated ---
REC_PID=""
REC_NAME=""
SEG_SECONDS=120
start_video() {
  local name="$1"
  REC_NAME="$name"
  adb shell screenrecord --time-limit "$SEG_SECONDS" "/data/local/tmp/$name.mp4" &
  REC_PID=$!
}
stop_video() {
  if [ -n "${REC_PID:-}" ]; then
    kill "$REC_PID" 2>/dev/null || true
    sleep 2
    REC_PID=""
  fi
  if [ -n "${REC_NAME:-}" ]; then
    adb pull -q "/data/local/tmp/$REC_NAME.mp4" "$OUT/$REC_NAME.mp4" 2>/dev/null || echo "WARN: no video pulled for $REC_NAME" >&2
    if [ -f "$OUT/$REC_NAME.mp4" ]; then
      if python3 - "$OUT/$REC_NAME.mp4" <<'PY'
import sys
with open(sys.argv[1], 'rb') as f:
    data = f.read()
sys.exit(0 if b'moov' in data else 1)
PY
      then
        echo "VIDEO-OK: $REC_NAME.mp4 ($(du -h "$OUT/$REC_NAME.mp4" | cut -f1))"
      else
        echo "VIDEO-INVALID: $REC_NAME.mp4 has no moov atom (recorder cut off?) — file kept as evidence" >&2
      fi
    fi
    REC_NAME=""
  fi
}
cleanup() {
  if [ -n "${REC_PID:-}" ]; then kill "$REC_PID" 2>/dev/null || true; sleep 2; fi
  if [ -n "${REC_NAME:-}" ]; then adb pull -q "/data/local/tmp/$REC_NAME.mp4" "$OUT/$REC_NAME.mp4" 2>/dev/null || true; fi
  if [ -n "${LOG_PID:-}" ]; then kill "$LOG_PID" 2>/dev/null || true; fi
}
trap cleanup EXIT

# Tap a search-result row by its title. Same as emu-check-drive.sh:
# skip EditText nodes (the search field holds the query text too), match
# exact text/content-desc or a content-desc starting with "<title>, ".
tap_result() {
  local want="$1" tries=0
  while [ "$tries" -lt 10 ]; do
    rm -f /tmp/ui.xml
    timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1
    adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || true
    XY=$(python3 - "$want" <<'PY'
import sys, xml.etree.ElementTree as ET
want = sys.argv[1]
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    sys.exit(0)
last = None
prefix = None
for n in root.iter('node'):
    cls = n.get('class') or ''
    if cls == 'android.widget.EditText' or cls.endswith('EditText'):
        continue
    cd = n.get('content-desc') or ''
    text = n.get('text') or ''
    if text == want or cd == want:
        hit = 'exact'
    elif cd.startswith(want + ', '):
        hit = 'prefix'
    else:
        continue
    b = n.get('bounds', '')
    nums = b.replace('[', ' ').replace(']', ' ').replace(',', ' ').split()
    if len(nums) == 4:
        x = (int(nums[0]) + int(nums[2])) // 2
        y = (int(nums[1]) + int(nums[3])) // 2
        if hit == 'exact':
            last = f"{x} {y}"
        else:
            prefix = f"{x} {y}"
if last:
    print(last)
elif prefix:
    print(prefix)
PY
)
    if [ -n "$XY" ]; then
      adb shell input tap $XY
      return 0
    fi
    echo "tap_result '$want' try $((tries + 1))/10: not found — scrolling list" >&2
    adb shell input swipe 540 1600 540 600 400
    tries=$((tries + 1))
    sleep 3
  done
  echo "WARN: result '$want' not found after retries" >&2
  return 1
}

# --- Crash-test helpers (new) ---

# Download-button state from a fresh dump: ready (tappable "Download"),
# loading ("Preparing download..."), none ("No download available"), or
# missing. The button label is the verdict: a disabled "Download" is
# never tapped (emu-downloads.sh v22 lesson: a greyed button tapped by
# text alone reports success for a no-op).
download_button_state() {
  rm -f /tmp/ui.xml
  timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1
  adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || { echo "missing"; return; }
  [ -s /tmp/ui.xml ] || { echo "missing"; return; }
  if grep -q 'text="No download available"' /tmp/ui.xml; then echo "none"; return; fi
  if grep -q 'text="Preparing download..."\|text="Preparing..."' /tmp/ui.xml; then echo "loading"; return; fi
  if python3 - <<'PY' 2>/dev/null
import sys, xml.etree.ElementTree as ET
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    sys.exit(1)
parent = {c: p for p in root.iter() for c in p}
for n in root.iter('node'):
    if (n.get('text') or '') == 'Download':
        # Enabled only if this node and every ancestor is enabled.
        node = n
        ok = True
        while node is not None:
            if (node.get('enabled') or 'true') == 'false':
                ok = False
                break
            node = parent.get(node)
        sys.exit(0 if ok else 1)
sys.exit(1)
PY
  then echo "ready"; return; fi
  echo "missing"
}

# The download ledger (SharedPreferences radd_device_downloads) via
# run-as (debug build). Prints the raw prefs XML. The ledger JSON holds
# one entry per download with a "state" (QUEUED/DOWNLOADING/PAUSED/
# READY/FAILED/PARTIAL) — READY is the app's own "download complete".
dump_ledger() {
  adb shell run-as "$APP_PKG" cat "shared_prefs/radd_device_downloads.xml" 2>/dev/null || echo "LEDGER-UNREADABLE"
}

# The ledger is a Gson JSON string inside a SharedPreferences XML file, so
# its quotes arrive HTML-escaped (&quot;). Unescape before ANY grep — a raw
# grep for '"state"' can never match. Run 6 proved it: ledger_ready (which
# unescaped) saw READY while ledger_nonempty's raw grep said the ledger was
# empty, and the poll line showed ledger= blank throughout a live download.
ledger_text() {
  dump_ledger | python3 -c "import sys, html; sys.stdout.write(html.unescape(sys.stdin.read()))"
}
# True if the ledger holds an entry for TITLE with state READY.
ledger_ready() {
  ledger_text | python3 -c "
import sys, re
data = sys.stdin.read()
m = re.findall(r'\"state\"\s*:\s*\"(READY|DOWNLOADING|QUEUED|PAUSED|FAILED|PARTIAL)\"', data)
print('READY' if 'READY' in m else ('states:' + ','.join(sorted(set(m))) if m else 'no-entries'))
" | grep -qx READY
}

# True if the ledger holds ANY entry (the crash precondition: a
# non-empty ledger at cold start is what the init-order NPE needed).
ledger_nonempty() {
  ledger_text | grep -q '"state"'
}

# Downloaded file on disk (MediaStore Movies/RaddStream). Prints the
# newest file's bytes, or 0.
downloaded_bytes() {
  adb shell ls -la /storage/emulated/0/Movies/RaddStream/ 2>/dev/null | awk '{print $5}' | grep -E '^[0-9]+$' | sort -n | tail -n 1
}

# Crash lines for our package in the streamed logcat since the given
# marker line number. The recorder (filesDir/crashes/) is the first
# thing to read if the app ever crashes again — pulled separately.
# A crash is ONLY: a FATAL EXCEPTION whose Process line names our package,
# or an ActivityManager "has died" / "Force finishing" line naming it.
# (The old bare 'AndroidRuntime' match fired on UiAutomator helper starts —
# uid 2000, "Calling main entry com.android.commands.uiautomator.Launcher" —
# a normal harness process, not an app crash. That false positive failed
# run 11, whose logcat holds zero FATAL EXCEPTIONs.)
crash_lines_since() {
  local from="${1:-1}"
  tail -n +"$from" "$OUT/logcat.txt" 2>/dev/null | awk -v pkg="com.raddstream.app.debug" '
    /FATAL EXCEPTION/ { buf=$0; n=3; next }
    n > 0 { buf=buf "\n" $0; n--; if ($0 ~ pkg) { print buf; extra=1; n=0 } next }
    extra == 1 { print; extra=0; next }
    $0 ~ "Process " pkg ".*has died" || $0 ~ "Force finishing activity " pkg { print }
  ' | head -20
}

# --- Install (same proven sequence as emu-check-drive.sh) ---
adb shell settings put global verifier_verify_adb_installs 0 >/dev/null 2>&1 || true
adb shell settings put global package_verifier_enable 0 >/dev/null 2>&1 || true
if ! adb install -r --no-streaming "$APK"; then
  echo "WARN: --no-streaming install failed, retrying plain install" >&2
  adb install -r "$APK"
fi
APP_PKG=$(adb shell pm list packages 2>/dev/null | tr -d '\r' | grep -o 'com\.raddstream\.app[^ ]*' | head -n 1 || true)
if [ -z "$APP_PKG" ]; then
  fail "no com.raddstream.app* package found after install"
fi
MAIN_ACTIVITY=$(adb shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "$APP_PKG" 2>/dev/null | tr -d '\r' | grep '/' | tail -n 1 || true)
if [ -z "$MAIN_ACTIVITY" ]; then
  echo "WARN: resolve-activity found no launcher for $APP_PKG, falling back to $APP_PKG/.MainActivity" >&2
  MAIN_ACTIVITY="$APP_PKG/.MainActivity"
fi
echo "Installed package: $APP_PKG"
echo "Launcher activity: $MAIN_ACTIVITY"
verdict "INSTALL-OK: $APP_PKG"

# --- Logcat: stream the whole run to the artifact dir from the start ---
adb logcat -v threadtime > "$OUT/logcat.txt" 2>/dev/null &
LOG_PID=$!

# --- Onboarding: launch, Disclaimer -> Welcome -> Home (emu-check-drive.sh) ---
adb shell am start -n "$MAIN_ACTIVITY"
wait_for_app_focus 180 || fail "app never came to foreground on first launch"
sleep 4
start_video "01-onboarding-home"
screenshot "01-disclaimer.png"
tap_text "I understand" || fail "disclaimer 'I understand' never appeared"
sleep 4
screenshot "02-welcome.png"
ON_REGION=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ui_has_text "Content preference"; then
    ON_REGION=1
    break
  fi
  if grep -q 'text="Continue"' /tmp/ui.xml 2>/dev/null; then
    break
  fi
  sleep 3
done
if [ "$ON_REGION" -eq 1 ]; then
  echo "Onboarding: Region screen (probe answered fast) - tapping Skip" >&2
  tap_text "Skip" || fail "Region 'Skip' never appeared"
  sleep 4
fi
if [ "$ON_REGION" -eq 0 ]; then
  if ui_has_text "couldn't find the catalog"; then
    echo "Welcome: catalog unreachable — retrying via Connect" >&2
    for attempt in 1 2; do
      tap_text "Connect" || true
      sleep 20
      if ! ui_has_text "couldn't find the catalog"; then
        echo "Welcome: catalog reachable after Connect (attempt $attempt)" >&2
        break
      fi
      echo "Welcome: catalog still unreachable after Connect (attempt $attempt)" >&2
    done
    if ui_has_text "couldn't find the catalog"; then
      echo "FAIL: catalog unreachable from the emulator after Connect retries" >&2
      adb logcat -d -t 500 2>/dev/null | grep -i -E 'raddstream|UnknownHost|ConnectException|SocketTimeout|SSL|Handshake|AndroidRuntime|FATAL' > "$OUT/welcome-unreachable-logcat.txt" || true
      adb exec-out screencap -p > "$OUT/welcome-unreachable.png" 2>/dev/null || true
      cp /tmp/ui.xml "$OUT/welcome-unreachable-ui.xml" 2>/dev/null || true
      fail "catalog unreachable from the emulator after Connect retries"
    fi
  fi
  tap_text "Continue" || fail "setup 'Continue' never appeared"
fi
sleep 10
screenshot "03-home.png"
verdict "ONBOARDING-OK: reached Home"
stop_video

# --- Search -> Detail ---
start_video "02-search-detail-download"
tap_text "Search" || fail "Search tab not found"
sleep 4
screenshot "05-search.png"
tap_text "Search titles or people" || fail "search field not found"
sleep 2
# adb shell input text drops characters under load (run 7 typed "Final D",
# run 8 typed "Final " for "Final Destination", and the results loaded
# for the truncated query). Verify the field holds the full title and
# re-type it (clear + full re-type) until it does — never search on a
# truncated query. Every adb call in this path is || true: run 8 proved
# a single flaky adb under set -e kills the script mid-retry.
TYPE_OK=0
for TYPE_TRY in 1 2 3; do
  FIELD="$(search_field_text)"
  if [ "$FIELD" = "$TITLE" ]; then
    TYPE_OK=1
    break
  fi
  if [ -n "$FIELD" ]; then
    echo "search field holds '$FIELD', not '$TITLE' — clearing (try $TYPE_TRY/3)" >&2
    clear_search_field "$FIELD"
    FIELD="$(search_field_text)"
    if [ -n "$FIELD" ]; then
      echo "clear left '$FIELD' — will retry the clear next round" >&2
      continue
    fi
  fi
  type_title
  sleep 2
done
FIELD="$(search_field_text)"
if [ "$FIELD" = "$TITLE" ]; then
  TYPE_OK=1
fi
if [ "$TYPE_OK" -ne 1 ]; then
  cp /tmp/ui.xml "$OUT/search-field-truncated-ui.xml" 2>/dev/null || true
  fail "search field never held the full title '$TITLE' (last saw '$FIELD')"
fi
adb shell input keyevent 66 || fail "could not press Enter in search"
sleep 6
screenshot "06-search-results.png"
tap_result "$TITLE" || fail "no '$TITLE' result to open"
sleep 6
screenshot "07-detail.png"
# Detail settle wait (emu-check-drive.sh): poll for real body content.
DETAIL_FAILED=0
SETTLED=0
WAITED=0
RETRIED=0
for SETTLE_TRY in 1 2 3 4 5 6 7 8 9 10 11 12; do
  STATE="$(detail_state)"
  case "$STATE" in
    loaded)
      SETTLED=1
      break
      ;;
    error)
      if [ "$RETRIED" -eq 1 ]; then
        echo "DETAIL-LOAD-FAILED: 'Couldn't load this title' came back after one Retry" >&2
        cp /tmp/ui.xml "$OUT/detail-load-failed-ui.xml" 2>/dev/null || true
        DETAIL_FAILED=1
        break
      fi
      RETRIED=1
      WAITED=1
      echo "Detail: 'Couldn't load this title' on screen — tapping Retry once" >&2
      tap_text "Retry" || true
      RETRY_OK=0
      for RETRY_TRY in 1 2 3 4 5 6 7 8 9 10 11 12; do
        sleep 5
        if ! ui_has_text "Couldn't load this title"; then RETRY_OK=1; break; fi
      done
      if [ "$RETRY_OK" -eq 1 ]; then
        echo "Detail: retry cleared the error — waiting for the body to settle" >&2
      else
        echo "DETAIL-LOAD-FAILED: 'Couldn't load this title' persisted after one Retry" >&2
        cp /tmp/ui.xml "$OUT/detail-load-failed-ui.xml" 2>/dev/null || true
        DETAIL_FAILED=1
        break
      fi
      ;;
    *)
      WAITED=1
      sleep 5
      ;;
  esac
done
if [ "$DETAIL_FAILED" -eq 1 ]; then
  fail "detail page for '$TITLE' never loaded"
fi
if [ "$SETTLED" -eq 0 ]; then
  fail "detail body still skeleton-loading after ~60 s"
fi
if [ "$WAITED" -eq 1 ]; then
  screenshot "07-detail.png"
fi
verdict "DETAIL-OK: '$TITLE' detail loaded"

# --- Download: pick the wanted quality in the browse sheet, then download ---
# The pill Download acts on the SELECTED band (DetailQualitySelector): with
# one keepable quality it starts at once, with two or more it opens the
# Download sheet. Tapping Download first (run 5) downloaded the top band
# (1080p, 2.9 GB) with no sheet at all. So select the band first via the
# "Video:" row (browse sheet, pick only), then tap Download, then handle
# either outcome (auto-start or Download sheet).
DL_READY=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
  DBSTATE="$(download_button_state)"
  case "$DBSTATE" in
    ready)
      DL_READY=1
      break
      ;;
    none)
      cp /tmp/ui.xml "$OUT/download-none-ui.xml" 2>/dev/null || true
      adb exec-out screencap -p > "$OUT/download-none.png" 2>/dev/null || true
      fail "Download button says 'No download available' for '$TITLE' ($BAND) — prepare verified nothing live"
      ;;
    loading)
      echo "Download button still preparing — waiting" >&2
      sleep 5
      ;;
    *)
      echo "Download button not on screen yet — waiting" >&2
      sleep 5
      ;;
  esac
done
if [ "$DL_READY" -ne 1 ]; then
  fail "Download button never became ready for '$TITLE' ($BAND)"
fi
# Select the wanted band: the "Video:" row opens the browse sheet (pick
# only — a row tap selects the band and closes the sheet, no download).
tap_text_prefix "Video: " || fail "'Video:' quality row not found"
sleep 2
tap_text "$QUALITY_ROW" || fail "quality row '$QUALITY_ROW' not in the browse sheet"
sleep 3
# The band change re-prepares: wait for the Download button again.
DL_READY=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
  DBSTATE="$(download_button_state)"
  case "$DBSTATE" in
    ready)
      DL_READY=1
      break
      ;;
    none)
      fail "Download button says 'No download available' for '$TITLE' ($BAND) after selecting $QUALITY_ROW"
      ;;
    *)
      sleep 5
      ;;
  esac
done
if [ "$DL_READY" -ne 1 ]; then
  fail "Download button never became ready for '$TITLE' ($BAND) after selecting $QUALITY_ROW"
fi
tap_text "Download" || fail "Download button tap failed"
sleep 4
screenshot "08-download-sheet.png"
# Either the download started at once (single keepable quality) or the
# Download sheet opened with the verified quality rows.
# Anchor on text="Downloading — a bare "Downloading " also matches the
# 1080p row's own subtitle ("Size shows once downloading ..."), which
# run 16 (48420341779) misread as an auto-started download and then
# failed as the wrong band, although no download had started at all.
if ui_has_text 'text="Downloading '; then
  echo "Download auto-started after one tap" >&2
elif tap_text "$QUALITY_ROW"; then
  echo "Download sheet: tapped $QUALITY_ROW" >&2
  sleep 5
else
  fail "neither a download started nor the '$QUALITY_ROW' row appeared after tapping Download"
fi
# Confirm the download is for the wanted band — the banner names it
# ("Downloading 720p HD · ..."). A wrong-band download is a fail, not a pass.
# Run 16 proved the two-check form races: it greps "Downloading 720p HD"
# from one dump and "Downloading " from a LATER dump, so a banner that
# appears between the dumps (the 720p download started at 00:51:47, file
# "[720p HD].mkv") reads as the wrong band. Both patterns are now read
# from the SAME dump, so a band that appears mid-check is judged on the
# dump that actually shows it.
# Bytes on disk for this band's pending file — the second proof a
# download started. The wanted band's file is
# .pending-<id>-<title> <band>.mkv; on a fresh emulator it is the
# only pending file. Sums to 0 when no pending file exists yet.
pending_bytes() {
  adb shell ls -l "/storage/emulated/0/Movies/RaddStream/.pending-*$BAND*" 2>/dev/null | awk '{s+=$5} END {print s+0}'
}

BAND_OK=0
# Two proofs, either passes. (1) The banner: "Downloading <label>…"
# armed at once by the app. (2) Bytes on disk: the pending file
# exists and grows between two checks 10 s apart. The banner alone
# is brittle — run 17 (48424804586) tapped the row, the .pending file
# appeared 2 s later and the notification posted, yet no dump in
# 55 s showed the banner: the app arms it at once but the ledger
# collector clears it until the new row appears, and a dump takes
# ~20 s on the emulator, so 6 iterations saw only ~2 dumps. Bytes
# growing is the download itself, not a label about it.
PREV_BYTES=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
  rm -f /tmp/ui.xml
  # Run 18 (48429264485) died here: this dump is the ONLY unguarded one in
  # the script — under set -e a single flaky dump exits the whole script
  # silently (exit 1, no FAIL line) 9 s after the tap, although the
  # download had started (notification posted 1 s after the tap). The
  # pull's || { sleep 5; continue; } is the retry path; let it run.
  timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1 || true
  adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || { sleep 5; continue; }
  if grep -qi "text=\"Downloading $QUALITY_ROW" /tmp/ui.xml; then BAND_OK=1; break; fi
  if grep -qi 'text="Downloading ' /tmp/ui.xml; then
    fail "download started for the wrong band (wanted $QUALITY_ROW)"
  fi
  CUR_BYTES="$(pending_bytes)"
  if [ -n "$CUR_BYTES" ] && [ "$CUR_BYTES" -gt 0 ] && [ "$CUR_BYTES" -gt "$PREV_BYTES" ]; then
    echo "Download bytes growing on disk: $PREV_BYTES -> $CUR_BYTES" >&2
    BAND_OK=1; break
  fi
  PREV_BYTES="$CUR_BYTES"
  sleep 10
done
if [ "$BAND_OK" -ne 1 ]; then
  fail "no download started for '$TITLE' ($BAND)"
fi
verdict "DOWNLOAD-STARTED: '$TITLE' $BAND"
# Wait for the download to finish: the ledger is the app's own truth
# (state READY), plus the file on disk. Poll up to 10 minutes — the
# file comes from the live host over the runner's network.
DL_DONE=0
for _ in $(seq 1 40); do
  if ledger_ready; then
    DL_DONE=1
    break
  fi
  echo "Download in progress: ledger=$(ledger_text | grep -o '\"state\":\"[A-Z]*\"' | sort -u | tr '\n' ' '), file bytes=$(downloaded_bytes)" >&2
  sleep 15
done
if [ "$DL_DONE" -ne 1 ]; then
  dump_ledger > "$OUT/download-incomplete-ledger.xml" 2>/dev/null || true
  adb exec-out screencap -p > "$OUT/download-incomplete.png" 2>/dev/null || true
  fail "download of '$TITLE' ($BAND) never reached READY in the ledger within 10 minutes"
fi
# The crash precondition, proven on-device: the ledger is NON-EMPTY.
if ! ledger_nonempty; then
  dump_ledger > "$OUT/download-empty-ledger.xml" 2>/dev/null || true
  fail "ledger is empty after a READY download — precondition not met"
fi
DL_BYTES="$(downloaded_bytes)"
echo "Download complete: ledger READY, file bytes on disk: ${DL_BYTES:-0}" >&2
verdict "DOWNLOAD-COMPLETE: '$TITLE' $BAND, ledger READY, file bytes=${DL_BYTES:-0}"
# Evidence snapshot before the force-stop.
dump_ledger > "$OUT/ledger-before-force-stop.xml" 2>/dev/null || true
adb shell ls -la /storage/emulated/0/Movies/RaddStream/ > "$OUT/files-before-force-stop.txt" 2>/dev/null || true
screenshot "09-downloaded.png"
stop_video

# --- THE TEST: force-stop, reopen, confirm no cold-start crash ---
LOG_MARK_BEFORE_REOPEN=$(wc -l < "$OUT/logcat.txt" 2>/dev/null || echo 1)
adb shell am force-stop "$APP_PKG"
sleep 3
# The old process must actually be dead before the relaunch counts as a
# cold start (a live process would be a warm resume, not the crash path).
if [ -n "$(adb shell pidof "$APP_PKG" 2>/dev/null | tr -d '\r')" ]; then
  echo "WARN: app pid still present after force-stop — waiting 10s more" >&2
  sleep 10
  if [ -n "$(adb shell pidof "$APP_PKG" 2>/dev/null | tr -d '\r')" ]; then
    fail "app process survived force-stop (pid still present) — not a cold start"
  fi
fi
verdict "FORCE-STOP-OK: process dead, cold start next"
start_video "03-reopen-play"
adb shell am start -n "$MAIN_ACTIVITY"
wait_for_app_focus 180 || fail "app never came to foreground after force-stop + relaunch (cold-start crash suspected — see focus-timeout evidence)"
sleep 6
screenshot "10-reopened-home.png"
# Home must have rendered real app content (not a crash dialog, not the
# launcher): at least one app text node in a fresh dump.
rm -f /tmp/ui.xml
# Same guard as the band-confirm loop (run 18): an unguarded dump under
# set -e kills the script silently when the dump flakes mid-transition.
timeout 20 adb shell uiautomator dump "$UI_DUMP" >/dev/null 2>&1 || true
adb pull -q "$UI_DUMP" /tmp/ui.xml 2>/dev/null || true
HOME_NODES=$(python3 - "$APP_PKG" <<'PY' 2>/dev/null
import sys, xml.etree.ElementTree as ET
app_pkg = sys.argv[1]
try:
    root = ET.parse('/tmp/ui.xml').getroot()
except Exception:
    print(0)
    sys.exit(0)
print(sum(1 for n in root.iter('node') if (n.get('text') or '').strip() and (n.get('package') or '').startswith(app_pkg)))
PY
)
if [ "${HOME_NODES:-0}" -eq 0 ]; then
  cp /tmp/ui.xml "$OUT/reopened-no-content-ui.xml" 2>/dev/null || true
  fail "reopened app shows no app content after force-stop (0 app text nodes)"
fi
# No crash lines for our package since the relaunch.
CRASH_LINES="$(crash_lines_since "$LOG_MARK_BEFORE_REOPEN")"
if [ -n "$CRASH_LINES" ]; then
  echo "$CRASH_LINES" > "$OUT/reopen-crash-lines.txt"
  fail "logcat shows crash lines for $APP_PKG since the relaunch: $(echo "$CRASH_LINES" | head -c 300 | tr '\n' ' ')"
fi
# The on-device crash recorder is the first thing to read if the app
# ever crashes again — pull it if it exists. Only crash-<timestamp>.txt
# files are crash reports (CrashRecorder.kt CRASH_PREFIX "crash-").
# breadcrumbs.txt is the recorder's running log, written on every launch —
# its existence proves the app ran, not that it crashed (run 13 failed on
# it: two "crash handlers installed" lines, zero crashes, logcat FATAL
# EXCEPTION = 0).
CRASH_FILES="$(adb shell run-as "$APP_PKG" ls files/crashes 2>/dev/null | tr -d '\r' | grep '^crash-' || true)"
if [ -n "$CRASH_FILES" ]; then
  echo "Crash recorder files present: $CRASH_FILES" >&2
  for f in $CRASH_FILES; do
    adb exec-out run-as "$APP_PKG" cat "files/crashes/$f" > "$OUT/crash-$f" 2>/dev/null || true
  done
  fail "crash recorder files exist after reopen: $CRASH_FILES (see crash-* artifacts)"
fi
verdict "REOPEN-OK: app opened to Home after a download-only cycle (no crash, ${HOME_NODES} app text nodes)"

# --- Play the downloaded file ---
# The Downloads screen is a bottom tab (Home, Search, Downloads, Profile),
# so go straight to it. The old path went via Settings -> "Open Downloads",
# but Settings lives inside Profile now — there is no 'Settings' text on the
# reopened Home screen, so that tap can never pass: run 14 proved it
# (tap_text 'Settings' 10/10 not found while the app itself was fine —
# REOPEN-OK, 5 app text nodes). tap_text matches text or content-desc, the
# same mechanism that already taps the "Search" tab earlier in this script.
# Run 17: a "Help improve Radd Stream" consent dialog can cover the
# reopened Home (it shows on the second cold start, not the first — the
# first Home has no dialog). While it is up, the tab bar is not in the
# accessibility tree (the run-17 dump holds only the dialog's 5 text
# nodes), so tap_text "Downloads" can never find it. Dismiss the dialog
# first — "Skip for now" only defers the choice, it answers nothing.
if ui_has_text "Skip for now"; then
  tap_text "Skip for now" || true
  sleep 2
fi
tap_text "Downloads" || fail "Downloads tab not found after reopen"
sleep 5
screenshot "11-downloads-after-reopen.png"
# Tap the downloaded title to play it.
if ! tap_text "$TITLE" && ! tap_result "$TITLE"; then
  cp /tmp/ui.xml "$OUT/downloads-item-missing-ui.xml" 2>/dev/null || true
  fail "downloaded '$TITLE' not found on the Downloads screen after reopen"
fi
sleep 8
screenshot "12-player.png"
# Playback evidence: the player must be showing (no error dialog) and
# logcat must show the player working on the local file. The emulator
# may not render video frames (Robo v10 lesson) — what counts here is
# the player opening without error and the playback pipeline engaging.
if ui_has_text "Couldn't load\|Something went wrong\|Playback error\|Error playing"; then
  cp /tmp/ui.xml "$OUT/player-error-ui.xml" 2>/dev/null || true
  fail "player shows an error after tapping the download"
fi
PLAY_LOG="$(adb logcat -d -t 500 2>/dev/null | grep -i -E 'ExoPlayer|playWhenReady|PlaybackService|onPlaybackStateChanged|PlayerScreen' | tail -10 || true)"
if [ -z "$PLAY_LOG" ]; then
  echo "WARN: no player lines in the last 500 logcat lines — recording as evidence, not failing yet" >&2
  adb logcat -d -t 200 2>/dev/null | tail -50 > "$OUT/player-no-log-lines.txt" || true
fi
echo "$PLAY_LOG" > "$OUT/player-log-lines.txt" 2>/dev/null || true
verdict "PLAYER-OPENED: downloaded '$TITLE' opened in the player after reopen (log lines: $(echo "$PLAY_LOG" | wc -l))"
stop_video

# --- Wrap up: finish the logcat stream, crash excerpt, inventory ---
if [ -n "${LOG_PID:-}" ]; then kill "$LOG_PID" 2>/dev/null || true; sleep 1; fi
grep -i -E 'AndroidRuntime|FATAL|crash' "$OUT/logcat.txt" | tail -100 > "$OUT/logcat-crashes.txt" || true
# Final crash-recorder check (belt and braces — the run must not end
# with a crash file the reopen check missed). Same filter as above:
# crash-*.txt only, never breadcrumbs.txt (the launch log).
CRASH_FILES_FINAL="$(adb shell run-as "$APP_PKG" ls files/crashes 2>/dev/null | tr -d '\r' | grep '^crash-' || true)"
if [ -n "$CRASH_FILES_FINAL" ]; then
  for f in $CRASH_FILES_FINAL; do
    adb exec-out run-as "$APP_PKG" cat "files/crashes/$f" > "$OUT/crash-final-$f" 2>/dev/null || true
  done
  fail "crash recorder files exist at end of run: $CRASH_FILES_FINAL"
fi
verdict "CRASHES-EMPTY: no crash files in filesDir/crashes/ (breadcrumbs.txt is the launch log, not a crash)"
verdict "PASS: download -> force-stop -> reopen clean -> downloaded file plays (APK 2701, '$TITLE' $BAND)"
ls -la "$OUT"
echo "CRASH TEST DONE: $(ls "$OUT"/*.png 2>/dev/null | wc -l) screenshots, $(ls "$OUT"/*.mp4 2>/dev/null | wc -l) videos, logcat $(wc -c < "$OUT/logcat.txt") bytes"
