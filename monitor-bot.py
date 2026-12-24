import cv2
import numpy as np
import time
import json
import threading
import telebot
import subprocess
import os
from datetime import datetime
import wave
from collections import deque

import telebot.apihelper
import sys
import io
import platform
from pathlib import Path
import shutil

try:
    import sounddevice as sd
except ImportError:
    sd = None

try:
    import soundfile as sf
except ImportError:
    sf = None

try:
    from pydub import AudioSegment, effects
except ImportError:
    AudioSegment = effects = None

IS_WINDOWS = platform.system() == "Windows"
IS_LINUX = platform.system() == "Linux"
try:
    with open("/proc/device-tree/model", "rb") as model_file:
        IS_RASPBERRY_PI = b"Raspberry Pi" in model_file.read()
except OSError:
    IS_RASPBERRY_PI = False

if sys.stdout and hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(
        sys.stdout.buffer, encoding="utf-8", line_buffering=True, write_through=True
    )

if sys.stderr and hasattr(sys.stderr, "buffer"):
    sys.stderr = io.TextIOWrapper(
        sys.stderr.buffer, encoding="utf-8", line_buffering=True, write_through=True
    )
camera_lock = threading.Lock()
_motion_cam_released = threading.Event()
_motion_cam_released.set()

def disable_motion(timeout=3.0):
    """Disable motion only if it is currently on. Returns True if it was on."""
    if not cfg[MOTION_KEY]:
        return False
    cfg[MOTION_KEY] = False
    _motion_cam_released.wait(timeout=timeout)
    return True

def enable_motion():
    """Enable motion detection."""
    cfg[MOTION_KEY] = True

#REG ADD "HKLM\SOFTWARE\Policies\Microsoft\Windows\Personalization" /v NoLockScreen /t REG_DWORD /d 1 /f
#powercfg /SETACVALUEINDEX SCHEME_CURRENT SUB_NONE CONSOLELOCK 0
#powercfg /SETDCVALUEINDEX SCHEME_CURRENT SUB_NONE CONSOLELOCK 0
#powercfg /SETACTIVE SCHEME_CURRENT

# if IS_WINDOWS:
#     BASE_DIR = Path.home() / "Documents"
# else:
#     BASE_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "monitor-bot"

BASE_DIR = Path.home()
# BASE_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = os.environ.get("MONITOR_BOT_CONFIG", str(BASE_DIR / "config.json"))

CHAT_KEY = "chat_id"
TOKEN_KEY = "telegram_bot_token"

DATA_DIR = str(BASE_DIR / "data")
os.makedirs(DATA_DIR, exist_ok=True)

def get_camera_backend():
    """Return the native OpenCV capture backend for the current OS."""
    if IS_WINDOWS:
        return cv2.CAP_DSHOW
    if IS_LINUX:
        return cv2.CAP_V4L2
    return cv2.CAP_ANY

def frame_to_gray(frame):
    """Convert BGR frame to grayscale."""
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

def frame_to_motion_gray(frame, step=4):
    """Downscale first (step^2 fewer pixels), then convert to grayscale."""
    return cv2.cvtColor(frame[::step, ::step], cv2.COLOR_BGR2GRAY)

def open_video_capture(index=None):
    """Open the camera via native backend (bcm2835-v4l2 on Pi, V4L2/DSHOW elsewhere)."""
    if index is None:
        index = cfg.get(CAMERA_IDX_KEY, 0)

    cap = cv2.VideoCapture(index, get_camera_backend())
    if not cap.isOpened():
        cap.release()
        return None

    if IS_RASPBERRY_PI:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        cap.set(cv2.CAP_PROP_FPS, 5)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    return cap

DEFAULT_CONFIG = {
    "telegram_bot_token": "",
    "chat_id": "",
    "video": False,
    "motion": True,
    "audio": False,
    "audio_record": True,
    "motion_alarm": False,
    "system_monitor": True,
    "motion_sensitiivty": 30,
    "audio_threshold": 1,
    "motion_area": 250,
    "video_length": 5,
    "audio_length": 2,
    "camera_idx": 0,
    "sys_monitor": True,
    "sys_monitor_interval": 3600,
    "motion_rate": 100,
    "motion_cooldown": 4,
    "adap_motion": False,
    "adap_motion_rate": 1,
    "adap_motion_timeout": 1,
    "adap_motion_triggers": "NONE",
    "chg_control": False,
    "chg_on_thresh": 10,
    "chg_off_thresh": 21,
    "display_on_noise": False,
}

def load_config():
    if not os.path.exists(CONFIG_FILE):
        cfg_data = dict(DEFAULT_CONFIG)
        save_config(cfg_data)
        print(f"[CONFIG] Created default config at {CONFIG_FILE}")
        return cfg_data

    with open(CONFIG_FILE, "r") as f:
        cfg_data = json.load(f)

    # Backfill any newly added default keys without overwriting user values
    updated = False
    for key, value in DEFAULT_CONFIG.items():
        if key not in cfg_data:
            cfg_data[key] = value
            updated = True
    if updated:
        save_config(cfg_data)
    return cfg_data

def save_config(cfg):
    # Atomic write prevents empty/corrupt config.json on sudden power loss
    tmp_path = f"{CONFIG_FILE}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(cfg, f, indent=4)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, CONFIG_FILE)

cfg = load_config()

if not str(cfg.get(TOKEN_KEY, "")).strip():
    raise SystemExit(
        f"[CONFIG ERROR] '{TOKEN_KEY}' is empty in {CONFIG_FILE}. "
        "Please set your Telegram bot token before running."
    )

if not str(cfg.get(CHAT_KEY, "")).strip():
    raise SystemExit(
        f"[CONFIG ERROR] '{CHAT_KEY}' is empty in {CONFIG_FILE}. "
        "Please set your Telegram chat ID before running."
    )

bot = telebot.TeleBot(cfg[TOKEN_KEY])
CHAT_ID = cfg[CHAT_KEY]

# ----------------------------------------------------------------------
# TELEGRAM COMMAND HANDLERS
# ----------------------------------------------------------------------

def authorized(func):
    def wrapper(msg, *args, **kwargs):

        uid = msg.from_user.id
        text = msg.text
        chat = msg.chat.id
        username = msg.from_user.username

        #print(f"[REQ] user={uid} username={username} chat={chat} msg='{text}'")
        #print(f"[REQ] user={uid} username={username} chat={chat} msg='{text}'")

        if str(uid) != CHAT_ID:
            print(f"[SECURITY] Blocked user {uid} msg='{text}'")
            #send_message(f"Blocked user {uid} tried: {text}")
            send_message(f"[Blocked user] user={uid} username={username} chat={chat} msg='{text}'")
            return

        return func(msg, *args, **kwargs)

    return wrapper

@bot.message_handler(commands=['status'])
@authorized
def status_cmd(msg):

    bot.reply_to(msg, generate_full_status_text(), parse_mode="Markdown")


def make_toggle_handler(key, value, command_list):
    def handler(msg):
        global cfg
        cfg = load_config()
        cfg[key] = value
        save_config(cfg)
        reply = (
            f" {key} set to {value}\n\n"
            f"🔁 Available options:\n"
            + "\n".join(f"/{cmd}" for cmd in command_list)
        )
        bot.reply_to(msg, reply)
        print(f"[BOT ] {key} set to {value}")
        #bot.reply_to(msg, f"{key} set to {value}")
    return handler

bot_commands = {}

def add_command1(key, options=[False, True]):
    global cfg
    cfg = load_config()
    if not cfg.get(key):
        cfg[key] = options[0]
        save_config(cfg)
        
    for option in options:
        if type(option) == bool:
            option_name = {1:"enable", 0:"disable"}[option]
        else:
            option_name = str(option)
        bot.message_handler(commands=[f"{option_name}__{key}"])(make_toggle_handler(key, option))

