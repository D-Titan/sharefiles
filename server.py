#!/usr/bin/env python3
"""
Family Home Share - Mobile-to-Mobile Hotspot Edition (V17.1)
Separates frontend templates (host.html & index.html) and fixes p4a webview startup.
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
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def init_android_environment():
    """Safely requests storage permissions & acquires WakeLock/WifiLock after Activity init."""
    global ANDROID_WAKE_LOCK, ANDROID_WIFI_LOCK
    if not IS_ANDROID:
        return
    try:
        from jnius import autoclass
        PythonActivity = autoclass('org.kivy.android.PythonActivity')
        Context = autoclass('android.content.Context')
        BuildVersion = autoclass('android.os.Build$VERSION')
        activity = PythonActivity.mActivity
        if activity is None:
            return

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

        # 2. Acquire CPU Partial WakeLock
        PowerManager = autoclass('android.os.PowerManager')
        pm = activity.getSystemService(Context.POWER_SERVICE)
        ANDROID_WAKE_LOCK = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "FamilyHomeShare:HotspotWakeLock")
        if not ANDROID_WAKE_LOCK.isHeld():
            ANDROID_WAKE_LOCK.acquire()

        # 3. Acquire High-Performance Wi-Fi Lock
        WifiManager = autoclass('android.net.wifi.WifiManager')
        wm = activity.getApplicationContext().getSystemService(Context.WIFI_SERVICE)
        ANDROID_WIFI_LOCK = wm.createWifiLock(3, "FamilyHomeShare:HotspotWifiLock")
        if not ANDROID_WIFI_LOCK.isHeld():
            ANDROID_WIFI_LOCK.acquire()
    except Exception as e:
        print(f"[Android Init Note] {e}")


# --- SECURITY & STATE ---
PORT = 5000
SERVER_TOKEN = secrets.token_urlsafe(8)
HOST_TOKEN = secrets.token_urlsafe(12)


def get_config_path():
    if IS_ANDROID:
        base = os.environ.get('ANDROID_PRIVATE', '/storage/emulated/0/Download')
        return os.path.join(base, '.fhs_config.json')
    return os.path.join(BASE_DIR, '.fhs_config.json')


CONFIG_PATH = get_config_path()

SHARED_ROOT = None
ACTIVE_IP = None
FILE_INDEX = []
INDEX_LOCK = threading.Lock()
INDEX_STATUS = {"building": False, "count": 0, "ready": False}


# --- UNIFIED, OFFLINE INLINE SVG ICONS ---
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


def load_html_template(filename: str) -> str:
    """Loads an external HTML frontend file from the application directory."""
    path = os.path.join(BASE_DIR, filename)
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()


# --- PATH SAFETY ---
def safe_join(root, rel_path):
    rel_path = (rel_path or '').replace('\\', '/').lstrip('/')
    full = os.path.normpath(os.path.join(root, rel_path))
    root_norm = os.path.normpath(root)
    if full != root_norm and not full.startswith(root_norm + os.sep):
        raise ValueError("Path traversal blocked")
    return full


# --- BACKGROUND FILE INDEX ---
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
        rel_dir = '' if rel_dir == '.' else rel_dir.replace('\\', '/')
        for fn in filenames:
            if fn.startswith('.'):
                continue
            full = os.path.join(dirpath, fn)
            if os.path.abspath(full) == script_abs:
                continue
            try:
                st = os.stat(full)
                size, mtime = st.st_size, st.st_mtime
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


# --- CONFIG ---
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
    found = []

    def add_ip(ip):
        if _is_private_lan_ip(ip) and ip not in found:
            found.append(ip)

    if os.path.exists('/proc/net/fib_trie'):
        try:
            with open('/proc/net/fib_trie', 'r') as f:
                lines = f.read().splitlines()
            for i, line in enumerate(lines):
                if '/32 host LOCAL' in line and i > 0:
                    prev = lines[i - 1].strip()
                    add_ip(prev.split()[-1])
        except Exception:
            pass

    probe_targets = [
        "192.168.43.1",
        "192.168.49.1",
        "192.168.137.1",
        "192.168.1.1",
        "192.168.0.1",
        "10.0.0.1",
        "172.20.10.1",
        "8.8.8.8",
    ]
    for target in probe_targets:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                add_ip(s.getsockname()[0])
        except Exception:
            pass

    try:
        _, _, ipaddrlist = socket.gethostbyname_ex(socket.gethostname())
        for ip in ipaddrlist:
            add_ip(ip)
    except Exception:
        pass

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


def generate_qr_svg(data_str):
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


# --- HTTP SERVER HANDLER ---
class SecureSPAHandler(http.server.BaseHTTPRequestHandler):
    timeout = 120

    def setup(self):
        super().setup()
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.request.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except Exception:
            pass

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        self.send_header('Pragma', 'no-cache')
        super().end_headers()

    def is_localhost(self) -> bool:
        return self.client_address[0] in ('127.0.0.1', '::1', 'localhost')

    def verify_auth_token(self, qs=None) -> bool:
        if qs is None:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        supplied = qs.get('t', [''])[0]
        return hmac.compare_digest(supplied, SERVER_TOKEN)

    def verify_host_token(self, qs=None) -> bool:
        if not self.is_localhost():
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

    def _send_html(self, html_str: str):
        body = html_str.encode('utf-8')
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _render_host_page(self):
        html = (
            load_html_template("host.html")
            .replace("__HOST_TOKEN__", HOST_TOKEN)
            .replace("__FOLDER_ICON__", SVGS["folder"])
        )
        self._send_html(html)

    def _render_receiver_page(self):
        html = (
            load_html_template("index.html")
            .replace("__TOKEN__", SERVER_TOKEN)
            .replace("__ICONS_JSON__", json.dumps(ICONS_MAP))
        )
        self._send_html(html)

    def do_GET(self):
        global ACTIVE_IP
        parsed = urllib.parse.urlparse(self.path)
        parsed_path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed_path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return

        # Auto-open Host Dashboard when p4a WebView loads http://127.0.0.1:5000/
        if parsed_path == '/' and self.is_localhost() and not qs.get('t'):
            return self._render_host_page()

        # --- HOST UI ENDPOINTS (Localhost Only) ---
        if parsed_path == '/host' or parsed_path.startswith('/api/host/'):
            if not self.verify_host_token(qs):
                return self.send_error(403)

            if parsed_path == '/host':
                return self._render_host_page()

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

        # --- RECEIVER UI ENDPOINTS (LAN Clients & Local Preview) ---
        if not self.verify_auth_token(qs):
            return self.send_error(403)

        if parsed_path == '/':
            return self._render_receiver_page()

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
                            "name": name, "path": item_rel,
                            "is_dir": True, "size": 0, "mtime": mtime,
                        })
                    elif os.path.isfile(item_full):
                        if os.path.abspath(item_full) == script_abs:
                            continue
                        try:
                            st = os.stat(item_full)
                            size, mtime = st.st_size, st.st_mtime
                        except OSError:
                            size, mtime = 0, 0
                        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
                        children.append({
                            "name": name, "path": item_rel,
                            "is_dir": False, "size": size, "mtime": mtime, "ext": ext,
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
                folder_match = bool(term_clean_path) and (
                    term_clean_path == dir_l
                    or dir_l.startswith(term_clean_path + '/')
                    or term_clean_path in dir_parts
                    or term_clean_path in dir_l
                )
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
            total, count = 0, 0
            for dirpath, _, filenames in os.walk(full):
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
                    for dirpath, _, filenames in os.walk(full):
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

        if not self.verify_auth_token(qs):
            return self.send_error(403)

        if parsed_path == '/api/upload_raw':
            file_path = None
            try:
                file_name_encoded = self.headers.get('X-File-Name', 'unknown_file.bin')
                file_name = urllib.parse.unquote(file_name_encoded)
                safe_name = os.path.basename(file_name) or "unnamed_upload.bin"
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


def main():
    global SHARED_ROOT
    SHARED_ROOT = get_default_shared_folder()
    threading.Thread(target=build_index, daemon=True).start()

    try:
        httpd = ThreadedFileServer(("0.0.0.0", PORT), SecureSPAHandler)
    except OSError as e:
        print(f"[FATAL] Port {PORT} is occupied: {e}")
        return

    # Delay Android Activity hooks slightly so p4a WebViewActivity finishes binding
    threading.Timer(1.5, init_android_environment).start()

    if not IS_ANDROID:
        import webbrowser
        host_url = f"http://127.0.0.1:{PORT}/host?ht={HOST_TOKEN}"
        print("=" * 70)
        print(" FAMILY HOME SHARE - Mobile Hotspot Edition (Host Mode)")
        print(f" > Host Dashboard UI : {host_url}")
        print(f" > Receiver LAN URL  : http://{get_best_ip()}:{PORT}/?t={SERVER_TOKEN}")
        print("=" * 70)
        try:
            webbrowser.open(host_url)
        except Exception:
            pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[System] Shutting down...")
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
