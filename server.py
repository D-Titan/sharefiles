#!/usr/bin/env python3
"""
Family Home Share - Mobile-to-Mobile Hotspot Edition (V17.0)
Engine: V13/V14/V16.1's proven Raw Binary Sequential Streaming (100% intact).
Updates:
  - Separated Host UI (/host, localhost-only) & Receiver UI (/, LAN clients)
    sharing the exact same Apple-inspired Light/Dark CSS theme.
  - Graphical Host Folder Picker with Android quick-storage chips (Downloads, DCIM, etc.).
  - Zero-dependency inline SVG QR Code generator (no Pillow/C-extensions needed on Android).
  - Offline Hotspot IP discovery via kernel /proc/net/fib_trie & subnet probes
    (works with Mobile Data completely OFF).
  - Android WakeLock, WifiLock, and TCP Keep-Alive to prevent mid-transfer stalls.
"""

import os
import sys
import socket
import hmac
import http.server
import socketserver
import urllib.parse
import secrets
import threading
import time
import json
import zipfile
import shutil
import string

# --- ENSURE QRCODE LIBRARY IS INSTALLED ---
try:
    import qrcode
except ImportError:
    print("=" * 70)
    print(" [FATAL ERROR] The 'qrcode' python library is not installed.")
    print(" Please run:  pip install qrcode")
    print("=" * 70)
    sys.exit(1)

# --- PLATFORM & ANDROID ENVIRONMENT DETECTION ---
IS_ANDROID = ('ANDROID_ARGUMENT' in os.environ) or ('ANDROID_BOOTLOGO' in os.environ) or os.path.exists('/storage/emulated/0')
ANDROID_WAKE_LOCK = None
ANDROID_WIFI_LOCK = None


def init_android_environment():
    """Requests storage permissions & acquires WakeLock/WifiLock on Android."""
    global ANDROID_WAKE_LOCK, ANDROID_WIFI_LOCK
    if not IS_ANDROID:
        return
    try:
        from jnius import autoclass
        PythonActivity = autoclass('org.kivy.android.PythonActivity')
        Context = autoclass('android.content.Context')
        BuildVersion = autoclass('android.os.Build$VERSION')
        activity = PythonActivity.mActivity

        # 1. Request All Files Access on Android 11+ (API 30+) or Legacy Storage Permissions
        if BuildVersion.SDK_INT >= 30:
            Environment = autoclass('android.os.Environment')
            if not Environment.isExternalStorageManager():
                Intent = autoclass('android.content.Intent')
                Settings = autoclass('android.provider.Settings')
                Uri = autoclass('android.net.Uri')
                intent = Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION)
                uri = Uri.fromParts("package", activity.getPackageName(), None)
                intent.setData(uri)
                activity.startActivity(intent)
        else:
            from android.permissions import request_permissions, Permission
            request_permissions([
                Permission.READ_EXTERNAL_STORAGE,
                Permission.WRITE_EXTERNAL_STORAGE,
                Permission.ACCESS_WIFI_STATE,
                Permission.INTERNET,
                Permission.WAKE_LOCK
            ])

        # 2. Acquire CPU Partial WakeLock (prevents CPU sleep during hotspot transfers)
        PowerManager = autoclass('android.os.PowerManager')
        pm = activity.getSystemService(Context.POWER_SERVICE)
        ANDROID_WAKE_LOCK = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "FamilyHomeShare:HotspotWakeLock")
        if not ANDROID_WAKE_LOCK.isHeld():
            ANDROID_WAKE_LOCK.acquire()

        # 3. Acquire High-Performance Wi-Fi Lock (prevents Wi-Fi/Hotspot radio sleep)
        WifiManager = autoclass('android.net.wifi.WifiManager')
        wm = activity.getApplicationContext().getSystemService(Context.WIFI_SERVICE)
        # WIFI_MODE_FULL_HIGH_PERF = 3
        ANDROID_WIFI_LOCK = wm.createWifiLock(3, "FamilyHomeShare:HotspotWifiLock")
        if not ANDROID_WIFI_LOCK.isHeld():
            ANDROID_WIFI_LOCK.acquire()
    except Exception as e:
        print(f"[Android Init Note] {e}")


# --- SECURITY & STATE ---
PORT = 5000
SERVER_TOKEN = secrets.token_urlsafe(8)
HOST_TOKEN = secrets.token_urlsafe(12)  # Exclusive token for the local Host UI

def get_config_path():
    if IS_ANDROID:
        base = os.environ.get('ANDROID_PRIVATE', '/storage/emulated/0/Download')
        return os.path.join(base, '.fhs_config.json')
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), '.fhs_config.json')

CONFIG_PATH = get_config_path()

SHARED_ROOT = None
ACTIVE_IP = None
FILE_INDEX = []
INDEX_LOCK = threading.Lock()
INDEX_STATUS = {"building": False, "count": 0, "ready": False}


# --- UNIFIED, OFFLINE INLINE SVG ICONS (24x24, consistent stroke & soft semantic fills) ---
SVGS = {
    "folder": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M3 7.5C3 6.11929 4.11929 5 5.5 5H9.17157C9.70201 5 10.2107 5.21071 '
        '10.5858 5.58579L11.7071 6.70711C12.0822 7.08218 12.5909 7.29289 13.1213 '
        '7.29289H18.5C19.8807 7.29289 21 8.41218 21 9.79289V16.5C21 17.8807 19.8807 19 18.5 '
        '19H5.5C4.11929 19 3 17.8807 3 16.5V7.5Z" '
        'fill="#f59e0b" fill-opacity="0.22" stroke="#f59e0b" stroke-width="1.8" stroke-'
        'linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    ),
    "folder-open": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M3 10V7.5C3 6.11929 4.11929 5 5.5 5H9.17157C9.70201 5 10.2107 5.21071 '
        '10.5858 5.58579L11.7071 6.70711C12.0822 7.08218 12.5909 7.29289 13.1213 '
        '7.29289H17.5C18.8807 7.29289 20 8.41218 20 9.79289V10" '
        'stroke="#f59e0b" stroke-width="1.8" stroke-linecap="round" stroke-'
        'linejoin="round"/>'
        '<path d="M2.6 11.8C2.85 10.75 3.79 10 4.87 10H19.13C20.21 10 21.15 10.75 21.4 '
        '11.8L20.1 17.2C19.85 18.25 18.91 19 17.83 19H6.17C5.09 19 4.15 18.25 3.9 17.2L2.6 11.8Z" '
        'fill="#f59e0b" fill-opacity="0.26" stroke="#f59e0b" stroke-width="1.8" stroke-'
        'linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    ),
    "img": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="3" y="4" width="18" height="16" rx="3.5" fill="#0071e3" fill-'
        'opacity="0.14" stroke="#0071e3" stroke-width="1.8"/>'
        '<circle cx="8.75" cy="9.25" r="1.5" fill="#0071e3"/>'
        '<path d="M4.5 17.5L9.5 12.8C10.2 12.15 11.3 12.18 11.97 12.86L14.2 15.1L16.1 '
        '13.4C16.78 12.8 17.81 12.82 18.46 13.46L20.5 15.5" '
        'stroke="#0071e3" stroke-width="1.8" stroke-linecap="round" stroke-'
        'linejoin="round"/>'
        '</svg>'
    ),
    "video": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="3" y="4" width="18" height="16" rx="3.5" fill="#af52de" fill-'
        'opacity="0.14" stroke="#af52de" stroke-width="1.8"/>'
        '<path d="M10.2 9.2C10.2 8.65 10.8 8.31 11.27 8.59L15.65 11.19C16.11 11.46 16.11 '
        '12.14 15.65 12.41L11.27 15.01C10.8 15.29 10.2 14.95 10.2 14.4V9.2Z" '
        'fill="#af52de" stroke="#af52de" stroke-width="1.4" stroke-linejoin="round"/>'
        '</svg>'
    ),
    "audio": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M9 17.5V6.8C9 6.13 9.45 5.54 10.1 5.37L17.1 3.55C18.04 3.31 19 4.02 19 '
        '4.99V15.5" '
        'stroke="#ff2d55" stroke-width="1.8" stroke-linecap="round" stroke-'
        'linejoin="round"/>'
        '<circle cx="6.75" cy="17.75" r="2.5" fill="#ff2d55" fill-opacity="0.2" '
        'stroke="#ff2d55" stroke-width="1.8"/>'
        '<circle cx="16.75" cy="15.75" r="2.5" fill="#ff2d55" fill-opacity="0.2" '
        'stroke="#ff2d55" stroke-width="1.8"/>'
        '</svg>'
    ),
    "pdf": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M6 3.5H14L18.5 8V19C18.5 20.1046 17.6046 21 16.5 21H6C4.89543 21 4 '
        '20.1046 4 19V5.5C4 4.39543 4.89543 3.5 6 3.5Z" '
        'fill="#ff3b30" fill-opacity="0.14" stroke="#ff3b30" stroke-width="1.8" stroke-'
        'linejoin="round"/>'
        '<path d="M13.5 3.5V8.5H18.5" stroke="#ff3b30" stroke-width="1.8" stroke-'
        'linecap="round" stroke-linejoin="round"/>'
        '<path d="M7.5 13H14.5M7.5 16.5H12" stroke="#ff3b30" stroke-width="1.8" stroke-'
        'linecap="round"/>'
        '</svg>'
    ),
    "doc": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M6 3.5H14L18.5 8V19C18.5 20.1046 17.6046 21 16.5 21H6C4.89543 21 4 '
        '20.1046 4 19V5.5C4 4.39543 4.89543 3.5 6 3.5Z" '
        'fill="#0071e3" fill-opacity="0.14" stroke="#0071e3" stroke-width="1.8" stroke-'
        'linejoin="round"/>'
        '<path d="M13.5 3.5V8.5H18.5" stroke="#0071e3" stroke-width="1.8" stroke-'
        'linecap="round" stroke-linejoin="round"/>'
        '<path d="M7.5 12.5H15M7.5 16H13" stroke="#0071e3" stroke-width="1.8" stroke-'
        'linecap="round"/>'
        '</svg>'
    ),
    "sheet": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="4" y="3.5" width="16" height="17" rx="3" fill="#28a745" fill-'
        'opacity="0.14" stroke="#28a745" stroke-width="1.8"/>'
        '<path d="M4 9H20M4 14.5H20M10 9V20.5" stroke="#28a745" stroke-width="1.8" stroke-'
        'linecap="round"/>'
        '</svg>'
    ),
    "slide": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="3.5" y="4" width="17" height="12" rx="2.5" fill="#ff9500" fill-'
        'opacity="0.15" stroke="#ff9500" stroke-width="1.8"/>'
        '<path d="M12 16V20M8.5 20H15.5M8 11.5L10.8 9L13.2 11L16 8.5" stroke="#ff9500" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    ),
    "txt": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="4" y="3.5" width="16" height="17" rx="3" fill="#5e5ce6" fill-'
        'opacity="0.12" stroke="#5e5ce6" stroke-width="1.8"/>'
        '<path d="M8 8.5H16M8 12H16M8 15.5H12.5" stroke="#5e5ce6" stroke-width="1.8" '
        'stroke-linecap="round"/>'
        '</svg>'
    ),
    "code": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="3" y="4" width="18" height="16" rx="3.5" fill="#5856d6" fill-'
        'opacity="0.14" stroke="#5856d6" stroke-width="1.8"/>'
        '<path d="M9.2 9.5L6.5 12L9.2 14.5M14.8 9.5L17.5 12L14.8 14.5M12.8 8.5L11.2 15.5" '
        'stroke="#5856d6" stroke-width="1.8" stroke-linecap="round" stroke-'
        'linejoin="round"/>'
        '</svg>'
    ),
    "zip": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="4" y="3.5" width="16" height="17" rx="3" fill="#b48246" fill-'
        'opacity="0.16" stroke="#b48246" stroke-width="1.8"/>'
        '<path d="M12 4V11.5M10.5 6H12M12 8H13.5M10.5 10H12" stroke="#b48246" stroke-'
        'width="1.7" stroke-linecap="round"/>'
        '<rect x="10.25" y="12" width="3.5" height="4" rx="1" stroke="#b48246" stroke-'
        'width="1.6"/>'
        '</svg>'
    ),
    "app": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M12 3L19.5 7.25V16.75L12 21L4.5 16.75V7.25L12 3Z" fill="#30b0c7" fill-'
        'opacity="0.15" stroke="#30b0c7" stroke-width="1.8" stroke-linejoin="round"/>'
        '<path d="M4.8 7.5L12 11.7L19.2 7.5M12 11.7V20.8" stroke="#30b0c7" stroke-'
        'width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    ),
    "default": (
        '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M6 3.5H14L18.5 8V19C18.5 20.1046 17.6046 21 16.5 21H6C4.89543 21 4 '
        '20.1046 4 19V5.5C4 4.39543 4.89543 3.5 6 3.5Z" '
        'fill="currentColor" fill-opacity="0.08" stroke="currentColor" stroke-opacity="0.7" '
        'stroke-width="1.8" stroke-linejoin="round"/>'
        '<path d="M13.5 3.5V8.5H18.5" stroke="currentColor" stroke-opacity="0.7" stroke-'
        'width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    ),
}