def add_command(key, options=[False, True]):
    global cfg, bot_commands
    cfg = load_config()

    if key not in cfg:
        cfg[key] = options[0]
        save_config(cfg)

    # build command strings ONCE
    commands = []
    for option in options:
        if isinstance(option, bool):
            option_name = "enable" if option else "disable"
        else:
            option_name = str(option)

        commands.append(f"{option_name}__{key}")
    bot_commands[key] = commands

    # register handlers
    for option, cmd in zip(options, commands):
        bot.message_handler(commands=[cmd])(
            make_toggle_handler(key, option, commands)
        )

CAMERA_IDX_KEY = "camera_idx"

VIDEO_KEY = "video"
MOTION_KEY = "motion"
MOTION_COOL_KEY = "motion_cooldown"
MOTION_RATE_KEY = "motion_rate"
MOTION_SENSITIVITY_KEY = "motion_sensitiivty"
MOTION_AREA_KEY = "motion_area"
VIDEO_LENGTH_KEY = "video_length"
ADAP_MOTION_KEY = "adap_motion"
ADAP_MOTION_RATE_KEY = "adap_motion_rate"
ADAP_MOTION_TRIGGERS_KEY = "adap_motion_triggers"
ADAP_MOTION_TIMEOUT_KEY = "adap_motion_timeout"
CHG_CONTROL_KEY = "chg_control"
CHG_ON_THRESH_KEY = "chg_on_thresh"
CHG_OFF_THRESH_KEY = "chg_off_thresh"

ADAP_MOTION_TRIGGERS_OPTIONS = ["NONE", "NOISE"]



AUDIO_KEY = "audio"
AUDIO_RECORD_KEY = "audio_record"
AUDIO_THRESHOLD_KEY = "audio_threshold"
AUDIO_LENGTH_KEY = "audio_length"

MOTION_ALARAM_KEY = "motion_alarm"
SYSTEM_MONITOR_KEY = "sys_monitor"
SYSTEM_MONITOR_INTERVAL_KEY = "sys_monitor_interval"


DISPLAY_ON_NOISE_KEY = "display_on_noise"


#add_command(VIDEO_KEY)
add_command(MOTION_KEY)
add_command(MOTION_RATE_KEY, [100,500,1000,1500,2000,3000,4000])
add_command(MOTION_COOL_KEY, [10,20,30,1,2,3,4])
add_command(AUDIO_KEY)
add_command(AUDIO_RECORD_KEY)
#add_command(MOTION_ALARAM_KEY)

add_command(ADAP_MOTION_KEY)
add_command(ADAP_MOTION_RATE_KEY, [10,15,20,5])
add_command(ADAP_MOTION_TRIGGERS_KEY, ADAP_MOTION_TRIGGERS_OPTIONS)
add_command(ADAP_MOTION_TIMEOUT_KEY, [10,20,30,40,50])

add_command(SYSTEM_MONITOR_KEY)
add_command(SYSTEM_MONITOR_INTERVAL_KEY, [5,10,60,300,3600])

add_command(MOTION_SENSITIVITY_KEY, [30,50,60,100,150,200,300])
add_command(MOTION_AREA_KEY, [500,600,800,250,1000,1500,2000])
add_command(VIDEO_LENGTH_KEY, [5,2,10,60])
add_command(AUDIO_LENGTH_KEY, [5,2,10,60])
add_command(AUDIO_THRESHOLD_KEY, [12,14,16,17,18,10,9,8,7,6,5,4,3,2,1])
add_command(CAMERA_IDX_KEY, [0,1,2])


add_command(CHG_CONTROL_KEY)
add_command(CHG_ON_THRESH_KEY,  [10,20,30,40,50,60,70])
add_command(CHG_OFF_THRESH_KEY, [21,31,41,51,61,71,81])

add_command(DISPLAY_ON_NOISE_KEY)


def build_help_text(message=None):
    # keys = {
    #   "video": ["enable", "disable", "status"],
    #   "audio": ["enable", "disable"],
    # }
    keys = {}
    standalone_cmds = set()

    for handler in bot.message_handlers:
        filters = handler.get("filters", {})
        commands = filters.get("commands", None)
        if not commands:
            continue

        for cmd in commands:
            if "__" in cmd:
                option, key = cmd.split("__", 1)

                keys.setdefault(key, [])
                keys[key].append(option)
            else:
                standalone_cmds.add(cmd)

    # Build final text
    text = "🤖 *Available Commands*\n\n"

    # Group by KEY first
    for key, options in keys.items():
        text += f"*{key.capitalize()}*\n"

        for option in sorted(options):
            cmd = f"{option}__{key}"
            cmd = cmd.replace("_", "\\_")   # escape Telegram markdown
            text += f"/{cmd}\n"

        text += "\n"

    # Add standalone commands
    if standalone_cmds:
        text += "*Other Commands*\n"
        for cmd in sorted(standalone_cmds):
            cmd = cmd.replace("_", "\\_")
            text += f"/{cmd}\n"

    return text



@bot.message_handler(commands=["help"])
@authorized
def help_cmd(msg):
    bot.reply_to(msg, build_help_text(), parse_mode="Markdown")

@bot.message_handler(commands=['set'])
@authorized
def set_param(msg):
    global cfg
    cfg = load_config()
    parts = msg.text.split()
    if len(parts) != 3:
        bot.reply_to(msg, "Usage: /set <key> <value>")
        return

    key, value = parts[1], parts[2]

    if key not in cfg:
        bot.reply_to(msg, f"Invalid key. Available: {', '.join(cfg.keys())}")
        return

    # Auto cast value
    if value.isdigit():
        value = int(value)
    else:
        try:
            value = float(value)
        except:
            pass

    cfg[key] = value
    save_config(cfg)

    bot.reply_to(msg, f"✔ `{key}` updated to `{value}`")


# ----------------------------------------------------------------------
# MANUAL / OPTIONAL DESKTOP GUI SUPPORT
# ----------------------------------------------------------------------
def get_pyautogui():
    """Import PyAutoGUI only when a desktop operation is requested.

    This keeps the monitoring bot usable in headless Linux/systemd sessions.
    GUI actions still require an authorized graphical session (X11/Wayland).
    """
    try:
        import pyautogui
        return pyautogui
    except Exception as exc:
        print(f"[GUI] PyAutoGUI unavailable: {exc}")
        return None

def take_screenshot(path: str = None):
    """
    Takes a screenshot using pyautogui.
    Returns the file path of the saved image.
    """
    if path is None:
        path = f"{DATA_DIR}/screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"

    try:
        gui = get_pyautogui()
        if gui is None:
            return None
        img = gui.screenshot()
        img.save(path)
        return path
    except Exception as exc:
        print(f"[SCREENSHOT] Capture failed (desktop session may be unavailable): {exc}")
        return None
@bot.message_handler(commands=["screenshot"])
@authorized
def screenshot_cmd(msg):
    path = take_screenshot()
    if path:
        bot.reply_to(msg, "📸 Screenshot captured!")
        send_photo(path)
    else:
        bot.reply_to(msg, "❌ Screenshot unavailable. A graphical desktop session is required.")


@bot.message_handler(commands=['snapshot'])
@authorized
def snapshot_cmd(msg):
    global cfg

    was_motion_on = disable_motion()
    try:
        with camera_lock:
            cap = open_camera()
            if cap is None:
                print("[SNAPSHOT] Camera open failed")
                bot.reply_to(msg, "❌ Camera open failed")
                return

            ret, frame = cap.read()
            release_camera(cap)

            if not ret:
                print("[SNAPSHOT] Camera read failed")
                bot.reply_to(msg, "❌ Snapshot capture failed")
                return
    finally:
        if was_motion_on:
            enable_motion()

    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        bot.reply_to(msg, "❌ Snapshot encoding failed")
        return
    send_photo_bytes_async(buf.tobytes(), chat_id=msg.chat.id)
        
def snapshot_cmd1(msg):
    global cfg

    cam = open_video_capture(cfg[CAMERA_IDX_KEY])
    if cam is None:
        bot.reply_to(msg, "❌ Camera open failed.")
        return
    time.sleep(0.5)
    cam.read()
    time.sleep(1)
    ret, frame = cam.read()
    cam.release()

    if not ret:
        bot.reply_to(msg, "❌ Failed to capture snapshot.")
        return

    path = f"{DATA_DIR}/snapshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
    cv2.imwrite(path, frame)
    bot.send_photo(msg.chat.id, open(path, "rb"))

@bot.message_handler(commands=['record'])
@authorized
def cmd_record(msg):
    global cfg

    parts = msg.text.split()
    sec = int(parts[1]) if len(parts) > 1 else cfg[VIDEO_LENGTH_KEY]

    cam = open_video_capture(cfg[CAMERA_IDX_KEY])
    if cam is None:
        bot.reply_to(msg, "❌ Camera open failed")
        return
    fps = 20
    out_path = f"{DATA_DIR}/manual_record.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = None

    end = time.time() + sec
    while time.time() < end:
        ret, frame = cam.read()
        if not ret:
            break
        if writer is None:
            writer = cv2.VideoWriter(out_path, fourcc, fps, (frame.shape[1], frame.shape[0]))
        writer.write(frame)

    cam.release()
    if writer is not None:
        writer.release()

    bot.send_video(msg.chat.id, open(out_path, "rb"))


import sys
import os
@bot.message_handler(commands=["restart_service"])
@authorized
def restart_service(msg):
    bot.reply_to(msg, "♻ Restarting service...")
    disconnect_serial()
    bot.stop_polling()
    time.sleep(1)
    sys.exit(0)
    
@bot.message_handler(commands=["restart_service_hard"])
@authorized
def restart_service_hard(msg):
    bot.reply_to(msg, "♻ Restarting service...")
    disconnect_serial()
    bot.stop_polling()
    time.sleep(1)
    os._exit(0)
# ----------------------------------------------------------------------

# Arduino Pin Control
# ----------------------------------------------------------------------


# ---------------- CONFIG ----------------
BAUD_RATE = 115200
PIN = 9

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

ser = None


# ---------------- SERIAL FUNCTIONS ----------------

def connect_serial():
    global ser

    if serial is None:
        print("[SER] pyserial is unavailable; serial controls are disabled")
        return False

    if ser and ser.is_open:
        return True

    ports = serial.tools.list_ports.comports()
    print(f"Serial ports :{ports}")

    for port in ports:
        try:
            ser = serial.Serial(port.device, BAUD_RATE, timeout=1)
            time.sleep(2)  # Arduino reset delay
            send_message(f"Connected to {port.device}")
            print(f"Connected to {port.device}")
            return True
        except Exception as e:
            print(f"Error: {port.device}: {e}")
            send_message(f"Error: {port.device}: {e}")
            continue

    ser = None
    return False


def ensure_serial():
    global ser
    if ser is None or not ser.is_open:
        return connect_serial()
    return True


def send_serial(cmd, expect=None):
    global ser

    if not ensure_serial():
        return "❌ Arduino not found"

    try:
        ser.write((cmd + "\n").encode())
        for i in range(5):
            resp = ser.readline().decode().strip()
            if expect:
                if resp and expect in resp:
                    break
            else:
                return resp if resp else "No response"
        return resp if resp else "Timeout"
    except Exception as e:
        ser = None
        return f"Serial error: {e}"


def disconnect_serial():
    global ser

    if ser and ser.is_open:
        ser.close()
        ser = None
        send_message("🔌 Serial disconnected")
        return "🔌 Serial disconnected"

    return "Serial already disconnected"
    
# ----------------------------------------------------------------------
# Charge control
# ----------------------------------------------------------------------
# timing
PING_INTERVAL = 20          # seconds (must be < MCU PING_TIMEOUT)
BAT_CHECK_INTERVAL = 20     # seconds

# local state cache
_charger_state = None       # None | "ON" | "OFF"
last_bat_percent = 0

def _decide_and_control(bat_percent, plugged):
    """
    Decide charger command based on thresholds and send if needed.
    Uses hysteresis: ON when <= ON_THRESH, OFF when >= OFF_THRESH.
    """
    global _charger_state
    global last_bat_percent

    on_th = cfg.get(CHG_ON_THRESH_KEY)
    off_th = cfg.get(CHG_OFF_THRESH_KEY)

    if on_th is None or off_th is None:
        print("[CHG] Thresholds not configured")
        return
        
        
    

    # safety: ensure hysteresis ordering
    if on_th >= off_th:
        send_message(f"[CHG] Invalid thresholds: ON({on_th}) >= OFF({off_th})")
        print(f"[CHG] Invalid thresholds: ON({on_th}) >= OFF({off_th})")
        return
        
    

    # turn OFF when battery high
    if bat_percent >= off_th:
        if _charger_state != "OFF":
            resp = send_serial("CHG OFF")
            send_message(f"[CHG] OFF → {resp}")
            print(f"[CHG] OFF → {resp}")
            _charger_state = "OFF"

    # turn ON when battery low
    elif bat_percent <= on_th:
        if _charger_state != "ON":
            resp = send_serial("CHG ON")
            send_message(f"[CHG] ON → {resp}")
            print(f"[CHG] ON → {resp}")
            _charger_state = "ON"
    
    if last_bat_percent != bat_percent:
        send_message(f"[BAT] {bat_percent}% plugged={plugged} State={_charger_state}")

    last_bat_percent = bat_percent


def _send_ping():
    resp = send_serial("PING", "PONG")
    print(f"[PING] {resp}")


def charge_controller_loop():
    """
    Background loop:
      - ensures serial when enabled
      - sends heartbeat
      - monitors battery and controls charger
      - disconnects serial if control disabled
    """
    global _charger_state

    last_ping = 0

    while True:

        # -------- enable / disable control --------
        if not cfg.get(CHG_CONTROL_KEY, False):
            # control disabled → ensure serial closed
            disconnect_serial()
            _charger_state = None
            time.sleep(5)
            continue

        # ensure serial connection
        if not ensure_serial():
            print("[SER] Arduino not found")
            time.sleep(5)
            continue

        if psutil is None:
            print("[CHG] psutil is unavailable; battery monitoring is disabled")
            time.sleep(BAT_CHECK_INTERVAL)
            continue

        now = time.time()

        # -------- heartbeat --------
        #if now - last_ping >= PING_INTERVAL:
        _send_ping()
        #    last_ping = now

        # -------- battery monitoring --------
        battery = psutil.sensors_battery()

        if battery:
            bat_percent = battery.percent
            plugged = battery.power_plugged

            print(f"[BAT] {bat_percent}% plugged={plugged}")
            _decide_and_control(bat_percent, plugged)


        else:
            print("[BAT] Battery not detected")

        time.sleep(BAT_CHECK_INTERVAL)



# ---------------- TELEGRAM COMMANDS ----------------

@bot.message_handler(commands=["pin9_on"])
@authorized
def pin9_on(msg):
    resp = send_serial(f"SET {PIN} 1")
    bot.reply_to(msg, f"🟢 Pin {PIN} ON → {resp}")


@bot.message_handler(commands=["pin9_off"])
@authorized
def pin9_off(msg):
    resp = send_serial(f"SET {PIN} 0")
    bot.reply_to(msg, f"🔴 Pin {PIN} OFF → {resp}")


@bot.message_handler(commands=["pin9_status"])
@authorized
def pin9_status(msg):
    resp = send_serial(f"READ {PIN}")
    bot.reply_to(msg, f"📊 Pin {PIN} → {resp}")