ICONS_MAP = {
    "folder": SVGS["folder"],
    "folder-open": SVGS["folder-open"],
    "jpg": SVGS["img"], "jpeg": SVGS["img"], "png": SVGS["img"], "gif": SVGS["img"],
    "webp": SVGS["img"], "bmp": SVGS["img"], "svg": SVGS["img"], "heic": SVGS["img"],
    "ico": SVGS["img"], "tiff": SVGS["img"],
    "html": SVGS["code"], "htm": SVGS["code"], "css": SVGS["code"], "json": SVGS["code"],
    "xml": SVGS["code"], "yaml": SVGS["code"], "yml": SVGS["code"], "py": SVGS["code"],
    "js": SVGS["code"], "ts": SVGS["code"], "jsx": SVGS["code"], "tsx": SVGS["code"],
    "java": SVGS["code"], "c": SVGS["code"], "cpp": SVGS["code"], "h": SVGS["code"],
    "hpp": SVGS["code"], "cs": SVGS["code"], "go": SVGS["code"], "rs": SVGS["code"],
    "php": SVGS["code"], "rb": SVGS["code"], "swift": SVGS["code"], "kt": SVGS["code"],
    "sh": SVGS["code"], "bat": SVGS["code"], "ps1": SVGS["code"], "sql": SVGS["code"],
    "txt": SVGS["txt"], "md": SVGS["txt"], "log": SVGS["txt"], "ini": SVGS["txt"],
    "cfg": SVGS["txt"], "conf": SVGS["txt"],
    "mp3": SVGS["audio"], "wav": SVGS["audio"], "flac": SVGS["audio"], "aac": SVGS["audio"],
    "ogg": SVGS["audio"], "m4a": SVGS["audio"], "wma": SVGS["audio"], "opus": SVGS["audio"],
    "mp4": SVGS["video"], "mkv": SVGS["video"], "avi": SVGS["video"], "mov": SVGS["video"],
    "wmv": SVGS["video"], "flv": SVGS["video"], "webm": SVGS["video"], "m4v": SVGS["video"],
    "3gp": SVGS["video"],
    "pdf": SVGS["pdf"],
    "doc": SVGS["doc"], "docx": SVGS["doc"], "odt": SVGS["doc"], "rtf": SVGS["doc"],
    "pages": SVGS["doc"],
    "csv": SVGS["sheet"], "xls": SVGS["sheet"], "xlsx": SVGS["sheet"], "ods": SVGS["sheet"],
    "numbers": SVGS["sheet"],
    "ppt": SVGS["slide"], "pptx": SVGS["slide"], "odp": SVGS["slide"], "key": SVGS["slide"],
    "zip": SVGS["zip"], "rar": SVGS["zip"], "7z": SVGS["zip"], "tar": SVGS["zip"],
    "gz": SVGS["zip"], "bz2": SVGS["zip"], "xz": SVGS["zip"], "tgz": SVGS["zip"],
    "apk": SVGS["app"], "exe": SVGS["app"], "msi": SVGS["app"], "dmg": SVGS["app"],
    "pkg": SVGS["app"], "deb": SVGS["app"], "rpm": SVGS["app"], "iso": SVGS["app"],
    "default": SVGS["default"],
}


# --- PATH SAFETY ---
def safe_join(root, rel_path):
    rel_path = (rel_path or '').replace('\\', '/').lstrip('/')
    full = os.path.normpath(os.path.join(root, rel_path))
    root_norm = os.path.normpath(root)
    if full != root_norm and not full.startswith(root_norm + os.sep):
        raise ValueError("Path traversal blocked")
    return full


# --- BACKGROUND FILE INDEX (for smart search) ---
def build_index():
    global FILE_INDEX
    if not SHARED_ROOT or not os.path.isdir(SHARED_ROOT):
        return
    INDEX_STATUS['building'] = True
    INDEX_STATUS['ready'] = False
    INDEX_STATUS['count'] = 0
    idx = []
    script_abs = os.path.abspath(__file__)

    for dirpath, dirnames, filenames in os.walk(SHARED_ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith('.')]
        rel_dir = os.path.relpath(dirpath, SHARED_ROOT)
        if rel_dir == '.':
            rel_dir = ''
        else:
            rel_dir = rel_dir.replace('\\', '/')
        for fn in filenames:
            if fn.startswith('.'):
                continue
            full = os.path.join(dirpath, fn)
            if os.path.abspath(full) == script_abs:
                continue
            try:
                st = os.stat(full)
                size = st.st_size
                mtime = st.st_mtime
            except OSError:
                continue
            ext = fn.rsplit('.', 1)[-1].lower() if '.' in fn else ''
            rel_path = (rel_dir + '/' + fn) if rel_dir else fn
            idx.append({
                "name": fn,
                "path": rel_path,
                "ext": ext,
                "size": size,
                "mtime": mtime,
                "dir": rel_dir,
                "is_dir": False,
            })
            INDEX_STATUS['count'] = len(idx)
    with INDEX_LOCK:
        FILE_INDEX = idx
    INDEX_STATUS['building'] = False
    INDEX_STATUS['ready'] = True


# --- CONFIG (remembers last shared folder) ---
def load_config():
    try:
        with open(CONFIG_PATH, 'r') as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, 'w') as f:
            json.dump(cfg, f)
    except Exception:
        pass


def get_default_shared_folder():
    cfg = load_config()
    last = cfg.get('last_shared')
    if last and os.path.isdir(last):
        return os.path.abspath(last)
    if IS_ANDROID:
        for candidate in ['/storage/emulated/0/Download', '/storage/emulated/0/DCIM', '/storage/emulated/0']:
            if os.path.isdir(candidate):
                return candidate
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    if os.path.isdir(downloads):
        return os.path.abspath(downloads)
    return os.path.abspath(os.path.expanduser("~"))


def get_quick_roots():
    """Returns quick-access storage roots for Android & PC Host folder picker."""
    roots = []
    if os.path.exists('/storage/emulated/0'):
        base = '/storage/emulated/0'
        roots.append({"label": "Internal Storage", "path": base})
        for name, label in [
            ("Download", "Downloads"),
            ("DCIM", "DCIM / Camera"),
            ("Pictures", "Pictures"),
            ("Movies", "Movies"),
            ("Music", "Music"),
            ("Documents", "Documents"),
        ]:
            p = os.path.join(base, name)
            if os.path.isdir(p):
                roots.append({"label": label, "path": p})
    elif os.name == 'nt':
        for letter in string.ascii_uppercase:
            p = f"{letter}:\\"
            if os.path.exists(p):
                roots.append({"label": f"Drive {letter}:", "path": p})
        dl = os.path.join(os.path.expanduser("~"), "Downloads")
        if os.path.isdir(dl):
            roots.insert(0, {"label": "Downloads", "path": dl})
    else:
        home = os.path.expanduser("~")
        roots.append({"label": "Home", "path": home})
        dl = os.path.join(home, "Downloads")
        if os.path.isdir(dl):
            roots.insert(0, {"label": "Downloads", "path": dl})
        roots.append({"label": "Root (/)", "path": "/"})
    return roots


# --- OFFLINE-PROOF HOTSPOT & LAN IP DISCOVERY ---
def _is_private_lan_ip(ip):
    if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
        return False
    if ip.startswith("192.168.") or ip.startswith("10."):
        return True
    if ip.startswith("172."):
        try:
            second = int(ip.split(".")[1])
            return 16 <= second <= 31
        except Exception:
            return False
    return False


def get_all_local_ips():
    """
    Discovers all active LAN & Offline Hotspot IPs even when Mobile Data is OFF.
    1. Parses Linux/Android kernel /proc/net/fib_trie (works 100% offline on Android).
    2. Probes common Android hotspot & router gateways via UDP sockets.
    3. Checks hostname resolution.
    """
    found = []

    def add_ip(ip):
        if _is_private_lan_ip(ip) and ip not in found:
            found.append(ip)

    # Method 1: Read Linux/Android kernel routing table (/proc/net/fib_trie)
    if os.path.exists('/proc/net/fib_trie'):
        try:
            with open('/proc/net/fib_trie', 'r') as f:
                lines = f.read().splitlines()
            for i, line in enumerate(lines):
                if '/32 host LOCAL' in line and i > 0:
                    prev = lines[i - 1].strip()
                    ip_cand = prev.split()[-1]
                    add_ip(ip_cand)
        except Exception:
            pass

    # Method 2: Probe offline hotspot & LAN subnets via UDP (no packets actually sent)
    probe_targets = [
        "192.168.43.1",    # Standard Android Wi-Fi Hotspot subnet
        "192.168.49.1",    # Wi-Fi Direct / P2P subnet
        "192.168.137.1",   # Windows / Tethering Hotspot subnet
        "192.168.1.1",     # Home router subnet 1
        "192.168.0.1",     # Home router subnet 0
        "10.0.0.1",        # 10.x private subnet
        "172.20.10.1",     # iOS Hotspot subnet
        "8.8.8.8",         # Internet route fallback
    ]
    for target in probe_targets:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                add_ip(s.getsockname()[0])
        except Exception:
            pass

    # Method 3: Hostname lookup fallback
    try:
        _, _, ipaddrlist = socket.gethostbyname_ex(socket.gethostname())
        for ip in ipaddrlist:
            add_ip(ip)
    except Exception:
        pass

    # Prioritize Android Hotspot subnets (192.168.43.x, 192.168.49.x, 192.168.137.x) first
    def sort_key(ip):
        if ip.startswith("192.168.43.") or ip.startswith("192.168.49.") or ip.startswith("192.168.137."):
            return 0
        if ip.startswith("192.168."):
            return 1
        if ip.startswith("172."):
            return 2
        if ip.startswith("10."):
            return 3
        return 4

    found.sort(key=sort_key)
    return found if found else ["127.0.0.1"]


def get_best_ip():
    global ACTIVE_IP
    ips = get_all_local_ips()
    if ACTIVE_IP in ips and ACTIVE_IP != "127.0.0.1":
        return ACTIVE_IP
    ACTIVE_IP = ips[0]
    return ACTIVE_IP


# --- ZERO-DEPENDENCY INLINE SVG QR CODE GENERATOR ---
def generate_qr_svg(data_str):
    """Generates a crisp inline SVG QR code using pure Python (no Pillow required)."""
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=2,
    )
    qr.add_data(data_str)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    paths = []
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            if cell:
                paths.append(f"M{x},{y}h1v1h-1z")
    path_data = "".join(paths)
    return (
        f'<svg viewBox="0 0 {n} {n}" width="100%" height="100%" '
        f'shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg">'
        f'<rect width="{n}" height="{n}" rx="1.5" fill="#ffffff"/>'
        f'<path d="{path_data}" fill="#000000"/>'
        f'</svg>'
    )


# --- ZIP STREAMING (no temp file, no seek required) ---
class _ZipStreamWriter:
    def __init__(self, wfile):
        self.wfile = wfile
        self.pos = 0

    def write(self, data):
        self.wfile.write(data)
        self.pos += len(data)
        return len(data)

    def tell(self):
        return self.pos

    def flush(self):
        try:
            self.wfile.flush()
        except Exception:
            pass


# --- HOST UI SINGLE PAGE APPLICATION (Matches Receiver UI Theme 100%) ---
HOST_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <title>Family Home Share - Host</title>
    <style>
        * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
        :root {
            --bg: #f2f2f7; --surface: #ffffff; --text: #1d1d1f; --text-sec: #86868b;
            --accent: #0071e3; --border: #e5e5ea; --hover: #f5f5f7; --danger: #ff3b30; --success: #34c759;
            --warn: #ff9500; --chip-bg: #f2f3f7;
        }
        @media (prefers-color-scheme: dark) {
            :root {
                --bg: #000000; --surface: #1c1c1e; --text: #f5f5f7; --text-sec: #a1a1a6;
                --accent: #2997ff; --border: #38383a; --hover: #2c2c2e; --chip-bg: #2c2c2e;
            }
        }
        html, body { margin: 0; padding: 0; width: 100%; overflow-x: hidden; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: var(--bg); color: var(--text); -webkit-font-smoothing: antialiased;
        }
        button, input, select { font-family: inherit; }

        .app { display: flex; flex-direction: column; min-height: 100vh; min-height: 100dvh; }
        .app-header { text-align: center; padding: max(20px, env(safe-area-inset-top)) 20px 10px; flex-shrink: 0; }
        .app-header h1 { margin: 0; font-size: 22px; font-weight: 800; letter-spacing: -0.4px; }
        .conn-badge {
            display: inline-flex; align-items: center; gap: 6px; margin-top: 8px; font-size: 12px;
            font-weight: 600; color: var(--text-sec); background: var(--hover); padding: 5px 12px; border-radius: 20px;
        }
        .conn-badge .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--success); box-shadow: 0 0 0 3px rgba(52,199,89,0.15); flex-shrink: 0; }

        .app-content { flex: 1; width: 100%; max-width: 600px; margin: 0 auto; padding: 4px 16px calc(90px + env(safe-area-inset-bottom)); min-width: 0; }
        .view { display: none; }
        .view.active { display: block; animation: fadeIn 0.35s ease; }
        @keyframes fadeIn { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }

        .tab-bar {
            position: fixed; bottom: 0; left: 0; right: 0; z-index: 50; display: flex; gap: 4px;
            background: var(--surface); border-top: 1px solid var(--border);
            padding: 6px 10px calc(6px + env(safe-area-inset-bottom));
        }
        .tab-item {
            flex: 1; display: flex; flex-direction: column; align-items: center; gap: 3px;
            background: none; border: none; padding: 8px 4px; color: var(--text-sec);
            font-size: 11px; font-weight: 600; border-radius: 14px; transition: transform 0.15s, color 0.15s;
            cursor: pointer;
        }
        .tab-item svg { width: 22px; height: 22px; }
        .tab-item.active { color: var(--accent); }
        .tab-item:active { transform: scale(0.9); background: var(--hover); }

        .card { background: var(--surface); border-radius: 20px; padding: 20px; border: 1px solid var(--border); box-shadow: 0 10px 30px rgba(0,0,0,0.05); min-width: 0; margin-bottom: 14px; }

        .qr-wrap {
            width: 210px; height: 210px; margin: 8px auto 14px; padding: 10px;
            background: #ffffff; border-radius: 18px; border: 1px solid var(--border);
            box-shadow: 0 6px 20px rgba(0,0,0,0.06);
        }
        .qr-hint { text-align: center; font-size: 13px; color: var(--text-sec); font-weight: 500; margin: 0 0 14px; }

        .url-box {
            display: flex; align-items: center; justify-content: space-between; gap: 10px;
            background: var(--hover); border: 1px solid var(--border); border-radius: 14px;
            padding: 10px 14px; margin-bottom: 12px;
        }
        .url-text { font-size: 13.5px; font-weight: 700; color: var(--accent); word-break: break-all; }
        .btn-pill {
            background: var(--accent); color: #fff; border: none; border-radius: 10px;
            padding: 8px 13px; font-size: 12px; font-weight: 700; cursor: pointer; flex-shrink: 0;
            transition: transform 0.15s;
        }
        .btn-pill:active { transform: scale(0.95); }

        .meta-row {
            display: flex; align-items: center; justify-content: space-between; gap: 10px;
            padding: 10px 0; border-top: 1px solid var(--border); font-size: 13px;
        }
        .meta-label { color: var(--text-sec); font-weight: 600; flex-shrink: 0; }
        .meta-val { font-weight: 700; text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

        .ip-bar { display: flex; gap: 8px; align-items: center; margin-top: 6px; }
        .ip-select {
            flex: 1; background: var(--hover); color: var(--text); border: 1px solid var(--border);
            border-radius: 12px; padding: 10px 12px; font-size: 13px; font-weight: 600; outline: none;
        }
        .icon-btn {
            flex-shrink: 0; width: 42px; height: 42px; display: flex; align-items: center;
            justify-content: center; background: var(--hover); border: 1px solid var(--border);
            border-radius: 12px; color: var(--text); cursor: pointer;
        }
        .icon-btn svg { width: 18px; height: 18px; }
        .icon-btn:active { transform: scale(0.92); }

        .chips-scroll {
            display: flex; gap: 8px; overflow-x: auto; padding-bottom: 10px; margin-bottom: 8px;
            scrollbar-width: none;
        }
        .chips-scroll::-webkit-scrollbar { display: none; }
        .root-chip {
            flex-shrink: 0; background: var(--surface); border: 1px solid var(--border);
            color: var(--text); padding: 7px 13px; border-radius: 20px; font-size: 12.5px;
            font-weight: 600; cursor: pointer; transition: background 0.15s;
        }
        .root-chip:active { background: var(--hover); transform: scale(0.96); }

        .path-banner {
            background: var(--hover); border-radius: 12px; padding: 10px 12px;
            font-size: 12.5px; font-weight: 600; color: var(--text-sec);
            word-break: break-all; margin-bottom: 10px; display: flex; align-items: center; justify-content: space-between; gap: 8px;
        }
        .btn-primary {
            width: 100%; background: var(--accent); color: #fff; border: none;
            padding: 14px; border-radius: 14px; font-size: 15px; font-weight: 700;
            cursor: pointer; margin-bottom: 12px; transition: transform 0.15s;
        }
        .btn-primary:active { transform: scale(0.98); }

        .file-list { background: var(--surface); border-radius: 18px; border: 1px solid var(--border); overflow: hidden; }
        .file-row {
            display: flex; align-items: center; gap: 12px; padding: 12px 16px;
            border-bottom: 1px solid var(--border); cursor: pointer;
        }
        .file-row:last-child { border-bottom: none; }
        .file-row:active { background: var(--hover); }
        .file-row-icon {
            flex-shrink: 0; width: 40px; height: 40px; display: flex; align-items: center;
            justify-content: center; background: var(--chip-bg); border-radius: 11px;
        }
        .file-row-icon svg { width: 22px; height: 22px; display: block; }
        .file-row-info { flex: 1; min-width: 0; }
        .file-row-name { font-weight: 600; font-size: 14.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .file-row-size { font-size: 12px; color: var(--text-sec); margin-top: 2px; }
        .empty { text-align: center; padding: 40px 20px; color: var(--text-sec); font-size: 14px; font-weight: 500; }
    </style>
</head>
<body>
<div class="app">
    <div class="app-header">
        <h1>Family Home Share</h1>
        <div class="conn-badge"><span class="dot"></span> Host Server Active &bull; Zero Mobile Data</div>
    </div>

    <div class="app-content">
        <!-- TAB 1: HOST QR & CONNECTION DASHBOARD -->
        <div id="view-dashboard" class="view active">
            <div class="card">
                <div id="qr-container" class="qr-wrap"></div>
                <p class="qr-hint">Connect other phone to your Hotspot / Wi-Fi &amp; scan</p>

                <div class="url-box">
                    <span class="url-text" id="receiver-url">Loading...</span>
                    <button class="btn-pill" onclick="copyReceiverUrl()" id="copy-btn">Copy</button>
                </div>

                <div style="margin-bottom: 10px;">
                    <div class="meta-label" style="margin-bottom: 4px; font-size: 12px;">Active Hotspot / Wi-Fi IP (Tap refresh after turning on Hotspot):</div>
                    <div class="ip-bar">
                        <select id="ip-select" class="ip-select" onchange="onSelectIp(this.value)"></select>
                        <button class="icon-btn" onclick="refreshHostStatus()" title="Refresh Hotspot IP">
                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                                <path d="M20 4v5h-5"/><path d="M4 12a8 8 0 0 1 13.7-5.6L20 9"/>
                                <path d="M4 20v-5h5"/><path d="M20 12a8 8 0 0 1-13.7 5.6L4 15"/>
                            </svg>
                        </button>
                    </div>
                </div>

                <div class="meta-row">
                    <span class="meta-label">Shared Folder</span>
                    <span class="meta-val" id="shared-folder-label">...</span>
                </div>
                <div class="meta-row">
                    <span class="meta-label">Indexed Files</span>
                    <span class="meta-val" id="host-index-label">...</span>
                </div>
            </div>

            <button class="btn-primary" onclick="switchHostTab('folder')">Change Shared Folder</button>
        </div>

        <!-- TAB 2: GRAPHICAL FOLDER PICKER -->
        <div id="view-folder" class="view">
            <div class="chips-scroll" id="quick-roots"></div>

            <div class="path-banner">
                <span id="picker-current-path" style="flex:1;">/</span>
            </div>

            <button class="btn-primary" onclick="confirmShareCurrentFolder()">Share THIS Folder</button>

            <div class="file-list" id="dir-list">
                <div class="empty">Loading folders...</div>
            </div>
        </div>
    </div>

    <nav class="tab-bar">
        <button class="tab-item active" id="tab-dashboard" onclick="switchHostTab('dashboard')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>
                <rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 14h3v3h-3zM18 18h3v3h-3zM14 19h2v2h-2zM19 14h2v2h-2z"/>
            </svg>
            Host QR
        </button>
        <button class="tab-item" id="tab-folder" onclick="switchHostTab('folder')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <path d="M3 7.5C3 6.12 4.12 5 5.5 5h3.67c.53 0 1.04.21 1.41.59l1.12 1.12c.38.38.89.59 1.42.59H18.5c1.38 0 2.5 1.12 2.5 2.5v6.7c0 1.38-1.12 2.5-2.5 2.5h-13C4.12 19 3 17.88 3 16.5V7.5z"/>
            </svg>
            Shared Folder
        </button>
        <button class="tab-item" onclick="openReceiverView()">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 16V4M12 4L7.5 8.5M12 4L16.5 8.5"/>
                <path d="M4 15V18C4 19.1 4.9 20 6 20H18C19.1 20 20 19.1 20 18V15"/>
            </svg>
            Send / Receive
        </button>
    </nav>
</div>

<script>
    const HOST_TOKEN = '__HOST_TOKEN__';
    const FOLDER_ICON = '__FOLDER_ICON__';
    let browsingPath = '';
    let currentReceiverUrl = '';
    let hostWakeLock = null;

    async function keepHostAwake() {
        try {
            if ('wakeLock' in navigator && !hostWakeLock) {
                hostWakeLock = await navigator.wakeLock.request('screen');
            }
        } catch (e) {}
    }
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') keepHostAwake();
    });
    keepHostAwake();

    function switchHostTab(tab) {
        document.getElementById('tab-dashboard').classList.toggle('active', tab === 'dashboard');
        document.getElementById('tab-folder').classList.toggle('active', tab === 'folder');
        document.getElementById('view-dashboard').classList.toggle('active', tab === 'dashboard');
        document.getElementById('view-folder').classList.toggle('active', tab === 'folder');
        if (tab === 'folder') {
            browseDir(browsingPath);
        } else {
            refreshHostStatus();
        }
    }

    async function refreshHostStatus(preferredIp = '') {
        try {
            const url = `/api/host/status?ht=${encodeURIComponent(HOST_TOKEN)}` +
                        (preferredIp ? `&ip=${encodeURIComponent(preferredIp)}` : '');
            const res = await fetch(url);
            const data = await res.json();

            currentReceiverUrl = data.receiver_url;
            document.getElementById('receiver-url').textContent = data.receiver_url;
            document.getElementById('qr-container').innerHTML = data.qr_svg;
            document.getElementById('shared-folder-label').textContent = data.shared_root;
            browsingPath = browsingPath || data.shared_root;

            const idxText = data.index.building
                ? `Indexing... (${data.index.count} files)`
                : `${data.index.count} files ready`;
            document.getElementById('host-index-label').textContent = idxText;

            const sel = document.getElementById('ip-select');
            sel.innerHTML = data.ips.map(ip =>
                `<option value="${ip}" ${ip === data.active_ip ? 'selected' : ''}>${ip}</option>`
            ).join('');

            const rootsEl = document.getElementById('quick-roots');
            if (!rootsEl.innerHTML && data.quick_roots) {
                rootsEl.innerHTML = data.quick_roots.map(r =>
                    `<button class="root-chip" onclick="browseDir('${r.path.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}')">${r.label}</button>`
                ).join('');
            }
        } catch (e) {}
    }

    function onSelectIp(ip) {
        refreshHostStatus(ip);
    }

    function copyReceiverUrl() {
        if (!currentReceiverUrl) return;
        navigator.clipboard?.writeText(currentReceiverUrl);
        const btn = document.getElementById('copy-btn');
        btn.textContent = 'Copied!';
        setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
    }

    async function browseDir(path) {
        try {
            const res = await fetch(`/api/host/browse_dirs?ht=${encodeURIComponent(HOST_TOKEN)}&path=${encodeURIComponent(path || '')}`);
            const data = await res.json();
            browsingPath = data.current;
            document.getElementById('picker-current-path').textContent = data.current;

            let html = '';
            if (data.parent && data.parent !== data.current) {
                const escParent = data.parent.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
                html += `
                    <div class="file-row" onclick="browseDir('${escParent}')">
                        <div class="file-row-icon">${FOLDER_ICON}</div>
                        <div class="file-row-info">
                            <div class="file-row-name">.. (Go Up One Folder)</div>
                            <div class="file-row-size">${data.parent}</div>
                        </div>
                    </div>`;
            }
            if (!data.dirs.length && !html) {
                html = '<div class="empty">No subfolders inside this folder</div>';
            } else {
                html += data.dirs.map(d => {
                    const escPath = d.path.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
                    return `
                        <div class="file-row" onclick="browseDir('${escPath}')">
                            <div class="file-row-icon">${FOLDER_ICON}</div>
                            <div class="file-row-info">
                                <div class="file-row-name">${d.name}</div>
                                <div class="file-row-size">Tap to open subfolder</div>
                            </div>
                        </div>`;
                }).join('');
            }
            document.getElementById('dir-list').innerHTML = html;
        } catch (e) {}
    }

    async function confirmShareCurrentFolder() {
        if (!browsingPath) return;
        try {
            await fetch(`/api/host/set_folder?ht=${encodeURIComponent(HOST_TOKEN)}&path=${encodeURIComponent(browsingPath)}`, {
                method: 'POST'
            });
            switchHostTab('dashboard');
        } catch (e) {}
    }

    function openReceiverView() {
        if (currentReceiverUrl) {
            window.location.href = `/?t=${encodeURIComponent(currentReceiverUrl.split('?t=')[1] || '')}`;
        }
    }

    refreshHostStatus();
    setInterval(() => refreshHostStatus(), 3000);