@bot.message_handler(commands=["serial_disconnect"])
@authorized
def serial_disconnect(msg):
    resp = disconnect_serial()
    bot.reply_to(msg, resp)          

# ----------------------------------------------------------------------
# REMOTE
# ----------------------------------------------------------------------

def run_system_command(command):
    """Run a system command without assuming a particular Linux distribution."""
    try:
        subprocess.Popen(command, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except (OSError, FileNotFoundError) as exc:
        print(f"[SYSTEM] Command failed: {exc}")
        return False

def lock_workstation():
    if IS_WINDOWS:
        return run_system_command(["rundll32.exe", "user32.dll,LockWorkStation"])
    if IS_LINUX:
        # Prefer the desktop-session locker; fall back to common alternatives.
        for command in (["loginctl", "lock-session"], ["xdg-screensaver", "lock"],
                        ["gnome-screensaver-command", "--lock"]):
            if shutil.which(command[0]):
                return run_system_command(command)
    return False

def system_power_action(action):
    if action not in ("poweroff", "reboot", "suspend"):
        return False
    if IS_WINDOWS:
        commands = {
            "poweroff": ["shutdown", "/s", "/t", "1"],
            "reboot": ["shutdown", "/r", "/t", "1"],
            "suspend": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        }
        return run_system_command(commands[action])
    if IS_LINUX:
        commands = {
            "poweroff": ["systemctl", "poweroff"],
            "reboot": ["systemctl", "reboot"],
            "suspend": ["systemctl", "suspend"],
        }
        return run_system_command(commands[action])
    return False

@bot.message_handler(commands=['lock__PW'])
@authorized
def lock_pc(msg):
    ok = lock_workstation()
    bot.reply_to(msg, "🔐 Lock command sent." if ok else "❌ Lock is not supported in this session.")

@bot.message_handler(commands=['shutdown__PW'])
@authorized
def shutdown_cmd(msg):
    ok = system_power_action("poweroff")
    bot.reply_to(msg, "⚠️ Shutting down..." if ok else "❌ Shutdown command failed.")

@bot.message_handler(commands=['restart__PW'])
@authorized
def restart_cmd(msg):
    ok = system_power_action("reboot")
    bot.reply_to(msg, "🔄 Restarting..." if ok else "❌ Restart command failed.")

@bot.message_handler(commands=['sleep__PW'])
@authorized
def sleep_cmd(msg):
    ok = system_power_action("suspend")
    bot.reply_to(msg, "💤 Suspending..." if ok else "❌ Suspend command failed.")

import ctypes

def wake_screen():
    if IS_WINDOWS:
        HWND_BROADCAST = 0xFFFF
        WM_SYSCOMMAND = 0x0112
        SC_MONITORPOWER = 0xF170
        ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, -1)
        print("[SYSTEM] Screen wake signal sent")
        return True
    if IS_LINUX:
        # Works with common X11 desktop sessions; Wayland may restrict this.
        for command in (["xset", "dpms", "force", "on"], ["xset", "s", "reset"]):
            if shutil.which(command[0]):
                return run_system_command(command)
    return False

import time

def unlock_with_password():
    # Wake screen, then obtain GUI access only if a desktop session is available.
    wake_screen()
    time.sleep(1)

    gui = get_pyautogui()
    if gui is None:
        return False

    # Press a key to show login
    gui.press("space")
    time.sleep(1)

    # Optional: provide MONITOR_BOT_UNLOCK_PASSWORD through the environment.
    password = os.environ.get("MONITOR_BOT_UNLOCK_PASSWORD")
    if not password:
        print("[SYSTEM] Unlock password is not configured; refusing to type credentials.")
        return False
    gui.typewrite(password, interval=0.1)

    # Hit ENTER to log in
    gui.press("enter")

    print("[SYSTEM] Password entered and unlock attempted.")
    return True

def unlock_without_password():
    wake_screen()
    time.sleep(0.1)

    gui = get_pyautogui()
    if gui is None:
        return False

    gui.press("enter")
    gui.moveRel(1, 0)
    gui.press("enter")
    return True

def turn_off_display():
    if IS_WINDOWS:
        HWND_BROADCAST = 0xFFFF
        WM_SYSCOMMAND = 0x0112
        SC_MONITORPOWER = 0xF170
        ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)
        print("[SYSTEM] Display turned OFF.")
        return True
    if IS_LINUX and shutil.which("xset"):
        return run_system_command(["xset", "dpms", "force", "off"])
    print("[SYSTEM] Display-off is unavailable (Wayland/headless session or missing xset).")
    return False

@bot.message_handler(commands=["unlockk"])
@authorized
def cmd_unlockk(msg):
    unlock_with_password()  # or unlock_without_password()
    bot.reply_to(msg, "🔓 PC Unlock command sent.")

@bot.message_handler(commands=["wake__PC"])
@authorized
def cmd_wake(msg):
    wake_screen()
    bot.reply_to(msg, "🖥 Screen turned ON.")

@bot.message_handler(commands=["display_off__PC"])
@authorized
def cmd_display_off(msg):
    turn_off_display()
    bot.reply_to(msg, "📴 Display turned OFF.")


@bot.message_handler(commands=["unlock__PC"])
@authorized
def cmd_unlock(msg):
    unlock_without_password()
    bot.reply_to(msg, "🔓 Screen unlocked!")


@bot.message_handler(commands=["brightness"])
@authorized
def brightness_cmd(msg):
    parts = msg.text.split()
    if len(parts) != 2:
        bot.reply_to(msg, "Usage: /brightness <0-100>")
        return

    level = int(parts[1])
    set_brightness(level)
    bot.reply_to(msg, f"💡 Brightness set to {level}%")