</script>
</body>
</html>"""


# --- NATIVE-FEELING SINGLE PAGE APPLICATION (HTML/CSS/JS - RECEIVER UI) ---
SPA_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <title>Family Home Share</title>
    <style>
        * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
        :root {
            --bg: #f2f2f7; --surface: #ffffff; --text: #1d1d1f; --text-sec: #86868b;
            --accent: #0071e3; --border: #e5e5ea; --hover: #f5f5f7; --danger: #ff3b30; --success: #34c759;
            --warn: #ff9500; --chip-bg: #f2f3f7;
        }
        @media (prefers-color-scheme: dark) {
            :root {
                --bg: #000000; --surface: #1c1c1e; --text: #f5f5f7; --text-sec: #a1a1a6;
                --accent: #2997ff; --border: #38383a; --hover: #2c2c2e; --chip-bg: #2c2c2e;
            }
        }
        html, body { margin: 0; padding: 0; width: 100%; overflow-x: hidden; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: var(--bg); color: var(--text); -webkit-font-smoothing: antialiased;
        }
        button, input { font-family: inherit; }

        .app { display: flex; flex-direction: column; min-height: 100vh; min-height: 100dvh; }

        .app-header { text-align: center; padding: max(20px, env(safe-area-inset-top)) 20px 10px; flex-shrink: 0; }
        .app-header h1 { margin: 0; font-size: 22px; font-weight: 800; letter-spacing: -0.4px; }
        .conn-badge {
            display: inline-flex; align-items: center; gap: 6px; margin-top: 8px; font-size: 12px;
            font-weight: 600; color: var(--text-sec); background: var(--hover); padding: 5px 12px; border-radius: 20px;
        }
        .conn-badge .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--success); box-shadow: 0 0 0 3px rgba(52,199,89,0.15); flex-shrink: 0; }

        .app-content { flex: 1; width: 100%; max-width: 600px; margin: 0 auto; padding: 4px 16px calc(90px + env(safe-area-inset-bottom)); min-width: 0; }
        .view { display: none; }
        .view.active { display: block; animation: fadeIn 0.35s ease; }
        @keyframes fadeIn { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }

        .tab-bar {
            position: fixed; bottom: 0; left: 0; right: 0; z-index: 50; display: flex; gap: 4px;
            background: var(--surface); border-top: 1px solid var(--border);
            padding: 6px 10px calc(6px + env(safe-area-inset-bottom));
        }
        .tab-item {
            flex: 1; display: flex; flex-direction: column; align-items: center; gap: 3px;
            background: none; border: none; padding: 8px 4px; color: var(--text-sec);
            font-size: 11px; font-weight: 600; border-radius: 14px; transition: transform 0.15s, color 0.15s;
            cursor: pointer;
        }
        .tab-item svg { width: 22px; height: 22px; }
        .tab-item.active { color: var(--accent); }
        .tab-item:active { transform: scale(0.9); background: var(--hover); }

        .card { background: var(--surface); border-radius: 20px; padding: 24px; border: 1px solid var(--border); box-shadow: 0 10px 30px rgba(0,0,0,0.05); min-width: 0; }

        .upload-zone {
            border: 2px dashed var(--border); border-radius: 20px; padding: 50px 20px; text-align: center;
            background: var(--surface); cursor: pointer; transition: all 0.2s ease; box-shadow: 0 8px 24px rgba(0,0,0,0.02);
        }
        .upload-zone:active { transform: scale(0.98); border-color: var(--accent); background: var(--hover); }
        .upload-icon {
            width: 60px; height: 60px; background: var(--hover); border-radius: 50%;
            display: flex; align-items: center; justify-content: center; margin: 0 auto 14px auto;
        }
        .upload-icon svg { width: 28px; height: 28px; color: var(--accent); }
        .upload-zone h2 { margin: 0 0 6px 0; font-size: 19px; font-weight: 700; }
        .upload-zone p { margin: 0; color: var(--text-sec); font-size: 14px; pointer-events: none; }
        input[type="file"] { display: none; }

        .prog-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 2px; }
        .prog-big-pct { font-size: 42px; font-weight: 800; letter-spacing: -1px; line-height: 1; }
        .prog-count-badge { font-size: 13px; color: var(--text-sec); font-weight: 700; background: var(--hover); padding: 5px 12px; border-radius: 12px; margin-top: 4px; flex-shrink: 0; }
        .prog-current-file {
            font-size: 13px; color: var(--text-sec); margin: 6px 0 16px; white-space: nowrap;
            overflow: hidden; text-overflow: ellipsis; min-width: 0;
        }
        .warn-msg {
            display: flex; align-items: center; justify-content: center; gap: 6px; background: rgba(255, 149, 0, 0.1);
            color: var(--warn); padding: 10px; border-radius: 10px; font-size: 13px; font-weight: 600; margin-bottom: 18px;
        }
        .bar-container { width: 100%; height: 12px; background: var(--hover); border-radius: 6px; overflow: hidden; margin-bottom: 10px; }
        .bar-fill { height: 100%; width: 0%; background: var(--accent); border-radius: 6px; transition: width 0.3s ease-out, background 0.3s; }
        .progress-stats { display: flex; justify-content: space-between; font-size: 13px; font-weight: 600; color: var(--text-sec); margin-bottom: 20px; gap: 8px; }
        .progress-stats span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

        .file-queue { max-height: 240px; overflow-y: auto; margin-bottom: 18px; }
        .file-queue::-webkit-scrollbar { width: 5px; }
        .file-queue::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
        .q-item { display: flex; align-items: center; gap: 10px; padding: 10px 2px; border-bottom: 1px solid var(--hover); }
        .q-item:last-child { border-bottom: none; }
        .q-icon { flex-shrink: 0; width: 38px; height: 38px; display: flex; align-items: center; justify-content: center; background: var(--chip-bg); border-radius: 10px; overflow: hidden; }
        .q-icon svg { width: 22px; height: 22px; display: block; }
        .q-body { flex: 1; min-width: 0; }
        .q-top { display: flex; justify-content: space-between; gap: 8px; margin-bottom: 5px; }
        .q-name { font-size: 13.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
        .q-meta { font-size: 11.5px; color: var(--text-sec); flex-shrink: 0; white-space: nowrap; }
        .q-bar-bg { height: 4px; background: var(--border); border-radius: 2px; overflow: hidden; }
        .q-bar-fill { height: 100%; width: 0%; background: var(--text-sec); transition: width 0.2s; }
        .q-item.active .q-name { color: var(--accent); }
        .q-item.active .q-bar-fill { background: var(--accent); }
        .q-item.done .q-name { color: var(--success); }
        .q-item.done .q-bar-fill { width: 100%; background: var(--success); }
        .q-item.error .q-name { color: var(--danger); }
        .q-item.error .q-bar-fill { background: var(--danger); }
        .q-status { flex-shrink: 0; width: 20px; height: 20px; display: flex; align-items: center; justify-content: center; }
        .q-status svg { width: 16px; height: 16px; }
        .q-status .dot-pending { width: 7px; height: 7px; border-radius: 50%; border: 2px solid var(--border); }
        .spinner { width: 15px; height: 15px; border: 2px solid var(--border); border-top-color: var(--accent); border-radius: 50%; animation: spin 0.7s linear infinite; }
        @keyframes spin { to { transform: rotate(360deg); } }

        .btn-cancel { width: 100%; background: rgba(255, 59, 48, 0.1); color: var(--danger); border: none; padding: 15px; font-size: 15px; font-weight: 700; border-radius: 12px; cursor: pointer; }
        .btn-cancel:active { transform: scale(0.98); background: var(--danger); color: #fff; }

        .fail-box { display: none; margin-bottom: 18px; }
        .fail-msg { font-size: 13px; color: var(--danger); font-weight: 600; margin-bottom: 12px; text-align: center; }
        .fail-actions { display: flex; gap: 10px; }
        .btn-secondary, .btn-primary { flex: 1; border: none; padding: 13px; border-radius: 12px; font-weight: 700; font-size: 14px; cursor: pointer; }
        .btn-secondary { background: var(--hover); color: var(--text); }
        .btn-primary { background: var(--accent); color: #fff; }
        .btn-secondary:active, .btn-primary:active { transform: scale(0.96); }

        .summary-icon-wrap { width: 68px; height: 68px; border-radius: 50%; background: rgba(52,199,89,0.12); display: flex; align-items: center; justify-content: center; margin: 0 auto 14px; }
        .summary-icon-wrap svg { width: 34px; height: 34px; color: var(--success); }
        .summary-title { text-align: center; font-size: 19px; font-weight: 800; margin-bottom: 4px; }
        .summary-sub { text-align: center; color: var(--text-sec); font-size: 13.5px; margin-bottom: 18px; }
        .summary-stats { display: flex; justify-content: space-around; background: var(--hover); border-radius: 14px; padding: 14px 6px; margin-bottom: 18px; }
        .stat { text-align: center; min-width: 0; padding: 0 4px; }
        .stat-val { font-size: 16px; font-weight: 800; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .stat-label { font-size: 10px; color: var(--text-sec); margin-top: 2px; text-transform: uppercase; letter-spacing: 0.3px; }
        .summary-list { max-height: 220px; overflow-y: auto; margin-bottom: 18px; }
        .btn-done { width: 100%; background: var(--accent); color: #fff; border: none; padding: 15px; font-size: 15px; font-weight: 700; border-radius: 12px; cursor: pointer; }
        .btn-done:active { transform: scale(0.98); }

        .browse-toolbar { display: flex; gap: 10px; margin-bottom: 10px; }
        .search-box { flex: 1; display: flex; align-items: center; gap: 8px; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 0 12px; min-width: 0; }
        .search-box svg { width: 17px; height: 17px; color: var(--text-sec); flex-shrink: 0; }
        .search-box input { border: none; background: none; outline: none; font-size: 15px; color: var(--text); width: 100%; min-width: 0; padding: 11px 0; }
        .icon-btn { flex-shrink: 0; width: 44px; height: 44px; display: flex; align-items: center; justify-content: center; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; color: var(--text-sec); cursor: pointer; }
        .icon-btn svg { width: 19px; height: 19px; }
        .icon-btn:active { transform: scale(0.9); background: var(--hover); }

        .browse-controls {
            display: flex; align-items: center; justify-content: space-between;
            gap: 8px; margin: 0 2px 10px; flex-wrap: wrap;
        }
        .browse-summary { font-size: 12px; color: var(--text-sec); white-space: nowrap; }
        .sort-group {
            display: inline-flex; align-items: center; gap: 4px;
            background: var(--surface); border: 1px solid var(--border);
            border-radius: 11px; padding: 3px;
        }
        .sort-pill {
            border: none; background: transparent; color: var(--text-sec);
            font-size: 12px; font-weight: 600; padding: 5px 9px; border-radius: 8px;
            cursor: pointer; transition: background 0.15s, color 0.15s;
        }
        .sort-pill.active { background: var(--accent); color: #ffffff; }
        .sort-pill:active { transform: scale(0.95); }
        .sort-dir-btn {
            display: inline-flex; align-items: center; gap: 3px;
            border: none; border-left: 1px solid var(--border); background: transparent;
            color: var(--text); font-size: 12px; font-weight: 700;
            padding: 5px 8px 5px 9px; cursor: pointer;
        }
        .sort-dir-btn svg { width: 13px; height: 13px; color: var(--accent); }
        .sort-dir-btn:active { opacity: 0.7; }

        .file-list { background: var(--surface); border-radius: 18px; border: 1px solid var(--border); overflow: hidden; }
        .file-row { display: flex; align-items: center; gap: 12px; padding: 12px 16px; border-bottom: 1px solid var(--border); cursor: pointer; }
        .file-row:last-child { border-bottom: none; }
        .file-row:active { background: var(--hover); }
        .file-row-icon { flex-shrink: 0; width: 40px; height: 40px; display: flex; align-items: center; justify-content: center; background: var(--chip-bg); border-radius: 11px; }
        .file-row-icon svg { width: 22px; height: 22px; display: block; }
        .file-row-info { flex: 1; min-width: 0; }
        .file-row-name { font-weight: 600; font-size: 14.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .file-row-loc { margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .file-row-loc sub {
            font-size: 11px; vertical-align: baseline; color: var(--accent);
            font-weight: 600; opacity: 0.9;
        }
        .file-row-size { font-size: 12px; color: var(--text-sec); margin-top: 2px; }
        .file-row-action { flex-shrink: 0; }
        .btn-dl {
            width: 38px; height: 38px; display: flex; align-items: center; justify-content: center;
            color: var(--accent); background: rgba(0,113,227,0.1); border-radius: 50%; text-decoration: none; border: none; cursor: pointer;
        }
        .btn-dl svg { width: 18px; height: 18px; }
        .btn-dl:active { transform: scale(0.88); }
        .empty { text-align: center; padding: 50px 20px; color: var(--text-sec); font-size: 14.5px; font-weight: 500; }
    </style>
</head>
<body>
    <div class="app">
        <div class="app-header">
            <h1>Family Home Share</h1>
            <div class="conn-badge"><span class="dot"></span> Local network only - uses no mobile data</div>
        </div>

        <div class="app-content">
            <div id="view-upload" class="view active">
                <div class="upload-zone" id="drop-zone">
                    <div class="upload-icon">
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M12 16V4M12 4L7.5 8.5M12 4L16.5 8.5"/>
                            <path d="M4 15V18C4 19.1046 4.89543 20 6 20H18C19.1046 20 20 19.1046 20 18V15"/>
                        </svg>
                    </div>
                    <h2>Select Files</h2>
                    <p>Tap here or drop files to send</p>
                    <input type="file" id="file-input" name="upload_files" multiple>
                </div>

                <div class="card" id="progress-wrapper" style="display:none;">
                    <div class="prog-head">
                        <div class="prog-big-pct" id="prog-pct">0%</div>
                        <div class="prog-count-badge" id="prog-count">0 of 0</div>
                    </div>
                    <div class="prog-current-file" id="prog-current-name">Preparing...</div>
                    <div class="warn-msg">&#9888;&#65039; Keep this tab open &amp; screen on</div>
                    <div class="bar-container"><div class="bar-fill" id="prog-fill"></div></div>
                    <div class="progress-stats">
                        <span id="prog-size">0 MB / 0 MB</span>
                        <span id="prog-eta"></span>
                    </div>
                    <div class="file-queue" id="upload-file-list"></div>

                    <div class="fail-box" id="fail-box">
                        <div class="fail-msg" id="fail-msg">Could not send this file.</div>
                        <div class="fail-actions">
                            <button class="btn-secondary" onclick="skipFailedFile()">Skip File</button>
                            <button class="btn-primary" onclick="retryFailedFile()">Retry</button>
                        </div>
                    </div>

                    <button class="btn-cancel" id="btn-cancel" onclick="cancelUpload()">Cancel Transfer</button>
                </div>

                <div class="card" id="summary-wrapper" style="display:none;">
                    <div class="summary-icon-wrap">
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>
                    </div>
                    <div class="summary-title" id="summary-title">Transfer Complete</div>
                    <div class="summary-sub" id="summary-sub">All files sent successfully</div>
                    <div class="summary-stats">
                        <div class="stat"><div class="stat-val" id="stat-count">0</div><div class="stat-label">Files</div></div>
                        <div class="stat"><div class="stat-val" id="stat-size">0 MB</div><div class="stat-label">Size</div></div>
                        <div class="stat"><div class="stat-val" id="stat-time">0s</div><div class="stat-label">Time</div></div>
                        <div class="stat"><div class="stat-val" id="stat-speed">0 MB/s</div><div class="stat-label">Speed</div></div>
                    </div>
                    <div class="summary-list" id="summary-list"></div>
                    <button class="btn-done" onclick="resetUI()">Done</button>
                </div>
            </div>

            <div id="view-browse" class="view">
                <div class="browse-toolbar">
                    <div class="search-box">
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <circle cx="11" cy="11" r="7"/>
                            <path d="M20 20l-3.8-3.8"/>
                        </svg>
                        <input type="text" id="search-input" placeholder="Search files or folders..." oninput="onSearchInput(this.value)">
                    </div>
                    <button class="icon-btn" onclick="refreshShare()" aria-label="Refresh">
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M20 4v5h-5"/>
                            <path d="M4 12a8 8 0 0 1 13.7-5.6L20 9"/>
                            <path d="M4 20v-5h5"/>
                            <path d="M20 12a8 8 0 0 1-13.7 5.6L4 15"/>
                        </svg>
                    </button>
                </div>

                <div class="browse-controls">
                    <div class="browse-summary" id="index-status">Indexing files...</div>
                    <div class="sort-group" role="group" aria-label="Sort files">
                        <button type="button" class="sort-pill active" id="sort-type" onclick="setSortBy('type')">Type</button>
                        <button type="button" class="sort-pill" id="sort-recent" onclick="setSortBy('recent')">Recent</button>
                        <button type="button" class="sort-pill" id="sort-size" onclick="setSortBy('size')">Size</button>
                        <button type="button" class="sort-dir-btn" id="sort-dir-btn" onclick="toggleSortDir()" aria-label="Toggle sort order">
                            <svg id="sort-dir-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                                <path d="M12 19V5M6 11l6-6 6 6"/>
                            </svg>
                            <span id="sort-dir-label">Asc</span>
                        </button>
                    </div>
                </div>

                <div class="file-list" id="tree-container"><div class="empty">Loading...</div></div>
                <div class="file-list" id="search-results" style="display:none;"></div>
            </div>
        </div>

        <nav class="tab-bar">
            <button class="tab-item active" id="tab-upload" onclick="switchTab('upload')">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M12 16V4M12 4L7.5 8.5M12 4L16.5 8.5"/>
                    <path d="M4 15V18C4 19.1046 4.89543 20 6 20H18C19.1046 20 20 19.1046 20 18V15"/>
                </svg>
                Send
            </button>
            <button class="tab-item" id="tab-browse" onclick="switchTab('browse')">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M12 4V16M12 16L7.5 11.5M12 16L16.5 11.5"/>
                    <path d="M4 15V18C4 19.1046 4.89543 20 6 20H18C19.1046 20 20 19.1046 20 18V15"/>
                </svg>
                Receive
            </button>
        </nav>
    </div>

    <script>
        const TOKEN = '__TOKEN__';
        const ICONS = __ICONS_JSON__;
        const MAX_AUTO_RETRIES = 3;
        const STALL_MS = 20000;

        let uploadQueue = [];
        let isUploading = false;
        let cancelled = false;
        let activeXHR = null;
        let totalSize = 0;
        let totalLoaded = 0;
        let globalFilesCount = 0;
        let currentFileIndex = 0;
        let wakeLock = null;
        let completedFiles = [];
        let startTime = 0;
        let pendingRetry = null;

        let treeCache = {};
        let expandedPaths = new Set();
        let indexPollTimer = null;
        let searchDebounce = null;
        let lastSearchResults = null;

        let sortBy = 'type';
        let sortDir = 'asc';

        function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
        function haptic() { try { if (navigator.vibrate) navigator.vibrate(8); } catch (e) {} }

        async function requestWakeLock() {
            try { if ('wakeLock' in navigator) wakeLock = await navigator.wakeLock.request('screen'); }
            catch (err) { console.log('Wake Lock error:', err); }
        }
        function releaseWakeLock() {
            if (wakeLock !== null) { wakeLock.release().then(() => { wakeLock = null; }).catch(()=>{}); }
        }
        document.addEventListener('visibilitychange', async () => {
            if (wakeLock !== null && document.visibilityState === 'visible' && isUploading) await requestWakeLock();
        });

        function switchTab(target) {
            haptic();
            document.getElementById('tab-upload').classList.toggle('active', target === 'upload');
            document.getElementById('tab-browse').classList.toggle('active', target === 'browse');
            document.getElementById('view-upload').classList.toggle('active', target === 'upload');
            document.getElementById('view-browse').classList.toggle('active', target === 'browse');
            if (target === 'browse') {
                loadTreeRoot();
                pollIndexStatus();
            } else if (indexPollTimer) {
                clearInterval(indexPollTimer);
                indexPollTimer = null;
            }
        }

        function formatBytes(bytes) {
            if (bytes <= 0) return '0 B';
            const k = 1024, sizes = ['B', 'KB', 'MB', 'GB'];
            const i = Math.floor(Math.log(bytes) / Math.log(k));
            return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
        }

        function getIcon(filename) {
            const idx = filename.lastIndexOf('.');
            const ext = idx > 0 ? filename.slice(idx + 1).toLowerCase() : '';
            return ICONS[ext] || ICONS['default'];
        }

        function escapeHtml(str) {
            const d = document.createElement('div');
            d.textContent = str;
            return d.innerHTML;
        }

        function encodePath(p) {
            return p.split('/').map(encodeURIComponent).join('/');
        }

        const dlIconSvg = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19.5h14"/></svg>';

        function updateSortUI() {
            ['type', 'recent', 'size'].forEach(mode => {
                const el = document.getElementById('sort-' + mode);
                if (el) el.classList.toggle('active', sortBy === mode);
            });
            const labelEl = document.getElementById('sort-dir-label');
            const iconEl = document.getElementById('sort-dir-icon');
            if (labelEl) labelEl.textContent = sortDir === 'asc' ? 'Asc' : 'Desc';
            if (iconEl) {
                iconEl.innerHTML = sortDir === 'asc'
                    ? '<path d="M12 19V5M6 11l6-6 6 6"/>'
                    : '<path d="M12 5v14M6 13l6 6 6-6"/>';
            }
        }

        function setSortBy(mode) {
            haptic();
            if (sortBy === mode) {
                sortDir = sortDir === 'asc' ? 'desc' : 'asc';
            } else {
                sortBy = mode;
                sortDir = mode === 'type' ? 'asc' : 'desc';
            }
            updateSortUI();
            applyCurrentSort();
        }

        function toggleSortDir() {
            haptic();
            sortDir = sortDir === 'asc' ? 'desc' : 'asc';
            updateSortUI();
            applyCurrentSort();
        }

        function applyCurrentSort() {
            const q = document.getElementById('search-input').value.trim();
            if (q && lastSearchResults !== null) {
                renderSearchResults(lastSearchResults);
            } else {
                renderTree();
            }
        }

        function getExt(name) {
            const idx = name.lastIndexOf('.');
            return idx > 0 ? name.slice(idx + 1).toLowerCase() : '';
        }

        function sortEntries(items) {
            const dirMul = sortDir === 'asc' ? 1 : -1;
            return [...items].sort((a, b) => {
                const aDir = !!a.is_dir;
                const bDir = !!b.is_dir;

                if (sortBy === 'type') {
                    if (aDir !== bDir) return aDir ? -1 : 1;
                    if (aDir && bDir) {
                        return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }) * dirMul;
                    }
                    const extA = a.ext !== undefined ? a.ext : getExt(a.name);
                    const extB = b.ext !== undefined ? b.ext : getExt(b.name);
                    const extCmp = extA.localeCompare(extB, undefined, { sensitivity: 'base' });
                    if (extCmp !== 0) return extCmp * dirMul;
                    return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }) * dirMul;
                }

                if (sortBy === 'recent') {
                    const mA = a.mtime || 0;
                    const mB = b.mtime || 0;
                    if (mA !== mB) return (mA - mB) * dirMul;
                    if (aDir !== bDir) return aDir ? -1 : 1;
                    return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
                }

                if (sortBy === 'size') {
                    const sA = aDir ? -1 : (a.size || 0);
                    const sB = bDir ? -1 : (b.size || 0);
                    if (sA !== sB) return (sA - sB) * dirMul;
                    return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }) * dirMul;
                }

                return 0;
            });
        }

        async function fetchTree(path) {
            const res = await fetch(`/api/tree?path=${encodeURIComponent(path)}&t=${TOKEN}`);
            return res.json();
        }

        async function loadTreeRoot() {
            const container = document.getElementById('tree-container');
            container.innerHTML = '<div class="empty">Loading...</div>';
            try {
                treeCache[''] = await fetchTree('');
                renderTree();
            } catch (e) {
                container.innerHTML = '<div class="empty">Could not reach the server.</div>';
            }
        }

        function renderTree() {
            const container = document.getElementById('tree-container');
            const html = renderNodes(treeCache[''] || [], 0);
            container.innerHTML = html || '<div class="empty">This folder is empty.</div>';
            attachTreeHandlers();
        }

        function renderNodes(nodes, depth) {
            if (!nodes || !nodes.length) return '';
            const sorted = sortEntries(nodes);
            return sorted.map(n => {
                if (n.is_dir) {
                    const expanded = expandedPaths.has(n.path);
                    const icon = expanded ? ICONS['folder-open'] : ICONS['folder'];
                    let childHtml = '';
                    if (expanded && treeCache[n.path]) {
                        childHtml = renderNodes(treeCache[n.path], depth + 1);
                    }
                    return `
                        <div class="file-row tree-row" data-path="${escapeHtml(n.path)}" data-dir="1" style="padding-left:${16 + depth * 16}px">
                            <div class="file-row-icon">${icon}</div>
                            <div class="file-row-info"><div class="file-row-name">${escapeHtml(n.name)}</div></div>
                            <div class="file-row-action">
                                <button class="btn-dl zip-btn" data-path="${escapeHtml(n.path)}" data-name="${escapeHtml(n.name)}" aria-label="Download folder as ZIP">${dlIconSvg}</button>
                            </div>
                        </div>` + childHtml;
                } else {
                    return `
                        <div class="file-row" style="padding-left:${16 + depth * 16}px; cursor: default;">
                            <div class="file-row-icon">${getIcon(n.name)}</div>
                            <div class="file-row-info">
                                <div class="file-row-name">${escapeHtml(n.name)}</div>
                                <div class="file-row-size">${formatBytes(n.size)}</div>
                            </div>
                            <div class="file-row-action">
                                <a href="/download/${encodePath(n.path)}?t=${TOKEN}" download class="btn-dl" aria-label="Download">${dlIconSvg}</a>
                            </div>
                        </div>`;
                }
            }).join('');
        }

        function attachTreeHandlers() {
            document.querySelectorAll('.tree-row[data-dir="1"]').forEach(row => {
                row.addEventListener('click', async (e) => {
                    if (e.target.closest('.zip-btn')) return;
                    haptic();
                    const path = row.dataset.path;
                    if (expandedPaths.has(path)) {
                        expandedPaths.delete(path);
                    } else {
                        if (!treeCache[path]) {
                            try { treeCache[path] = await fetchTree(path); }
                            catch (e) { treeCache[path] = []; }
                        }
                        expandedPaths.add(path);
                    }
                    renderTree();
                });
            });
            document.querySelectorAll('.zip-btn').forEach(btn => {
                btn.addEventListener('click', async (e) => {
                    e.stopPropagation();
                    haptic();
                    const path = btn.dataset.path;
                    const name = btn.dataset.name;
                    try {
                        const res = await fetch(`/api/folder_size?path=${encodeURIComponent(path)}&t=${TOKEN}`);
                        const info = await res.json();
                        const GB = 1024 * 1024 * 1024;
                        if (info.size > 2 * GB) {
                            const ok = confirm(`"${name}" is ${formatBytes(info.size)}. This may take a while. Continue?`);
                            if (!ok) return;
                        }
                    } catch (e) {}
                    window.location.href = `/download_folder/${encodePath(path)}?t=${TOKEN}`;
                });
            });
        }

        function onSearchInput(val) {
            clearTimeout(searchDebounce);
            if (!val.trim()) {
                lastSearchResults = null;
                document.getElementById('search-results').style.display = 'none';
                document.getElementById('tree-container').style.display = 'block';
                renderTree();
                return;
            }
            searchDebounce = setTimeout(() => runSearch(val.trim()), 250);
        }

        function renderSearchResults(results) {
            const box = document.getElementById('search-results');
            if (!results || !results.length) {
                box.innerHTML = '<div class="empty">No matches found.</div>';
                return;
            }
            const sorted = sortEntries(results);
            box.innerHTML = sorted.map(f => {
                const normDir = (f.dir || '').replace(/\\\\/g, '/').replace(/^\\/+|\\/+$/g, '');
                const locHtml = normDir
                    ? `<div class="file-row-loc"><sub>/${escapeHtml(normDir)}</sub></div>`
                    : '';
                return `
                    <div class="file-row" style="cursor:default;">
                        <div class="file-row-icon">${getIcon(f.name)}</div>
                        <div class="file-row-info">
                            <div class="file-row-name">${escapeHtml(f.name)}</div>
                            ${locHtml}
                            <div class="file-row-size">${formatBytes(f.size)}</div>
                        </div>
                        <div class="file-row-action">
                            <a href="/download/${encodePath(f.path)}?t=${TOKEN}" download class="btn-dl" aria-label="Download">${dlIconSvg}</a>
                        </div>
                    </div>
                `;
            }).join('');
        }

        async function runSearch(term) {
            const box = document.getElementById('search-results');
            document.getElementById('tree-container').style.display = 'none';
            box.style.display = 'block';
            box.innerHTML = '<div class="empty">Searching...</div>';
            try {
                const res = await fetch(`/api/search?q=${encodeURIComponent(term)}&t=${TOKEN}`);
                lastSearchResults = await res.json();
                renderSearchResults(lastSearchResults);
            } catch (e) {
                box.innerHTML = '<div class="empty">Search failed. Try again.</div>';
            }
        }

        function pollIndexStatus() {
            if (indexPollTimer) clearInterval(indexPollTimer);
            indexPollTimer = setInterval(async () => {
                try {
                    const res = await fetch(`/api/index_status?t=${TOKEN}`);
                    const st = await res.json();
                    const el = document.getElementById('index-status');
                    if (st.building) {
                        el.textContent = `Indexing... ${st.count} files`;
                    } else if (st.ready) {
                        el.textContent = `${st.count} files indexed`;
                        clearInterval(indexPollTimer);
                        indexPollTimer = null;
                    }
                } catch (e) {}
            }, 1000);
        }

        async function refreshShare() {
            haptic();
            document.getElementById('index-status').textContent = 'Re-indexing...';
            try { await fetch(`/api/reindex?t=${TOKEN}`); } catch (e) {}
            treeCache = {};
            expandedPaths.clear();
            lastSearchResults = null;
            document.getElementById('search-input').value = '';
            document.getElementById('search-results').style.display = 'none';
            document.getElementById('tree-container').style.display = 'block';
            loadTreeRoot();
            pollIndexStatus();
        }

        // --- SEND / UPLOAD TAB (unchanged engine) ---
        const dropZone = document.getElementById('drop-zone');
        const fileInput = document.getElementById('file-input');
        const progWrapper = document.getElementById('progress-wrapper');
        const summaryWrapper = document.getElementById('summary-wrapper');
        const progFill = document.getElementById('prog-fill');
        const progPct = document.getElementById('prog-pct');
        const progSize = document.getElementById('prog-size');
        const progCount = document.getElementById('prog-count');
        const progCurrentName = document.getElementById('prog-current-name');
        const uploadFileList = document.getElementById('upload-file-list');
        const failBox = document.getElementById('fail-box');
        const failMsg = document.getElementById('fail-msg');
        const btnCancel = document.getElementById('btn-cancel');

        dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.style.borderColor = "var(--accent)"; });
        dropZone.addEventListener('dragleave', (e) => { e.preventDefault(); dropZone.style.borderColor = "var(--border)"; });
        dropZone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropZone.style.borderColor = "var(--border)";
            if (e.dataTransfer.files.length) handleFiles(e.dataTransfer.files);
        });
        dropZone.addEventListener('click', () => { haptic(); fileInput.click(); });
        fileInput.addEventListener('change', () => { if (fileInput.files.length) handleFiles(fileInput.files); });

        function cancelUpload() {
            haptic();
            cancelled = true;
            if (activeXHR) { try { activeXHR.abort(); } catch (e) {} activeXHR = null; }
            uploadQueue = [];
            pendingRetry = null;
            isUploading = false;
            releaseWakeLock();
            resetUI();
        }

        function resetUI() {
            progWrapper.style.display = 'none';
            summaryWrapper.style.display = 'none';
            failBox.style.display = 'none';
            btnCancel.style.display = 'block';
            progFill.style.background = 'var(--accent)';
            dropZone.style.display = 'block';
            fileInput.value = '';
            uploadFileList.innerHTML = '';
            cancelled = false;
            pendingRetry = null;
        }

        function handleFiles(files) {
            totalSize = 0; totalLoaded = 0;
            globalFilesCount = files.length;
            currentFileIndex = 0;
            uploadQueue = [];
            completedFiles = [];
            cancelled = false;
            pendingRetry = null;
            startTime = Date.now();

            let listHTML = '';
            for (let i = 0; i < files.length; i++) {
                totalSize += files[i].size;
                uploadQueue.push(files[i]);
                listHTML += `
                    <div class="q-item" id="q-item-${i}">
                        <div class="q-icon">${getIcon(files[i].name)}</div>
                        <div class="q-body">
                            <div class="q-top">
                                <span class="q-name">${escapeHtml(files[i].name)}</span>
                                <span class="q-meta">${formatBytes(files[i].size)}</span>
                            </div>
                            <div class="q-bar-bg"><div class="q-bar-fill" id="q-bar-${i}"></div></div>
                        </div>
                        <div class="q-status" id="q-status-${i}"><div class="dot-pending"></div></div>
                    </div>`;
            }
            uploadFileList.innerHTML = listHTML;

            dropZone.style.display = 'none';
            summaryWrapper.style.display = 'none';
            failBox.style.display = 'none';
            btnCancel.style.display = 'block';
            progWrapper.style.display = 'block';
            progFill.style.width = '0%';
            progFill.style.background = 'var(--accent)';
            progPct.innerText = '0%';
            progCurrentName.innerText = 'Preparing...';
            progSize.innerText = `0 MB / ${formatBytes(totalSize)}`;
            progCount.innerText = `1 of ${globalFilesCount}`;

            if (!isUploading) { requestWakeLock(); processQueue(); }
        }

        function setItemState(index, state) {
            const item = document.getElementById(`q-item-${index}`);
            const status = document.getElementById(`q-status-${index}`);
            if (!item || !status) return;
            item.classList.remove('active', 'done', 'error');
            if (state === 'active') {
                item.classList.add('active');
                status.innerHTML = '<div class="spinner"></div>';
                item.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            } else if (state === 'done') {
                item.classList.add('done');
                status.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="var(--success)" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>';
            } else if (state === 'error') {
                item.classList.add('error');
                status.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="var(--danger)" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6L6 18M6 6l12 12"/></svg>';
            } else {
                status.innerHTML = '<div class="dot-pending"></div>';
            }
        }

        async function processQueue() {
            if (cancelled) { isUploading = false; releaseWakeLock(); return; }
            if (uploadQueue.length === 0) { finishSuccessAll(); return; }

            isUploading = true;
            const file = uploadQueue.shift();
            const index = currentFileIndex;
            const ok = await runFile(file, index);

            if (cancelled) { isUploading = false; releaseWakeLock(); return; }

            if (!ok) {
                pendingRetry = { file, index };
                showFailureUI(file);
                return;
            }
            currentFileIndex++;
            processQueue();
        }

        async function runFile(file, index) {
            setItemState(index, 'active');
            progCount.innerText = `${index + 1} of ${globalFilesCount}`;
            progCurrentName.innerText = file.name;
            const success = await uploadRawBinary(file, index);
            if (success) {
                setItemState(index, 'done');
                completedFiles.push({ name: file.name, size: file.size });
            }
            return success;
        }

        function showFailureUI(file) {
            releaseWakeLock();
            setItemState(pendingRetry.index, 'error');
            failMsg.innerText = `Couldn't send "${file.name}" - the connection kept dropping.`;
            failBox.style.display = 'block';
            btnCancel.style.display = 'none';
            progFill.style.background = 'var(--danger)';
            progCurrentName.innerText = 'Paused - action needed';
        }

        function hideFailureUI() {
            failBox.style.display = 'none';
            btnCancel.style.display = 'block';
            progFill.style.background = 'var(--accent)';
        }

        async function retryFailedFile() {
            if (!pendingRetry) return;
            haptic();
            const { file, index } = pendingRetry;
            pendingRetry = null;
            hideFailureUI();
            requestWakeLock();
            const ok = await runFile(file, index);
            if (cancelled) { isUploading = false; releaseWakeLock(); return; }
            if (!ok) { pendingRetry = { file, index }; showFailureUI(file); return; }
            currentFileIndex++;
            processQueue();
        }

        function skipFailedFile() {
            if (!pendingRetry) return;
            haptic();
            const { index } = pendingRetry;
            setItemState(index, 'error');
            pendingRetry = null;
            hideFailureUI();
            requestWakeLock();
            currentFileIndex++;
            processQueue();
        }

        function finishSuccessAll() {
            isUploading = false;
            releaseWakeLock();

            const elapsedSec = Math.max(0.1, (Date.now() - startTime) / 1000);
            const sentBytes = completedFiles.reduce((a, f) => a + f.size, 0);
            const speed = sentBytes / elapsedSec;
            const count = completedFiles.length;

            document.getElementById('summary-title').innerText =
                count === globalFilesCount ? 'Transfer Complete' : 'Transfer Finished (with skips)';
            document.getElementById('summary-sub').innerText =
                `${count} of ${globalFilesCount} file${globalFilesCount !== 1 ? 's' : ''} sent`;
            document.getElementById('stat-count').innerText = count;
            document.getElementById('stat-size').innerText = formatBytes(sentBytes);
            document.getElementById('stat-time').innerText = elapsedSec < 60
                ? `${elapsedSec.toFixed(0)}s` : `${(elapsedSec/60).toFixed(1)}m`;
            document.getElementById('stat-speed').innerText = formatBytes(speed) + '/s';

            document.getElementById('summary-list').innerHTML = completedFiles.map(f => `
                <div class="q-item">
                    <div class="q-icon">${getIcon(f.name)}</div>
                    <div class="q-body">
                        <div class="q-top">
                            <span class="q-name">${escapeHtml(f.name)}</span>
                            <span class="q-meta">${formatBytes(f.size)}</span>
                        </div>
                    </div>
                    <div class="q-status"><svg viewBox="0 0 24 24" fill="none" stroke="var(--success)" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg></div>
                </div>
            `).join('');

            progWrapper.style.display = 'none';
            summaryWrapper.style.display = 'block';
        }

        function uploadRawBinary(file, index) {
            return new Promise((resolve) => {
                attemptUpload(1);

                function attemptUpload(attempt) {
                    const xhr = new XMLHttpRequest();
                    activeXHR = xhr;
                    xhr.open('POST', '/api/upload_raw?t=' + TOKEN);
                    xhr.timeout = 0;
                    xhr.setRequestHeader('X-File-Name', encodeURIComponent(file.name));
                    xhr.setRequestHeader('Content-Type', 'application/octet-stream');

                    let previousLoaded = 0;
                    let lastActivity = Date.now();
                    let settled = false;

                    const watchdog = setInterval(() => {
                        if (Date.now() - lastActivity > STALL_MS) {
                            clearInterval(watchdog);
                            try { xhr.abort(); } catch (e) {}
                        }
                    }, 2000);

                    xhr.upload.onprogress = (e) => {
                        lastActivity = Date.now();
                        if (e.lengthComputable) {
                            const filePct = Math.round((e.loaded / e.total) * 100);
                            const fileBar = document.getElementById(`q-bar-${index}`);
                            if (fileBar) fileBar.style.width = filePct + '%';

                            const diff = e.loaded - previousLoaded;
                            totalLoaded += diff;
                            previousLoaded = e.loaded;

                            const globalPct = totalSize > 0 ? Math.round((totalLoaded / totalSize) * 100) : 100;
                            progFill.style.width = globalPct + '%';
                            progPct.innerText = globalPct + '%';
                            progSize.innerText = `${formatBytes(totalLoaded)} / ${formatBytes(totalSize)}`;
                        }
                    };

                    const finishFail = async () => {
                        if (settled) return;
                        settled = true;
                        clearInterval(watchdog);
                        activeXHR = null;
                        totalLoaded -= previousLoaded;
                        if (totalLoaded < 0) totalLoaded = 0;

                        if (cancelled) { resolve(false); return; }
                        if (attempt < MAX_AUTO_RETRIES) {
                            progCurrentName.innerText = `Retrying "${file.name}" (${attempt + 1}/${MAX_AUTO_RETRIES})...`;
                            await sleep(1000 * attempt);
                            attemptUpload(attempt + 1);
                        } else {
                            resolve(false);
                        }
                    };

                    xhr.onload = () => {
                        if (settled) return;
                        if (xhr.status >= 200 && xhr.status < 300) {
                            settled = true;
                            clearInterval(watchdog);
                            activeXHR = null;
                            if (previousLoaded < file.size) totalLoaded += (file.size - previousLoaded);
                            resolve(true);
                        } else { finishFail(); }
                    };
                    xhr.onerror = finishFail;
                    xhr.onabort = finishFail;
                    xhr.ontimeout = finishFail;

                    xhr.send(file);
                }
            });
        }
    </script>
</body>
</html>"""