def set_brightness(level):
    level = int(max(0, min(100, level)))
    if IS_WINDOWS:
        cmd = f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{level})"
        result = subprocess.run(["powershell", "-Command", cmd],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return result.returncode == 0

    if IS_LINUX:
        # Laptop panels are exposed through /sys/class/backlight/<device>/.
        backlight_root = Path("/sys/class/backlight")
        devices = list(backlight_root.glob("*"))
        if not devices:
            print("[SYSTEM] No Linux backlight device found.")
            return False
        device = devices[0]
        try:
            maximum = int((device / "max_brightness").read_text().strip())
            (device / "brightness").write_text(str(round(maximum * level / 100)))
            return True
        except (OSError, ValueError) as exc:
            print(f"[SYSTEM] Brightness update failed: {exc}")
            return False
    return False





def play_wav(path):
    global ignore_audio
    if sf is None or sd is None:
        return False
    data, fs = sf.read(path, dtype='float32')
    # Ignore audio trigger temporarily
    ignore_audio = True
    sd.play(data, fs)
    sd.wait()
    ignore_audio = False
    return True


@bot.message_handler(content_types=['voice'])
@authorized
def handle_voice(message):
    if AudioSegment is None or effects is None or sf is None or sd is None:
        bot.reply_to(message, "Voice playback is unavailable: audio libraries are missing.")
        return
    file_info = bot.get_file(message.voice.file_id)
    ogg_path = f"{DATA_DIR}/voice.ogg"
    wav_path = f"{DATA_DIR}/voice.wav"

    downloaded = bot.download_file(file_info.file_path)
    with open(ogg_path, 'wb') as f:
        f.write(downloaded)

    # Convert OGG → WAV
    #AudioSegment.from_ogg(ogg_path).export(wav_path, format="wav")
    AudioSegment.from_ogg(ogg_path)
    audio = AudioSegment.from_ogg(ogg_path)
    audio = effects.normalize(audio)
    audio = audio.apply_gain(10)
    audio.export(wav_path, format="wav")
    
    play_wav(wav_path)
    bot.reply_to(message, "🔊 Voice played")

@bot.message_handler(content_types=['audio'])
@authorized
def handle_audio(message):
    global manual_audio_trigger
    file_info = bot.get_file(message.audio.file_id)
    audio_path = f"{DATA_DIR}/{message.audio.file_name}"

    downloaded = bot.download_file(file_info.file_path)
    with open(audio_path, 'wb') as f:
        f.write(downloaded)
    
    if not play_wav(audio_path):
        bot.reply_to(message, "Audio playback is unavailable: audio libraries are missing.")
        return
    manual_audio_trigger = True
    bot.reply_to(message, "🎵 Audio played")

# ----------------------------------------------------------------------
# SENDING HELPERS
# ----------------------------------------------------------------------
def _run_bg(fn, *args, **kwargs):
    def _worker():
        try:
            fn(*args, **kwargs)
        except Exception as e:
            print(f"[BG] Error: {e}")

    threading.Thread(target=_worker, daemon=True).start()

def send_photo_bytes_async(data, caption=None, chat_id=None):
    target = CHAT_ID if chat_id is None else chat_id

    def _send():
        bot.send_photo(target, io.BytesIO(data), caption=caption)

    _run_bg(_send)

def send_photo_frame_async(bgr, caption=None, chat_id=None, quality=75):
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        print("[PHOTO] JPEG encode failed")
        return False
    send_photo_bytes_async(buf.tobytes(), caption=caption, chat_id=chat_id)
    return True

def send_photo(path):
    print(f"Image : {path}")
    with open(path, "rb") as f:
        bot.send_photo(CHAT_ID, f)

def send_video(path):
    print(f"Video : {path}")
    with open(path, "rb") as f:
        bot.send_video(CHAT_ID, f)

def send_message(msg, markdown=False):
    print(f"Message : {msg}")
    if markdown:
        bot.send_message(CHAT_ID, msg, parse_mode="Markdown")
    else:
        bot.send_message(CHAT_ID, msg)

# ----------------------------------------------------------------------
# VIDEO + AUDIO RECORDING USING FFMPEG
# ----------------------------------------------------------------------
def record_video_with_audio(duration=5):
    filename = f"motion_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"

    if IS_WINDOWS:
        cmd = [
            "ffmpeg", "-y", "-t", str(duration),
            "-f", "dshow",
            "-i", cfg.get("ffmpeg_audio_device", "audio=Microphone (Realtek Audio)"),
            "-f", "dshow",
            "-i", cfg.get("ffmpeg_video_device", "video=Integrated Camera"),
            "-vcodec", "libx264", "-acodec", "aac", filename
        ]
    elif IS_LINUX:
        cmd = [
            "ffmpeg", "-y", "-t", str(duration),
            "-f", "alsa", "-i", cfg.get("ffmpeg_audio_device", "default"),
            "-f", "v4l2", "-i", cfg.get("ffmpeg_video_device", "/dev/video0"),
            "-vcodec", "libx264", "-acodec", "aac", filename
        ]
    else:
        print("[FFMPEG] Audio/video capture is not configured for this OS.")
        return None

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        print(f"[FFMPEG] Recording failed: {result.stderr.decode(errors='replace')}")
        return None
    return filename

# ----------------------------------------------------------------------
# AUDIO MONITOR
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# AUDIO MONITOR  (UPGRADED)
# ----------------------------------------------------------------------
AUDIO_DEVICE = None
SAMPLE_RATE = 16000
CHANNELS = 1

PRE_SECONDS = 3
POST_SECONDS = 5
THRESHOLD = 0.15
AUDIO_COOLDOWN = 10

# single rolling buffer
audio_buffer = deque(maxlen=(PRE_SECONDS + POST_SECONDS) * SAMPLE_RATE)

# state
recording = False
record_end_time = 0
last_audio_detect = 0
ignore_audio = False
manual_audio_trigger = False

# ---- Global audio stats ----
avg_noise = 0.0           # exponential moving average
avg_noise_init = False    # to handle first sample
NOISE_ALPHA = 0.05        # smoothing factor (0.01–0.1 recommended)

def audio_callback(indata, frames, time_info, status):
    global recording, record_end_time, last_audio_detect, cfg
    global avg_noise, avg_noise_init, ignore_audio, manual_audio_trigger

    audio = indata[:, 0]

    # Always fill rolling buffer
    if cfg[AUDIO_RECORD_KEY]:
        audio_buffer.extend(audio)

    # Current volume (RMS-like)
    volume = np.linalg.norm(audio)

    # -------- Average noise update --------
    if not avg_noise_init:
        avg_noise = volume
        avg_noise_init = True
    else:
        avg_noise = (1 - NOISE_ALPHA) * avg_noise + NOISE_ALPHA * volume
    # -------------------------------------
    
    
    now = time.time()
    if (volume > (cfg[AUDIO_THRESHOLD_KEY])/2):
        print(f"[AUDIO] Noise detected: {volume:.3f}")
    
    if ((volume > cfg[AUDIO_THRESHOLD_KEY]
            and not recording
            and (now - last_audio_detect) > AUDIO_COOLDOWN
            and ignore_audio == False)) or manual_audio_trigger:
            
        if manual_audio_trigger:
            manual_audio_trigger = False
        last_audio_detect = now
    
        # Start recording POST_SECONDS
        if cfg[AUDIO_RECORD_KEY]:
            recording = True
            record_end_time = now + POST_SECONDS
        else:
            _run_bg(
                send_message,
                f"🔊 Noise detected: {volume:.3f}\n/{bot_commands[AUDIO_KEY][0]}",
            )
        if cfg.get(DISPLAY_ON_NOISE_KEY, False):
            print("[DISPLAY] Turning ON due to noise")
            _run_bg(wake_screen)
    # Continue recording if triggered
    if recording:
        if now >= record_end_time:
            print("[AUDIO] Recording finished → saving")
            if cfg[AUDIO_RECORD_KEY]:
                clip_copy = np.array(audio_buffer)
                audio_buffer.clear()
                _run_bg(_write_and_send_clip, clip_copy)
            else:
                audio_buffer.clear()
            recording = False


def _write_and_send_clip(full_audio):
    """Encode WAV in memory and upload with caption in a single background HTTPS call."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((full_audio * 32767).astype(np.int16).tobytes())
    buf.seek(0)
    buf.name = f"noise_{datetime.now().strftime('%Y%m%d_%H%M%S')}.wav"
    print(f"[AUDIO] Sending clip: {buf.name}")
    bot.send_audio(CHAT_ID, buf, caption=f"🔊 Noise detected!\n/{bot_commands[AUDIO_KEY][0]}")


def save_and_send_clip(send_to_telegram: bool):
    """Save buffer containing 3 sec before + POST_SECONDS after noise"""
    if not send_to_telegram:
        audio_buffer.clear()
        return

    full_audio = np.array(audio_buffer)
    audio_buffer.clear()
    _run_bg(_write_and_send_clip, full_audio)


def audio_monitor():
    if sd is None:
        print("[AUDIO] sounddevice is unavailable; audio monitoring is disabled")
        while True:
            time.sleep(60)

    print("🎤 Audio monitoring started...")

    stream = None

    while True:
        global cfg


        if cfg[AUDIO_KEY]:
            # open stream if not already open
            if stream is None:
                print("[AUDIO] Enabling audio input stream")
                stream = sd.InputStream(
                    device=AUDIO_DEVICE,
                    channels=CHANNELS,
                    samplerate=SAMPLE_RATE,
                    callback=audio_callback
                )
                stream.start()
        else:
            # close stream if open
            if stream is not None:
                print("[AUDIO] Disabling audio input stream")
                stream.stop()
                stream.close()
                stream = None

        time.sleep(0.5)  # avoid busy-loop wakeups on single-core ARM11

# ----------------------------------------------------------------------
# MOTION DETECTION
# ----------------------------------------------------------------------

#@bot.message_handler(commands=["set_alarm"])
def set_alarm(msg):
    parts = msg.text.split()
    if len(parts) < 2:
        bot.reply_to(msg, "Usage: /set_alarm <beep|file|tts|siren>")
        return

    typ = parts[1].lower()
    if typ not in ["beep", "file", "tts", "siren"]:
        bot.reply_to(msg, "❌ Invalid type. Use: beep, file, tts, siren")
        return

    global cfg
    cfg["motion_alarm_type"] = typ
    save_config(cfg)
    bot.reply_to(msg, f"🔔 Alarm type set to: {typ}")

#@bot.message_handler(commands=["set_alarm_duration"])
def set_alarm_duration(msg):
    parts = msg.text.split()
    if len(parts) != 2:
        bot.reply_to(msg, "Usage: /set_alarm_duration <seconds>")
        return

    sec = int(parts[1])
    global cfg
    cfg["motion_alarm_duration"] = sec
    save_config(cfg)

    bot.reply_to(msg, f"⏱ Alarm duration set to {sec} seconds")

try:
    import winsound  # Windows only
except ImportError:
    winsound = None
#@bot.message_handler(commands=["alarm"])
def trigger_alarm(msg = None):
    global cfg

    if not cfg[MOTION_ALARAM_KEY]:
        return

    if (sd is None or sf is None) and cfg.get("motion_alarm_type") in ("beep", "file", "siren") and winsound is None:
        print("[ALARM] Audio playback is unavailable: audio libraries are missing")
        return

    alarm_type = cfg["motion_alarm_type"]
    duration = cfg["motion_alarm_duration"] * 1000

    print(f"[ALARM] Triggering motion alarm type={alarm_type}")

    if alarm_type == "beep":
        if winsound is not None:
            winsound.Beep(2000, duration)
        else:
            sample_rate = 44100
            t = np.arange(int(sample_rate * duration / 1000.0)) / sample_rate
            tone = 0.25 * np.sin(2 * np.pi * 2000 * t)
            sd.play(tone.astype(np.float32), sample_rate)
            sd.wait()

    elif alarm_type == "file":
        try:
            data, fs = sf.read(cfg["motion_alarm_file"])
            sd.play(data, fs)
            time.sleep(cfg["motion_alarm_duration"])
            sd.stop()
        except:
            print("❌ Failed to play alarm file.")


    elif alarm_type == "siren":
        if winsound is not None:
            for i in range(cfg["motion_alarm_duration"]):
                winsound.Beep(2000, 300)
                winsound.Beep(1000, 300)
        else:
            sample_rate = 44100
            for frequency in (2000, 1000) * cfg["motion_alarm_duration"]:
                t = np.arange(int(sample_rate * 0.3)) / sample_rate
                tone = 0.25 * np.sin(2 * np.pi * frequency * t)
                sd.play(tone.astype(np.float32), sample_rate)
                sd.wait()

def release_camera(cap):
    if cap is not None:
        try:
            cap.release()
            if not IS_RASPBERRY_PI:
                time.sleep(2)
        except Exception:
            pass
    return None


def open_camera():
    cap = open_video_capture(cfg[CAMERA_IDX_KEY])
    if cap is None:
        return None

    # Brief warmup for V4L2/GPU AE/AWB
    for _ in range(3):
        cap.read()
        time.sleep(0.05)

    return cap
    
def motion_monitor_new():

    print("[MOTION] Motion detection started")

    cap = None
    last_gray = None
    cooldown_until = 0

    rate_limit = False
    adap_last = 0

    global cfg, last_audio_detect

    while True:

        # ------------------------------------------------
        # MOTION DISABLED
        # ------------------------------------------------
        if not cfg[MOTION_KEY]:

            if cap is not None:
                with camera_lock:
                    cap = release_camera(cap)

                last_gray = None
                print("[MOTION] Disabled → camera released")

            time.sleep(1)
            continue

        now = time.time()

        # ------------------------------------------------
        # ADAPTIVE MODE
        # ------------------------------------------------
        if cfg[ADAP_MOTION_KEY]:

            if cfg[ADAP_MOTION_TRIGGERS_KEY] == ADAP_MOTION_TRIGGERS_OPTIONS[1]:

                silence = now - last_audio_detect

                if silence > cfg[ADAP_MOTION_TIMEOUT_KEY]:
                    if not rate_limit:
                        rate_limit = True
                        adap_last = 0
                        print("[ADAP] Rate Limit ENABLED")
                else:
                    if rate_limit:
                        rate_limit = False
                        print("[ADAP] Rate Limit DISABLED")

            else:
                if not rate_limit:
                    rate_limit = True
                    adap_last = 0
                    print("[ADAP] Rate Limit ENABLED")

        # ------------------------------------------------
        # ADAPTIVE RATE LIMIT
        # ------------------------------------------------
        if rate_limit:

            if (now - adap_last) < cfg[ADAP_MOTION_RATE_KEY]:

                if cap is not None:
                    with camera_lock:
                        cap = release_camera(cap)

                    last_gray = None
                    print("[ADAP] Camera released (rate limit)")

                time.sleep(cfg[MOTION_RATE_KEY] / 1000.0)
                continue

            adap_last = now

        # ------------------------------------------------
        # OPEN CAMERA
        # ------------------------------------------------
        if cap is None:

            with camera_lock:
                cap = open_camera()

            if cap is None:
                print("[MOTION] Camera open failed")
                time.sleep(2)
                continue

            with camera_lock:
                ret, frame = cap.read()

            if not ret:
                with camera_lock:
                    cap = release_camera(cap)

                time.sleep(1)
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            last_gray = cv2.GaussianBlur(gray, (21, 21), 0)

        # ------------------------------------------------
        # READ FRAME
        # ------------------------------------------------
        with camera_lock:
            ret, frame = cap.read()

        if not ret:
            print("[MOTION] Camera read failed → reopening")

            with camera_lock:
                cap = release_camera(cap)

            last_gray = None
            time.sleep(1)
            continue

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (21, 21), 0)

        if last_gray is None:
            last_gray = gray
            continue

        # ------------------------------------------------
        # MOTION DETECTION
        # ------------------------------------------------
        diff = cv2.absdiff(last_gray, gray)
        last_gray = gray

        thresh = cv2.threshold(
            diff,
            cfg[MOTION_SENSITIVITY_KEY],
            255,
            cv2.THRESH_BINARY
        )[1]

        thresh = cv2.dilate(thresh, None, iterations=2)

        contours, _ = cv2.findContours(
            thresh,
            cv2.RETR_EXTERNAL,
            cv2.CHAIN_APPROX_SIMPLE
        )

        # ------------------------------------------------
        # COOLDOWN
        # ------------------------------------------------
        if time.time() < cooldown_until:
            time.sleep(cfg[MOTION_RATE_KEY] / 1000.0)
            continue

        detected = any(
            cv2.contourArea(c) > cfg[MOTION_AREA_KEY]
            for c in contours
        )

        # ------------------------------------------------
        # MOTION EVENT
        # ------------------------------------------------
        if detected:

            send_message(
                f"🚨 *Motion detected!*\n/{bot_commands[MOTION_KEY][0]}"
            )

            photo_path = f"{DATA_DIR}/motion_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"

            cv2.imwrite(photo_path, frame)
            send_photo(photo_path)

            if cfg[VIDEO_KEY]:
                video = record_video_with_audio(cfg[VIDEO_LENGTH_KEY])
                send_video(video)

            cooldown_until = time.time() + cfg[MOTION_COOL_KEY]

        # ------------------------------------------------
        # LOOP DELAY
        # ------------------------------------------------
        time.sleep(cfg[MOTION_RATE_KEY] / 1000.0)

def motion_monitor():
    print("🎥 Motion detection started...")
    cap = None
    gray1 = None
    cooldown_until = 0
    rate_limit = False
    adap_last = 0
    frame2 = None
    last_frame = None
    last_gray = None
    global cfg, last_audio_detect
    while True:
        

        if not cfg[MOTION_KEY]:
            # Motion disabled → release camera if open
            if cap is not None:
                cap.release()
                cap = None
                gray1 = None
                last_frame = None
                last_gray = None
                print("[MOTION] Disabled → camera released")
            _motion_cam_released.set()
            time.sleep(0.2)
            continue

        now = time.time()

        # ================= ADAPTIVE MODE LOGIC =================
        if cfg[ADAP_MOTION_KEY]:
            if cfg[ADAP_MOTION_TRIGGERS_KEY] == ADAP_MOTION_TRIGGERS_OPTIONS[1]:
                silence = now - last_audio_detect
                #print(f"[ADAP] Voice Trigger: {silence:.2f}s")
                # ---- ENTER adaptive mode ----
                if silence > cfg[ADAP_MOTION_TIMEOUT_KEY]:
                    if not rate_limit:
                        rate_limit = True
                        adap_last = 0
                        print("[ADAP] Rate Limit ENABLED")

                # ---- EXIT adaptive mode ----
                else:
                    if rate_limit:
                        rate_limit = False
                        print("[ADAP] Rate Limit DISABLED")
            else:
                if not rate_limit:
                    rate_limit = True
                    adap_last = 0
                    print("[ADAP] Rate Limit ENABLED")
                        
            

        # ================= ADAPTIVE RATE LIMIT =================
        if rate_limit and cfg[ADAP_MOTION_KEY]:
            if (now - adap_last) < cfg[ADAP_MOTION_RATE_KEY]:
                # release camera while skipping
                if cap is not None:
                    cap.release()
                    cap = None
                    gray1 = None
                    last_frame = None
                    last_gray = None
                    print("[ADAP] Camera released (adaptive skip)")
                _motion_cam_released.set()

                time.sleep(cfg[MOTION_RATE_KEY] / 1000.0)
                #print("[ADAP] Skip motion (rate limited)")
                continue

            adap_last = now
            print("[ADAP] Adaptive capture allowed")

        # ================= CAMERA OPEN =================
        if cap is None or not cap.isOpened():
            if not cfg[MOTION_KEY]:
                _motion_cam_released.set()
                continue
            _motion_cam_released.clear()
            cap = open_video_capture(cfg[CAMERA_IDX_KEY])
            if cap is None:
                _motion_cam_released.set()
                print("[MOTION] Camera open failed; retrying")
                time.sleep(2)
                continue

            if last_frame is None:
                ret, last_frame = cap.read()
                if not ret:
                    cap.release()
                    cap = None
                    last_frame = None
                    last_gray = None
                    _motion_cam_released.set()
                    continue
                last_gray = cv2.GaussianBlur(frame_to_motion_gray(last_frame), (7, 7), 0)

        # ================= FRAME PROCESS =================

        gray1 = last_gray

        ret, frame2 = cap.read()
        if not ret:
            cap.release()
            cap = None
            last_frame = None
            last_gray = None
            _motion_cam_released.set()
            continue

        last_frame = frame2

        gray2 = cv2.GaussianBlur(frame_to_motion_gray(frame2), (7, 7), 0)
        last_gray = gray2

        if time.time() < cooldown_until:
            time.sleep(cfg[MOTION_RATE_KEY] / 1000.0)
            continue

        diff = cv2.absdiff(gray1, gray2)

        thresh = cv2.threshold(
            diff, cfg[MOTION_SENSITIVITY_KEY], 255, cv2.THRESH_BINARY
        )[1]
        thresh = cv2.dilate(thresh, None, iterations=1)

        contours, _ = cv2.findContours(
            thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )

        # Scale configured area threshold to match 4x4 downscaled motion frame
        min_area = max(1, cfg[MOTION_AREA_KEY] / 16.0)
        detected = any(cv2.contourArea(c) > min_area for c in contours)

        if detected:
            caption = f"🚨 Motion detected!\n/{bot_commands[MOTION_KEY][0]}"
            send_photo_frame_async(frame2, caption=caption, quality=75)

            if cfg[VIDEO_KEY]:
                def _record_and_send():
                    video = record_video_with_audio(cfg[VIDEO_LENGTH_KEY])
                    send_video(video)
                _run_bg(_record_and_send)

            cooldown_until = time.time() + cfg[MOTION_COOL_KEY]

        time.sleep(cfg[MOTION_RATE_KEY] / 1000.0)

def motion_monitor1():
    print("🎥 Motion detection started...")
    cap = None
    gray1 = None
    cooldown_until = 0
    rate_limit = False
    adap_last = 0
    
   
    while True:
        #cfg = load_config()
        global cfg, last_audio_detect
        
        if cfg[MOTION_KEY]:
            # all adaptive logic inside this. if false it will comntinue to work as usual
            if cfg[ADAP_MOTION_KEY]:
                now = time.time()
                print(f"[ADAP] Adaptive time : {(now - last_audio_detect)}")
                #print(f"Adaptive time : {last_audio_detect}")
                if (now - last_audio_detect) > cfg[ADAP_MOTION_TIMEOUT_KEY]:
                    if rate_limit == False:
                        rate_limit = True
                        print(f"[ADAP] Adaptive Mode : {rate_limit}")
                        
                else:
                    if rate_limit:
                        rate_limit = False
                        print(f"[ADAP] Adaptive Mode : {rate_limit}")
                        
                # Skip motion detection to work by slow rate
                #if rate_limit:
                if rate_limit:
                    print(f"[ADAP] Adaptive Rate : {(now - adap_last)}")
                    if (now - adap_last) > cfg[ADAP_MOTION_RATE_KEY]:
                        adap_last = now
                        print(f"[ADAP] Adaptive Mode : Capture")
                    else:
                    # Motion disabled → release camera if open
                        if cap is not None:
                            cap.release()
                            cap = None
                            gray1 = None
                            print("[MOTION] Disabled → camera released")
                        time.sleep(cfg[MOTION_RATE_KEY]/1000.0)
                        print(f"[ADAP] Adaptive Mode : Skip")
                        continue
            # Open camera if not already opened
            if cap is None or not cap.isOpened():
                cap = open_video_capture(cfg[CAMERA_IDX_KEY])
                if cap is None:
                    print("[MOTION] Camera open failed")
                    time.sleep(2)
                    continue
                ret, frame1 = cap.read()
                if not ret:
                    continue
                gray1 = frame_to_gray(frame1)
                gray1 = cv2.GaussianBlur(gray1, (21, 21), 0)
                gray1 = cv2.equalizeHist(gray1)

            ret, frame2 = cap.read()
            if not ret:
                continue

            gray2 = frame_to_gray(frame2)
            gray2 = cv2.GaussianBlur(gray2, (21, 21), 0)
            gray2 = cv2.equalizeHist(gray2)
            
            diff = cv2.absdiff(gray1, gray2)
            gray1 = gray2

            thresh = cv2.threshold(diff, cfg[MOTION_SENSITIVITY_KEY], 255, cv2.THRESH_BINARY)[1]
            thresh = cv2.dilate(thresh, None, iterations=2)

            contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

            if time.time() < cooldown_until:
                continue

            detected = False
            for c in contours:
                if cv2.contourArea(c) > cfg[MOTION_AREA_KEY]:
                    detected = True
                    break

            if detected:
                #trigger_alarm()
                send_message("🚨 *Motion detected!*")
                photo_path = f"photo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                cv2.imwrite(photo_path, frame2)
                send_photo(photo_path)

                if cfg[VIDEO_KEY]:
                    video = record_video_with_audio(cfg[VIDEO_LENGTH_KEY])
                    send_video(video)
                cooldown_until = time.time() + cfg[MOTION_COOL_KEY]  # avoid spamming
            
            
            #if rate_limit:
            #    time.sleep(cfg[ADAP_MOTION_RATE_KEY]/1000.0)
            #else:
            time.sleep(cfg[MOTION_RATE_KEY]/1000.0)

        else:
            # Motion disabled → release camera if open
            if cap is not None:
                cap.release()
                cap = None
                gray1 = None
                print("[MOTION] Disabled → camera released")

            time.sleep(1)
            
 



try:
    import psutil
except ImportError:
    psutil = None

def get_cpu_temp():
    if psutil is None:
        return None
    try:
        temps = psutil.sensors_temperatures()
        if "coretemp" in temps:
            return temps["coretemp"][0].current
        for k, v in temps.items():
            return v[0].current
    except:
        return None
        
import ctypes

_last_percent = None
_last_time = None
_last_rate = 0.0
_last_plugged = None

MIN_INTERVAL = 300      # 5 minutes minimum
SMOOTH_ALPHA = 0.3      # smoothing

def get_battery_drain_rate():
    global _last_percent, _last_time, _last_rate, _last_plugged

    if psutil is None:
        return 0.0
    b = psutil.sensors_battery()
    if not b:
        return 0.0

    now = time.time()

    # Detect plug/unplug event
    if _last_plugged is None:
        _last_plugged = b.power_plugged

    if b.power_plugged != _last_plugged:
        # Reset measurement on state change
        _last_plugged = b.power_plugged
        _last_percent = None
        _last_time = None
        _last_rate = 0.0
        return 0.0

    # Ignore rate while charging
    if b.power_plugged:
        return 0.0

    # First measurement
    if _last_percent is None:
        _last_percent = b.percent
        _last_time = now
        return 0.0

    elapsed = now - _last_time
    if elapsed < MIN_INTERVAL:
        return round(_last_rate, 2)

    delta_p = _last_percent - b.percent
    delta_t = elapsed / 3600

    if delta_p <= 0 or delta_t <= 0:
        _last_percent = b.percent
        _last_time = now
        return round(_last_rate, 2)

    rate = delta_p / delta_t

    # smoothing
    _last_rate = (
        rate if _last_rate == 0
        else (1 - SMOOTH_ALPHA) * _last_rate + SMOOTH_ALPHA * rate
    )

    _last_percent = b.percent
    _last_time = now

    return round(_last_rate, 2)

def generate_full_status_text():
    if psutil is None:
        return "System metrics unavailable: psutil is not installed."
    cpu = psutil.cpu_percent()
    ram = psutil.virtual_memory().percent
    disk = psutil.disk_usage('/').percent
    uptime = (time.time() - psutil.boot_time()) / 3600
    
    battery = psutil.sensors_battery()
    temp = get_cpu_temp()

    if battery:
        plugged = battery.power_plugged
        bat_state = "Charging" if plugged else "On Battery"
        bat_percent = battery.percent
        drain = get_battery_drain_rate()
        b = psutil.sensors_battery()
        bat_txt = (
            f"Battery: {bat_percent}% ({bat_state})\n"
            f"Drain Rate: {drain}%/hr\n"
            f"Remaining: {b.secsleft/60/60:.2f}hr\n"
            
        )
    else:
        bat_txt = "Battery: Not detected\n"

    global cfg
    global avg_noise
    
    text = (f"*System Status*\n\n"
            f"CPU: {cpu}%\n"
            f"RAM: {ram}%\n"
            f"Disk: {disk}%\n"
            f"Uptime: {uptime:.1f} hours\n"
            f"CPU Temp: {temp}°C\n"
            f"{bat_txt}\n"
            f"Motion: `{cfg[MOTION_KEY]}\n"
            f"Audio Monitor: `{cfg[AUDIO_KEY]}\n"
            #f"Video Recording: `{cfg[VIDEO_KEY]}\n"
            #f"Audio Recording: `{cfg[AUDIO_KEY]}\n"
            f"Camera Index: {cfg[CAMERA_IDX_KEY]}\n"
            f"Noise Avg: {avg_noise:.2f}\n"
            f"\n*Command*\n"
            f"/status\n"
            f"/help\n"
            +"\n"
            +"\n".join(f"/{cmd}" for cmd in bot_commands[AUDIO_KEY])
            +"\n\n"
            +"\n".join(f"/{cmd}" for cmd in bot_commands[AUDIO_RECORD_KEY])
            +"\n\n"
            +"\n".join(f"/{cmd}" for cmd in bot_commands[MOTION_KEY])
            )
    text = text.replace("_", "\\_")   # escape Telegram markdown

    return (text)

last_plug = None
STATUS_REPORT_INTERVAL = 60  # seconds

def system_monitor():
    global last_plug

    print("📡 Full system monitoring started...")
    
    last_status_time = 0

    while True:
    
        global cfg
        
        if cfg[SYSTEM_MONITOR_KEY]:
            if psutil is None:
                time.sleep(STATUS_REPORT_INTERVAL)
                continue
            bat = psutil.sensors_battery()

            # Charger plug/unplug
            if bat:
                plugged = bat.power_plugged
                if last_plug is None:
                    last_plug = plugged
                elif plugged != last_plug:
                    if plugged:
                        send_message(f"🔌 Charger plugged in.\nBattery: {bat.percent}%")
                    else:
                        send_message(f"⚡ Charger unplugged!\nBattery: {bat.percent}%")
                    last_plug = plugged

            # -------------------------
            # 📤 Periodic FULL STATUS
            # -------------------------
            now = time.time()
            if now - last_status_time >= cfg[SYSTEM_MONITOR_INTERVAL_KEY]:
                status_text = generate_full_status_text()
                _run_bg(send_message, status_text, markdown=True)
                last_status_time = now
            time.sleep(5)
        else:
            time.sleep(15)

@bot.message_handler(func=lambda msg: True)
@authorized
def fallback_block(msg):

    if msg.from_user.id != CHAT_ID:
        print(f"Blocked user {msg.from_user.id}")
        send_message(f"Blocked user {msg.from_user.id}")

# @bot.message_handler(commands=["help"])

# ----------------------------------------------------------------------
# START SYSTEM
# ----------------------------------------------------------------------

def run_audio():
    while True:
        try:
            audio_monitor()
        except Exception as e:
            print(f"[Audio] Crash Error: {e}")
            send_message(f"[Audio] Crash Error: {e}")
            time.sleep(10)

def run_motion():
    while True:
        try:
            motion_monitor()
        except Exception as e:
            print(f"[Motion] Crash Error: {e}")
            send_message(f"[Motion] Crash Error: {e}")
            time.sleep(10)

def run_system():
    while True:
        try:
            system_monitor()
        except Exception as e:
            print(f"[System] Crash Error: {e}")
            send_message(f"[System] Crash Error: {e}")
            time.sleep(10)

def run_charge():
    while True:
        try:
            charge_controller_loop()
        except Exception as e:
            print(f"[ChargeControl] Crash Error: {e}")
            send_message(f"[ChargeControl] Crash Error: {e}")
            time.sleep(10)

t1 = threading.Thread(target=run_audio, daemon=True, name="AudioThread")
t2 = threading.Thread(target=run_motion, daemon=True, name="MotionThread")
t3 = threading.Thread(target=run_system, daemon=True, name="SystemThread")
t4 = threading.Thread(target=run_charge, daemon=True, name="ChargeThread")
t1.start()
t2.start()
t3.start()
t4.start()

#threading.Thread(target=bot.infinity_polling, daemon=True).start()

_run_bg(send_message, "*************** System running ***************")

telebot.apihelper.CONNECT_TIMEOUT = 10
telebot.apihelper.READ_TIMEOUT = 30
while True:
    try:
        print("[Bot] Polling started")
        bot.infinity_polling(
            timeout=25,
            long_polling_timeout=20,
            skip_pending=True
        )
    except Exception as e:
        print(f"[Bot] Polling crash: {e}")
        time.sleep(5)