# --- THE ZERO-STALL RAW BINARY HTTP ENGINE (V13/V16.1 core + Host Endpoints) ---
class SecureSPAHandler(http.server.BaseHTTPRequestHandler):
    timeout = 120

    def setup(self):
        super().setup()
        # Prevent TCP stalling over mobile Wi-Fi Hotspots
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.request.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except Exception:
            pass

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        self.send_header('Pragma', 'no-cache')
        super().end_headers()

    def verify_auth_token(self, qs=None) -> bool:
        if qs is None:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        supplied = qs.get('t', [''])[0]
        return hmac.compare_digest(supplied, SERVER_TOKEN)

    def verify_host_token(self, qs=None) -> bool:
        """Strictly authenticates local Host UI requests from 127.0.0.1 only."""
        client_ip = self.client_address[0]
        if client_ip not in ('127.0.0.1', '::1', 'localhost'):
            return False
        if qs is None:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        supplied = qs.get('ht', [''])[0]
        return hmac.compare_digest(supplied, HOST_TOKEN)

    def log_message(self, format, *args):
        if 'favicon.ico' in (args[0] if args else ''):
            return
        super().log_message(format, *args)

    def _json(self, obj, status=200):
        payload = json.dumps(obj).encode('utf-8')
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        global ACTIVE_IP
        parsed = urllib.parse.urlparse(self.path)
        parsed_path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed_path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return

        # --- HOST UI ENDPOINTS (Localhost Only) ---
        if parsed_path == '/host' or parsed_path.startswith('/api/host/'):
            if not self.verify_host_token(qs):
                return self.send_error(403)

            if parsed_path == '/host':
                html = (
                    HOST_HTML
                    .replace("__HOST_TOKEN__", HOST_TOKEN)
                    .replace("__FOLDER_ICON__", SVGS["folder"])
                )
                body = html.encode('utf-8')
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            elif parsed_path == '/api/host/status':
                req_ip = qs.get('ip', [''])[0].strip()
                ips = get_all_local_ips()
                if req_ip and req_ip in ips:
                    ACTIVE_IP = req_ip
                active_ip = get_best_ip()
                receiver_url = f"http://{active_ip}:{PORT}/?t={SERVER_TOKEN}"
                qr_svg = generate_qr_svg(receiver_url)
                self._json({
                    "active_ip": active_ip,
                    "ips": ips,
                    "receiver_url": receiver_url,
                    "qr_svg": qr_svg,
                    "shared_root": SHARED_ROOT,
                    "index": INDEX_STATUS,
                    "quick_roots": get_quick_roots(),
                })
                return

            elif parsed_path == '/api/host/browse_dirs':
                req_path = qs.get('path', [''])[0].strip()
                target = os.path.abspath(req_path) if (req_path and os.path.isdir(req_path)) else SHARED_ROOT
                parent = os.path.dirname(target.rstrip(os.sep)) or target
                dirs = []
                try:
                    for entry in sorted(os.listdir(target), key=str.lower):
                        if entry.startswith('.'):
                            continue
                        full_entry = os.path.join(target, entry)
                        if os.path.isdir(full_entry):
                            dirs.append({"name": entry, "path": full_entry})
                except Exception:
                    pass
                self._json({"current": target, "parent": parent, "dirs": dirs})
                return

        # --- RECEIVER UI ENDPOINTS (LAN Clients) ---
        if not self.verify_auth_token(qs):
            return self.send_error(403)

        if parsed_path == '/':
            html = SPA_HTML.replace("__TOKEN__", SERVER_TOKEN).replace("__ICONS_JSON__", json.dumps(ICONS_MAP))
            body = html.encode('utf-8')
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif parsed_path == '/api/tree':
            rel = qs.get('path', [''])[0]
            try:
                full = safe_join(SHARED_ROOT, rel)
            except ValueError:
                return self.send_error(403)
            if not os.path.isdir(full):
                return self.send_error(404)
            try:
                children = []
                script_abs = os.path.abspath(__file__)
                for name in sorted(os.listdir(full), key=str.lower):
                    if name.startswith('.'):
                        continue
                    item_full = os.path.join(full, name)
                    item_rel = (rel + '/' + name) if rel else name
                    if os.path.isdir(item_full):
                        try:
                            mtime = os.path.getmtime(item_full)
                        except OSError:
                            mtime = 0
                        children.append({
                            "name": name,
                            "path": item_rel,
                            "is_dir": True,
                            "size": 0,
                            "mtime": mtime,
                        })
                    elif os.path.isfile(item_full):
                        if os.path.abspath(item_full) == script_abs:
                            continue
                        try:
                            st = os.stat(item_full)
                            size = st.st_size
                            mtime = st.st_mtime
                        except OSError:
                            size = 0
                            mtime = 0
                        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
                        children.append({
                            "name": name,
                            "path": item_rel,
                            "is_dir": False,
                            "size": size,
                            "mtime": mtime,
                            "ext": ext,
                        })
                self._json(children)
            except Exception:
                self.send_error(500)

        elif parsed_path == '/api/search':
            raw_term = qs.get('q', [''])[0].strip().lower()
            if not raw_term:
                self._json([])
                return
            term_no_dot = raw_term.lstrip('.')
            term_clean_path = raw_term.strip('/')
            with INDEX_LOCK:
                snapshot = list(FILE_INDEX)
            results = []
            for item in snapshot:
                name_l = item['name'].lower()
                ext_l = item['ext'].lower()
                dir_l = item['dir'].replace('\\', '/').lower()
                dir_parts = [p for p in dir_l.split('/') if p]

                folder_match = False
                if term_clean_path:
                    if (
                        term_clean_path == dir_l
                        or dir_l.startswith(term_clean_path + '/')
                        or term_clean_path in dir_parts
                        or term_clean_path in dir_l
                    ):
                        folder_match = True

                if raw_term in name_l or term_no_dot == ext_l or folder_match:
                    results.append(item)
                    if len(results) >= 2000:
                        break
            self._json(results)

        elif parsed_path == '/api/folder_size':
            rel = qs.get('path', [''])[0]
            try:
                full = safe_join(SHARED_ROOT, rel)
            except ValueError:
                return self.send_error(403)
            total = 0
            count = 0
            for dirpath, dirnames, filenames in os.walk(full):
                for fn in filenames:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, fn))
                        count += 1
                    except OSError:
                        pass
            self._json({"size": total, "count": count})

        elif parsed_path == '/api/index_status':
            self._json(INDEX_STATUS)

        elif parsed_path == '/api/reindex':
            threading.Thread(target=build_index, daemon=True).start()
            self._json({"status": "ok"})

        elif parsed_path.startswith('/download/'):
            rel = urllib.parse.unquote(parsed_path[len('/download/'):])
            try:
                full = safe_join(SHARED_ROOT, rel)
            except ValueError:
                return self.send_error(403)
            if not os.path.isfile(full):
                return self.send_error(404)
            try:
                size = os.path.getsize(full)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", f'attachment; filename="{os.path.basename(full)}"')
                self.end_headers()
                with open(full, 'rb') as f:
                    shutil.copyfileobj(f, self.wfile, length=1048576 * 4)
            except Exception:
                pass

        elif parsed_path.startswith('/download_folder/'):
            rel = urllib.parse.unquote(parsed_path[len('/download_folder/'):])
            try:
                full = safe_join(SHARED_ROOT, rel)
            except ValueError:
                return self.send_error(403)
            if not os.path.isdir(full):
                return self.send_error(404)
            folder_name = os.path.basename(full.rstrip(os.sep)) or "share"
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{folder_name}.zip"')
                self.send_header("Connection", "close")
                self.end_headers()
                writer = _ZipStreamWriter(self.wfile)
                with zipfile.ZipFile(writer, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
                    for dirpath, dirnames, filenames in os.walk(full):
                        for fn in filenames:
                            file_full = os.path.join(dirpath, fn)
                            arcname = os.path.join(folder_name, os.path.relpath(file_full, full))
                            try:
                                zf.write(file_full, arcname)
                            except Exception:
                                continue
            except Exception as e:
                print(f"[ZIP ERROR] {e!r}")
            finally:
                self.close_connection = True
        else:
            self.send_error(404)

    def do_POST(self):
        global SHARED_ROOT
        parsed = urllib.parse.urlparse(self.path)
        parsed_path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # --- HOST FOLDER SWITCH ENDPOINT (Localhost Only) ---
        if parsed_path == '/api/host/set_folder':
            if not self.verify_host_token(qs):
                return self.send_error(403)
            new_path = qs.get('path', [''])[0].strip()
            if new_path and os.path.isdir(new_path):
                SHARED_ROOT = os.path.abspath(new_path)
                cfg = load_config()
                cfg['last_shared'] = SHARED_ROOT
                save_config(cfg)
                threading.Thread(target=build_index, daemon=True).start()
                self._json({"status": "ok", "shared_root": SHARED_ROOT})
            else:
                self._json({"status": "error", "message": "Invalid folder"}, status=400)
            return

        # --- RECEIVER RAW BINARY UPLOAD ENDPOINT ---
        if not self.verify_auth_token(qs):
            return self.send_error(403)

        if parsed_path == '/api/upload_raw':
            file_path = None
            try:
                file_name_encoded = self.headers.get('X-File-Name', 'unknown_file.bin')
                file_name = urllib.parse.unquote(file_name_encoded)
                safe_name = os.path.basename(file_name)
                if not safe_name:
                    safe_name = "unnamed_upload.bin"
                if safe_name == os.path.basename(__file__):
                    safe_name = "up_" + safe_name

                content_length = int(self.headers.get('Content-Length', 0))
                bytes_read = 0
                chunk_size = 1048576 * 4

                file_path = os.path.join(SHARED_ROOT, safe_name)

                try:
                    with open(file_path, 'wb') as f:
                        while bytes_read < content_length:
                            read_size = min(chunk_size, content_length - bytes_read)
                            chunk = self.rfile.read(read_size)
                            if not chunk:
                                raise ConnectionAbortedError("Client disconnected prematurely.")
                            f.write(chunk)
                            bytes_read += len(chunk)

                    if not INDEX_STATUS['building']:
                        threading.Thread(target=build_index, daemon=True).start()

                    payload = b'{"status": "success"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                except Exception as stream_error:
                    print(f"\n[ROLLBACK] Interrupted ({stream_error!r}). Purging partial file: {safe_name}")
                    if file_path and os.path.exists(file_path):
                        try:
                            os.remove(file_path)
                        except OSError:
                            pass
                    raise stream_error

            except Exception as e:
                try:
                    self.send_error(500, str(e))
                except Exception:
                    pass
        else:
            self.send_error(404)


class ThreadedFileServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def launch_android_or_desktop_host_ui(host_url):
    """
    On Android: Launches a full-screen native Android WebView pointing to host_url.
    On PC (for testing): Opens host_url in the default browser and keeps server running.
    """
    if IS_ANDROID:
        try:
            # If compiled with p4a --bootstrap=webview, p4a automatically opens port 8000,
            # or if compiled with Kivy/SDL2 bootstrap, we attach a native Android WebView:
            from jnius import autoclass
            from android.runnable import run_on_ui_thread

            PythonActivity = autoclass('org.kivy.android.PythonActivity')
            WebView = autoclass('android.webkit.WebView')
            WebViewClient = autoclass('android.webkit.WebViewClient')
            WebChromeClient = autoclass('android.webkit.WebChromeClient')

            @run_on_ui_thread
            def create_webview():
                activity = PythonActivity.mActivity
                webview = WebView(activity)
                settings = webview.getSettings()
                settings.setJavaScriptEnabled(True)
                settings.setDomStorageEnabled(True)
                settings.setAllowFileAccess(True)
                webview.setWebViewClient(WebViewClient())
                webview.setWebChromeClient(WebChromeClient())
                activity.setContentView(webview)
                webview.loadUrl(host_url)

            create_webview()
            while True:
                time.sleep(1)
        except Exception:
            # Fallback if running under p4a webview bootstrap
            while True:
                time.sleep(1)
    else:
        import webbrowser
        print("=" * 70)
        print(" FAMILY HOME SHARE - Mobile Hotspot Edition (Host Mode)")
        print(f" > Host Dashboard UI : {host_url}")
        print(f" > Receiver LAN URL  : http://{get_best_ip()}:{PORT}/?t={SERVER_TOKEN}")
        print("=" * 70)
        try:
            webbrowser.open(host_url)
        except Exception:
            pass
        while True:
            time.sleep(1)


def main():
    global SHARED_ROOT
    init_android_environment()
    SHARED_ROOT = get_default_shared_folder()
    threading.Thread(target=build_index, daemon=True).start()

    try:
        httpd = ThreadedFileServer(("0.0.0.0", PORT), SecureSPAHandler)
    except OSError:
        print(f"[FATAL] Port {PORT} is occupied.")
        return

    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()

    host_url = f"http://127.0.0.1:{PORT}/host?ht={HOST_TOKEN}"
    try:
        launch_android_or_desktop_host_ui(host_url)
    except KeyboardInterrupt:
        print("\n[System] Shutting down...")
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
