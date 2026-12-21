"""Управление компьютером: громкость (pycaw), яркость (dxva2), Bluetooth-наушники (WinAPI bthprops),
питание/блокировка, параметры Windows, разделы меню «Пуск», поиск Windows и поиск в браузере."""

import ctypes
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
from ctypes import wintypes

log = logging.getLogger("eva.pc")

# ============================ Громкость ============================

_vol_lock = threading.Lock()


def _volume():
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().EndpointVolume


def volume_get():
    """Возвращает (громкость в процентах, выключен ли звук)."""
    with _vol_lock:
        v = _volume()
        return int(round(float(v.GetMasterVolumeLevelScalar()) * 100.0)), bool(v.GetMute())


def volume_set(percent):
    """Устанавливает громкость в процентах (0–100); снимает немоту, если громкость больше нуля."""
    p = max(0.0, min(100.0, float(percent)))
    with _vol_lock:
        v = _volume()
        v.SetMasterVolumeLevelScalar(p / 100.0, None)
        if p > 0 and v.GetMute():
            v.SetMute(False, None)
    return int(round(p))


def volume_step(delta):
    """Изменяет громкость на delta процентов (может быть отрицательным). Возвращает новое значение."""
    with _vol_lock:
        v = _volume()
        cur = float(v.GetMasterVolumeLevelScalar()) * 100.0
        new = max(0.0, min(100.0, cur + float(delta)))
        v.SetMasterVolumeLevelScalar(new / 100.0, None)
        if delta > 0 and new > 0 and v.GetMute():
            v.SetMute(False, None)
    return int(round(new))


def mute_set(state):
    with _vol_lock:
        v = _volume()
        v.SetMute(bool(state), None)
        return bool(v.GetMute())


def mute_toggle():
    with _vol_lock:
        v = _volume()
        cur = bool(v.GetMute())
        v.SetMute(not cur, None)
        return not cur


# ============================ Bluetooth ============================

_BTH = None
_bth_lock = threading.Lock()


class _BLUETOOTH_FIND_RADIO_PARAMS(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD)]


class _BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("fReturnAuthenticated", wintypes.BOOL),
        ("fReturnRemembered", wintypes.BOOL),
        ("fReturnUnknown", wintypes.BOOL),
        ("fReturnConnected", wintypes.BOOL),
        ("fIssueInquiry", wintypes.BOOL),
        ("cTimeoutMultiplier", ctypes.c_ubyte),
        ("hRadio", wintypes.HANDLE),
    ]


class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [("wYear", wintypes.WORD), ("wMonth", wintypes.WORD), ("wDayOfWeek", wintypes.WORD),
                ("wDay", wintypes.WORD), ("wHour", wintypes.WORD), ("wMinute", wintypes.WORD),
                ("wSecond", wintypes.WORD), ("wMilliseconds", wintypes.WORD)]


class _BLUETOOTH_ADDRESS(ctypes.Union):
    _fields_ = [("ullLong", ctypes.c_ulonglong), ("rgBytes", ctypes.c_ubyte * 6)]


class _BLUETOOTH_DEVICE_INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("Address", _BLUETOOTH_ADDRESS),
        ("ulClassofDevice", wintypes.ULONG),
        ("fConnected", wintypes.BOOL),
        ("fRemembered", wintypes.BOOL),
        ("fAuthenticated", wintypes.BOOL),
        ("stLastSeen", _SYSTEMTIME),
        ("stLastUsed", _SYSTEMTIME),
        ("szName", wintypes.WCHAR * 248),
    ]


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


A2DP_SINK_GUID = "0000110b-0000-1000-8000-00805f9b34fb"   # AudioSink — музыка на наушники (A2DP)
HEADSET_GUID = "00001108-0000-1000-8000-00805f9b34fb"     # Headset (HSP)
HANDSFREE_GUID = "0000111e-0000-1000-8000-00805f9b34fb"   # Hands-Free (HFP)
SERVICE_GUIDS = (A2DP_SINK_GUID, HEADSET_GUID, HANDSFREE_GUID)

BLUETOOTH_SERVICE_ENABLE = 0x00000001
BLUETOOTH_SERVICE_DISABLE = 0x00000000

_HP_WORDS = ("наушник", "наушн", "headphone", "headset", "гарнитур", "airpods", "buds", "pods")


def _bth():
    global _BTH
    if _BTH is not None:
        return _BTH
    with _bth_lock:
        if _BTH is not None:
            return _BTH
        dll = ctypes.WinDLL("bthprops.cpl", use_last_error=True)
        dll.BluetoothFindFirstRadio.argtypes = [ctypes.POINTER(_BLUETOOTH_FIND_RADIO_PARAMS), ctypes.POINTER(wintypes.HANDLE)]
        dll.BluetoothFindFirstRadio.restype = wintypes.HANDLE
        dll.BluetoothFindNextRadio.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE)]
        dll.BluetoothFindNextRadio.restype = wintypes.BOOL
        dll.BluetoothFindRadioClose.argtypes = [wintypes.HANDLE]
        dll.BluetoothFindRadioClose.restype = wintypes.BOOL
        dll.BluetoothFindFirstDevice.argtypes = [ctypes.POINTER(_BLUETOOTH_DEVICE_SEARCH_PARAMS), ctypes.POINTER(_BLUETOOTH_DEVICE_INFO)]
        dll.BluetoothFindFirstDevice.restype = wintypes.HANDLE
        dll.BluetoothFindNextDevice.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BLUETOOTH_DEVICE_INFO)]
        dll.BluetoothFindNextDevice.restype = wintypes.BOOL
        dll.BluetoothFindDeviceClose.argtypes = [wintypes.HANDLE]
        dll.BluetoothFindDeviceClose.restype = wintypes.BOOL
        dll.BluetoothSetServiceState.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BLUETOOTH_DEVICE_INFO), ctypes.POINTER(_GUID), wintypes.DWORD]
        dll.BluetoothSetServiceState.restype = wintypes.DWORD
        _BTH = dll
    return _BTH


def _dev_dict(info):
    addr = ":".join("%02X" % b for b in reversed(list(info.Address.rgBytes)))
    cod = int(info.ulClassofDevice)
    major = (cod >> 8) & 0x1F
    minor = (cod >> 2) & 0x3F
    return {
        "name": (info.szName or "").strip(),
        "address": addr,
        "connected": bool(info.fConnected),
        "remembered": bool(info.fRemembered),
        "major": major,
        "minor": minor,
    }


def _search_params(hradio=None):
    sp = _BLUETOOTH_DEVICE_SEARCH_PARAMS()
    sp.dwSize = ctypes.sizeof(sp)
    sp.fReturnAuthenticated = 1
    sp.fReturnRemembered = 1
    sp.fReturnUnknown = 0
    sp.fReturnConnected = 1
    sp.fIssueInquiry = 0
    sp.cTimeoutMultiplier = 0
    sp.hRadio = hradio
    return sp


def bt_devices():
    """Список известных Windows Bluetooth-устройств (спаренные/подключённые)."""
    dll = _bth()
    out = []
    sp = _search_params(None)
    info = _BLUETOOTH_DEVICE_INFO()
    info.dwSize = ctypes.sizeof(info)
    h = dll.BluetoothFindFirstDevice(ctypes.byref(sp), ctypes.byref(info))
    if not h:
        return out
    try:
        while True:
            out.append(_dev_dict(info))
            info = _BLUETOOTH_DEVICE_INFO()
            info.dwSize = ctypes.sizeof(info)
            if not dll.BluetoothFindNextDevice(h, ctypes.byref(info)):
                break
    finally:
        dll.BluetoothFindDeviceClose(h)
    return out


def _is_headphones(dev):
    name = (dev.get("name") or "").lower()
    if any(w in name for w in _HP_WORDS):
        return True
    # класс устройства Bluetooth: major 4 = Audio/Video, minor 1 = гарнитура, 6 = наушники
    return dev.get("major") == 4 and dev.get("minor") in (1, 6)


def _pick_headphones(devices, hint=""):
    hint = (hint or "").strip().lower()
    if hint:
        for d in devices:
            if hint in (d.get("name") or "").lower() or hint == (d.get("address") or "").lower():
                return d
    hp = [d for d in devices if _is_headphones(d)]
    if hp:
        conn = [d for d in hp if d.get("connected")]
        return (conn or hp)[0]
    return None


def bt_set_services(address, enable):
    """Включает/выключает сервисы A2DP/Headset/Hands-Free устройства по адресу. Возвращает (ok, err)."""
    dll = _bth()
    target = (address or "").upper().replace("-", ":")
    params = _BLUETOOTH_FIND_RADIO_PARAMS()
    params.dwSize = ctypes.sizeof(params)
    hradio = wintypes.HANDLE()
    hfind = dll.BluetoothFindFirstRadio(ctypes.byref(params), ctypes.byref(hradio))
    if not hfind:
        return False, "Bluetooth-адаптер не найден"
    found = False
    rcs = []
    try:
        sp = _search_params(hradio)
        info = _BLUETOOTH_DEVICE_INFO()
        info.dwSize = ctypes.sizeof(info)
        h = dll.BluetoothFindFirstDevice(ctypes.byref(sp), ctypes.byref(info))
        if h:
            try:
                while True:
                    addr = ":".join("%02X" % b for b in reversed(list(info.Address.rgBytes)))
                    if addr.upper() == target:
                        found = True
                        flags = BLUETOOTH_SERVICE_ENABLE if enable else BLUETOOTH_SERVICE_DISABLE
                        for svc in SERVICE_GUIDS:
                            g = _guid(svc)
                            rc = dll.BluetoothSetServiceState(hradio, ctypes.byref(info), ctypes.byref(g), flags)
                            rcs.append(int(rc))
                        break
                    info = _BLUETOOTH_DEVICE_INFO()
                    info.dwSize = ctypes.sizeof(info)
                    if not dll.BluetoothFindNextDevice(h, ctypes.byref(info)):
                        break
            finally:
                dll.BluetoothFindDeviceClose(h)
    finally:
        try:
            dll.BluetoothFindRadioClose(hfind)
        except Exception:
            pass
        try:
            if hradio.value:
                ctypes.windll.kernel32.CloseHandle(hradio.value)
        except Exception:
            pass
    if not found:
        return False, "устройство не найдено среди спаренных"
    if any(rc == 0 for rc in rcs):
        log.info("Bluetooth: сервисы %s для %s -> %s", "включены" if enable else "выключены", target, rcs)
        return True, None
    err = rcs[0] if rcs else "?"
    log.warning("Bluetooth: BluetoothSetServiceState %s для %s вернул %s", "ENABLE" if enable else "DISABLE", target, rcs)
    return False, "код ошибки %s" % err


def _no_paired_message():
    return ("Спаренных Bluetooth-наушников не видно. Сначала подключите наушники через параметры Windows: "
            "«Bluetooth и другие устройства» → «Добавить устройство» (или «Подключить»).")


def bluetooth_connect(hint=""):
    """Подключает спаренные Bluetooth-наушники (A2DP/Headset). Возвращает (ok, сообщение)."""
    devices = bt_devices()
    if not devices:
        return False, _no_paired_message()
    hp = _pick_headphones(devices, hint)
    if hp is None:
        names = ", ".join(d["name"] for d in devices if d.get("name")) or "нет"
        return False, "Спаренные Bluetooth-наушники не найдены. Известные Bluetooth-устройства: %s." % names
    if hp.get("connected"):
        return True, "Bluetooth-наушники «%s» уже подключены." % hp["name"]
    ok, err = bt_set_services(hp["address"], True)
    if not ok:
        return False, "Не получилось подключить наушники «%s» (%s)." % (hp["name"], err or "ошибка")
    for _ in range(8):
        time.sleep(0.5)
        cur = [d for d in bt_devices() if d.get("address") == hp.get("address")]
        if cur and cur[0].get("connected"):
            return True, "Bluetooth-наушники «%s» подключены." % hp["name"]
    return True, "Подключаю Bluetooth-наушники «%s»." % hp["name"]


def bluetooth_disconnect(hint=""):
    """Отключает Bluetooth-наушники. Возвращает (ok, сообщение)."""
    devices = bt_devices()
    if not devices:
        return False, _no_paired_message()
    hp = _pick_headphones(devices, hint)
    if hp is None:
        names = ", ".join(d["name"] for d in devices if d.get("name")) or "нет"
        return False, "Спаренные Bluetooth-наушники не найдены. Известные Bluetooth-устройства: %s." % names
    if not hp.get("connected"):
        bt_set_services(hp["address"], False)
        return True, "Bluetooth-наушники «%s» и так не подключены." % hp["name"]
    ok, err = bt_set_services(hp["address"], False)
    if not ok:
        return False, "Не получилось отключить наушники «%s» (%s)." % (hp["name"], err or "ошибка")
    time.sleep(1.0)
    cur = [d for d in bt_devices() if d.get("address") == hp.get("address")]
    if cur and cur[0].get("connected"):
        return True, "Отключаю Bluetooth-наушники «%s»." % hp["name"]
    return True, "Bluetooth-наушники «%s» отключены." % hp["name"]


# ============================ Яркость (DDC/CI через dxva2) ============================

class _PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [("hPhysicalMonitor", wintypes.HANDLE), ("szPhysicalMonitorDescription", wintypes.WCHAR * 128)]


def _brightness_op(fn):
    user32 = ctypes.WinDLL("user32")
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    dx = ctypes.WinDLL("dxva2")
    dx.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    dx.GetNumberOfPhysicalMonitorsFromHMONITOR.restype = wintypes.BOOL
    dx.GetPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_PHYSICAL_MONITOR)]
    dx.GetPhysicalMonitorsFromHMONITOR.restype = wintypes.BOOL
    dx.GetMonitorBrightness.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    dx.GetMonitorBrightness.restype = wintypes.BOOL
    dx.SetMonitorBrightness.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    dx.SetMonitorBrightness.restype = wintypes.BOOL
    dx.DestroyPhysicalMonitors.argtypes = [wintypes.DWORD, ctypes.POINTER(_PHYSICAL_MONITOR)]
    dx.DestroyPhysicalMonitors.restype = wintypes.BOOL
    hmon = user32.MonitorFromWindow(user32.GetDesktopWindow(), 1)  # MONITOR_DEFAULTTOPRIMARY
    if not hmon:
        raise RuntimeError("монитор не найден")
    count = wintypes.DWORD(0)
    if not dx.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or count.value < 1:
        raise RuntimeError("физический монитор не найден")
    arr = (_PHYSICAL_MONITOR * count.value)()
    if not dx.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
        raise RuntimeError("не удалось получить монитор")
    try:
        return fn(dx, arr[0].hPhysicalMonitor)
    finally:
        dx.DestroyPhysicalMonitors(count.value, arr)


def _brightness_retry(op, attempts=3, pause=0.25):
    """DDC/CI иногда отвечает не с первого раза (монитор «просыпается») — повторяем с паузой."""
    last = None
    for i in range(attempts):
        try:
            return op()
        except RuntimeError as exc:
            last = exc
            time.sleep(pause)
    raise last


def _brightness_get_once():
    def op():
        def inner(dx, h):
            mn, cur, mx = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
            if not dx.GetMonitorBrightness(h, ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                raise RuntimeError("монитор не поддерживает регулировку яркости (DDC/CI)")
            return int(round(cur.value * 100.0 / max(1, mx.value)))
        return _brightness_op(inner)
    return _brightness_retry(op)


def brightness_get():
    """Текущая яркость монитора в процентах (0–100)."""
    return _brightness_get_once()


def brightness_set(percent):
    p = max(0.0, min(100.0, float(percent)))

    def op():
        def inner(dx, h):
            mn, cur, mx = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
            if not dx.GetMonitorBrightness(h, ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                raise RuntimeError("монитор не поддерживает регулировку яркости (DDC/CI)")
            val = mn.value + (mx.value - mn.value) * p / 100.0
            if not dx.SetMonitorBrightness(h, int(round(val))):
                raise RuntimeError("не удалось установить яркость (DDC/CI)")
            return int(round(p))
        return _brightness_op(inner)
    return _brightness_retry(op)


def brightness_step(delta):
    cur = _brightness_get_once()
    new = max(0.0, min(100.0, cur + float(delta)))
    brightness_set(new)
    return int(round(new))


# ============================ Питание и блокировка ============================

def lock_workstation():
    ok = bool(ctypes.windll.user32.LockWorkStation())
    return ok


def sleep_pc():
    ctypes.windll.powrprof.SetSuspendState(0, 1, 0)  # hibernate=0, force=1, disable_wake=0
    return True


def restart_pc():
    subprocess.Popen(["shutdown", "/r", "/t", "0"])
    return True


def shutdown_pc():
    subprocess.Popen(["shutdown", "/s", "/t", "0"])
    return True


# ============================ Параметры Windows и разделы «Пуск» ============================

SETTINGS_PAGES = {
    "display": ("ms-settings:display", "Экран"),
    "sound": ("ms-settings:sound", "Звук"),
    "bluetooth": ("ms-settings:bluetooth", "Bluetooth и другие устройства"),
    "wifi": ("ms-settings:network-wifi", "Wi-Fi"),
    "network": ("ms-settings:network", "Сеть и Интернет"),
    "apps": ("ms-settings:appsfeatures", "Приложения"),
    "update": ("ms-settings:windowsupdate", "Центр обновления Windows"),
    "power": ("ms-settings:powersleep", "Питание и спящий режим"),
    "personalization": ("ms-settings:personalization", "Персонализация"),
    "privacy": ("ms-settings:privacy", "Конфиденциальность"),
    "time": ("ms-settings:dateandtime", "Дата и время"),
    "language": ("ms-settings:regionlanguage", "Язык и регион"),
    "mouse": ("ms-settings:mousetouchpad", "Мышь"),
    "keyboard": ("ms-settings:typing", "Ввод"),
    "storage": ("ms-settings:storagesense", "Хранилище"),
    "about": ("ms-settings:about", "О системе"),
    "camera": ("ms-settings:camera", "Камера"),
    "notifications": ("ms-settings:notifications", "Уведомления"),
    "defaultapps": ("ms-settings:defaultapps", "Приложения по умолчанию"),
    "startup": ("ms-settings:startupapps", "Автозагрузка"),
    "security": ("ms-settings:windowsdefender", "Безопасность Windows"),
    "accounts": ("ms-settings:yourinfo", "Учётные записи"),
    "taskbar": ("ms-settings:taskbar", "Панель задач"),
    "control": ("control", "Панель управления"),
}

START_SECTIONS = {
    "programs": ("shell:AppsFolder", "Все программы"),
    "documents": ("shell:Personal", "Документы"),
    "downloads": ("shell:Downloads", "Загрузки"),
    "pictures": ("shell:My Pictures", "Изображения"),
    "music": ("shell:My Music", "Музыка"),
    "videos": ("shell:My Video", "Видео"),
    "desktop": ("shell:Desktop", "Рабочий стол"),
    "computer": ("shell:MyComputerFolder", "Этот компьютер"),
    "recycle": ("shell:RecycleBinFolder", "Корзина"),
    "control": ("shell:ControlPanelFolder", "Панель управления"),
    "settings": ("ms-settings:", "Параметры"),
    "network": ("shell:NetworkPlacesFolder", "Сеть"),
    "run": ("shell:Run", "Выполнить"),
    "startup": ("shell:Startup", "Автозагрузка"),
    "recent": ("shell:Recent", "Недавние документы"),
    "fonts": ("shell:Fonts", "Шрифты"),
    "user": ("shell:UsersFilesFolder", "Папка пользователя"),
}


def _open_target(target):
    """ms-settings: и control — через ShellExecute (открывает нужную страницу), папки — через explorer."""
    if target.startswith("ms-settings:") or target == "control":
        os.startfile(target)
    else:
        subprocess.Popen(["explorer.exe", target])
    return True


def open_settings(page=""):
    """Открывает страницу параметров Windows по ключу (или главную). Возвращает заголовок страницы."""
    uri, title = SETTINGS_PAGES.get(page or "", ("ms-settings:", "Параметры"))
    _open_target(uri)
    return title


def open_start_section(key):
    target, title = START_SECTIONS[key]
    _open_target(target)
    return title


def open_start_menu():
    """Открывает меню «Пуск» (нажатие клавиши Windows)."""
    user32 = ctypes.windll.user32
    VK_LWIN = 0x5B
    user32.keybd_event(VK_LWIN, 0, 0, 0)
    user32.keybd_event(VK_LWIN, 0, 2, 0)
    return True


_VK = {
    "win": 0x5B, "windows": 0x5B, "cmd": 0x5B, "пуск": 0x5B,
    "ctrl": 0x11, "control": 0x11, "контрол": 0x11, "контроль": 0x11,
    "alt": 0x12, "меню": 0x12, "shift": 0x10, "шифт": 0x10,
    "enter": 0x0D, "return": 0x0D, "энтер": 0x0D, "ввод": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "эскейп": 0x1B, "эск": 0x1B,
    "tab": 0x09, "таб": 0x09, "пробел": 0x20, "space": 0x20,
    "backspace": 0x08, "бэкспейс": 0x08, "delete": 0x2E, "del": 0x2E, "удал": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23, "домой": 0x24, "конец": 0x23,
    "pgup": 0x21, "pageup": 0x21, "pgdn": 0x22, "pagedown": 0x22,
    "up": 0x26, "вверх": 0x26, "down": 0x28, "вниз": 0x28,
    "left": 0x25, "влево": 0x25, "right": 0x27, "вправо": 0x27,
    "printscreen": 0x2C, "prtsc": 0x2C, "скриншот": 0x2C,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "pause": 0x13, "пауза": 0x13, "apps": 0x5D, "контекст": 0x5D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}
_KEY_NAMES_RU = {
    "win": "Windows", "cmd": "Windows", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift",
    "enter": "Enter", "esc": "Esc", "tab": "Tab", "space": "Пробел", "backspace": "Backspace",
    "delete": "Delete", "ins": "Insert", "home": "Home", "end": "End", "pgup": "PageUp",
    "pgdn": "PageDown", "up": "Вверх", "down": "Вниз", "left": "Влево", "right": "Вправо",
    "prtsc": "PrintScreen", "apps": "Контекстное меню", "pause": "Pause",
}


def key_combo(spec):
    """Нажимает сочетание клавиш по описанию: «win», «Win+R», «Ctrl+C», «Alt+F4», «Ctrl+Shift+N». Возвращает название для ответа."""
    raw = str(spec or "").strip()
    alias = _KEY_NAMES_RU.get(raw.lower(), raw)
    parts = [p.strip().lower().replace("пробел", "space") for p in re.split(r"\s*\+\s*", raw) if p.strip()]
    if not parts:
        raise ValueError("не указана клавиша")
    vks = []
    names = []
    for p in parts:
        pru = p.replace("ё", "е")
        if pru in _VK:
            vks.append(_VK[pru])
            names.append(_KEY_NAMES_RU.get(pru, p.capitalize()))
        elif pru in _KEY_NAMES_RU.values():
            k = [kk for kk, vv in _KEY_NAMES_RU.items() if vv.lower() == pru][0]
            vks.append(_VK[k])
            names.append(_KEY_NAMES_RU[k])
        elif len(p) == 1 and (p.isalpha() or p.isdigit()):
            ch = p.upper()
            vks.append(ord(ch))
            names.append(ch)
        else:
            raise ValueError("неизвестная клавиша: %s" % p)
    user32 = ctypes.windll.user32
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.03)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, 2, 0)
        time.sleep(0.03)
    return "+".join(names)


def open_url(url):
    """Открывает сайт в браузере по умолчанию (ShellExecute)."""
    u = str(url or "").strip()
    if not u:
        raise ValueError("не указан адрес сайта")
    if not re.match(r"^[a-zа-я]+://", u, re.I):
        u = "https://" + u
    os.startfile(u)
    return u


def open_program(path):
    """Открывает программу, файл или папку: путь → os.startfile; «shell:…»/«ms-settings:…» → ShellExecute; иначе — из «Пуск» (Start-Process)."""
    p = str(path or "").strip().strip('"')
    if not p:
        raise ValueError("не указана программа или файл")
    low = p.lower()
    if low.startswith(("ms-settings:", "shell:")):
        _open_target(p)
        return p
    if os.path.exists(p):
        os.startfile(p)
        return p
    exe = p.lower()
    if not exe.endswith((".exe", ".bat", ".cmd")):
        exe = p + ".exe"
    for base in (os.environ.get("SystemRoot", r"C:\Windows"), os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        if base and os.path.exists(os.path.join(base, "System32", exe)):
            subprocess.Popen(["cmd", "/c", "start", "", os.path.join(base, "System32", exe)])
            return p
    try:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Start-Process '%s'" % p.replace("'", "''")])
    except Exception:
        os.startfile(p)
    return p


def _paste_text(text):
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
    except Exception:
        log.warning("Не удалось положить текст в буфер обмена", exc_info=True)
        return False
    user32 = ctypes.windll.user32
    VK_CONTROL, VK_V = 0x11, 0x56
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 2, 0)
    user32.keybd_event(VK_CONTROL, 0, 2, 0)
    return True


def open_windows_search(query=""):
    """Открывает поиск Windows (Пуск → поиск); если задан запрос — вставляет его текст."""
    open_start_menu()
    time.sleep(0.6)
    if query:
        _paste_text(query)
        time.sleep(0.3)
    return True


SEARCH_URLS = {
    "yandex": "https://yandex.ru/search/?text=",
    "google": "https://www.google.com/search?q=",
    "youtube": "https://www.youtube.com/results?search_query=",
    "ddg": "https://duckduckgo.com/?q=",
}


def open_browser_search(query, engine="yandex"):
    """Открывает поисковый запрос в браузере по умолчанию. Возвращает URL."""
    q = urllib.parse.quote_plus((query or "").strip())
    base = SEARCH_URLS.get((engine or "yandex").lower(), SEARCH_URLS["yandex"])
    url = base + q
    os.startfile(url)
    return url


# ============================ Окна, программы, панель задач ============================

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_U32 = None
_WM_CLOSE = 0x0010
_SW_MAXIMIZE = 3
_SW_MINIMIZE = 6
_SW_RESTORE = 9
_BROWSER_PROCS = ("chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "browser.exe", "yandex.exe", "vivaldi.exe", "brave.exe")


def _u32():
    global _U32
    if _U32 is not None:
        return _U32
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    u.EnumWindows.restype = wintypes.BOOL
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindowVisible.restype = wintypes.BOOL
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetClassNameW.restype = ctypes.c_int
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.PostMessageW.restype = wintypes.BOOL
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.ShowWindow.restype = wintypes.BOOL
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    u.GetForegroundWindow.restype = wintypes.HWND
    u.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    u.keybd_event.restype = None
    _U32 = u
    return _U32


def _win_info(hwnd):
    u = _u32()
    n = u.GetWindowTextLengthW(hwnd)
    tbuf = ctypes.create_unicode_buffer(max(0, n) + 2)
    u.GetWindowTextW(hwnd, tbuf, len(tbuf))
    cbuf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, cbuf, 256)
    pid = wintypes.DWORD(0)
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {"hwnd": hwnd, "title": tbuf.value.strip(), "class": cbuf.value, "pid": int(pid.value)}


def _protected(title):
    low = (title or "").lower()
    return ("мультитул" in low) or ("multitool" in low)


def list_windows():
    """Видимые окна верхнего уровня с непустым заголовком."""
    u = _u32()
    out = []

    def cb(hwnd, lparam):
        try:
            if u.IsWindowVisible(hwnd):
                info = _win_info(hwnd)
                if info["title"] and info["class"] not in ("Progman", "WorkerW", "Shell_TrayWnd"):
                    out.append(info)
        except Exception:
            pass
        return True

    u.EnumWindows(_WNDENUMPROC(cb), 0)
    return out


def foreground_window():
    u = _u32()
    h = u.GetForegroundWindow()
    if not h:
        return None
    info = _win_info(h)
    return info if info.get("title") else None


def enum_visible_windows():
    """Все видимые окна верхнего уровня с заголовком: [{"hwnd", "title", "pid", "class", "fg"}] (fg — активное окно)."""
    u = _u32()
    out = []
    hwnds = []

    def cb(hwnd, lparam):
        try:
            if u.IsWindowVisible(hwnd):
                info = _win_info(hwnd)
                if info.get("title"):
                    hwnds.append(info)
        except Exception:
            pass
        return True

    u.EnumWindows(_WNDENUMPROC(cb), 0)
    fg = u.GetForegroundWindow()
    for info in hwnds:
        info["fg"] = (info.get("hwnd") == fg)
        out.append(info)
    return out


def close_foreground_window():
    """Закрывает активное окно (WM_CLOSE). Возвращает (ok, заголовок|причина)."""
    info = foreground_window()
    if not info:
        return False, "активное окно не найдено"
    if _protected(info.get("title", "")):
        return False, "это окно MultiTool — не буду его закрывать"
    _u32().PostMessageW(info["hwnd"], _WM_CLOSE, 0, 0)
    return True, info["title"]


def _proc_name(pid):
    if not pid:
        return ""
    try:
        import psutil
        return (psutil.Process(pid).name() or "").lower()
    except Exception:
        return ""


def _match_windows(query):
    q = (query or "").strip().lower().replace("ё", "е")
    q = re.sub(r"^(?:окно|окна|программу|приложение|папку)\s+", "", q).strip()
    if not q:
        return []
    if q in ("настройки", "настройки windows"):
        q = "параметры"
    proc_targets = set()
    if "браузер" in q:
        proc_targets |= set(_BROWSER_PROCS)
    if "хром" in q or "chrome" in q:
        proc_targets.add("chrome.exe")
    if "блокнот" in q:
        proc_targets.add("notepad.exe")
    if "телеграм" in q:
        proc_targets.add("telegram.exe")
    if "диспетчер задач" in q:
        proc_targets.add("taskmgr.exe")
    explorer_mode = "проводник" in q
    out = []
    cache = {}
    for w in list_windows():
        if _protected(w.get("title", "")):
            continue
        tl = (w.get("title") or "").lower()
        if q in tl:
            out.append(w)
            continue
        if explorer_mode and w.get("class") in ("CabinetWClass", "ExploreWClass"):
            out.append(w)
            continue
        if proc_targets:
            pn = cache.get(w["pid"])
            if pn is None:
                pn = _proc_name(w["pid"])
                cache[w["pid"]] = pn
            if pn in proc_targets:
                out.append(w)
    return out


def close_windows(query):
    """Закрывает подходящие окна (по названию/программе). Возвращает список закрытых заголовков."""
    titles = []
    for w in _match_windows(query):
        _u32().PostMessageW(w["hwnd"], _WM_CLOSE, 0, 0)
        titles.append(w["title"])
    return titles


def activate_window(query):
    wins = _match_windows(query)
    if not wins:
        return ""
    w = wins[0]
    u = _u32()
    u.ShowWindow(w["hwnd"], _SW_RESTORE)
    u.SetForegroundWindow(w["hwnd"])
    return w["title"]


def minimize_foreground():
    u = _u32()
    info = foreground_window()
    if not info:
        return ""
    u.ShowWindow(info["hwnd"], _SW_MINIMIZE)
    return info["title"]


def maximize_foreground():
    u = _u32()
    info = foreground_window()
    if not info:
        return ""
    u.ShowWindow(info["hwnd"], _SW_MAXIMIZE)
    return info["title"]


def show_desktop():
    """Свернуть все окна (Win+D)."""
    u = _u32()
    u.keybd_event(0x5B, 0, 0, 0)
    u.keybd_event(0x44, 0, 0, 0)
    u.keybd_event(0x44, 0, 2, 0)
    u.keybd_event(0x5B, 0, 2, 0)
    return True


def open_task_manager():
    subprocess.Popen(["taskmgr.exe"])
    return True


def open_device_manager():
    subprocess.Popen(["mmc.exe", "devmgmt.msc"])
    return True


def _restart_explorer():
    try:
        subprocess.run(["taskkill", "/F", "/IM", "explorer.exe"], capture_output=True, timeout=10)
        time.sleep(1.0)
        subprocess.Popen(["explorer.exe"])
        time.sleep(1.5)
        return True
    except Exception:
        log.exception("Не удалось перезапустить проводник")
        return False


def _ensure_volume_shortcut():
    """Создаёт ярлык «Регулятор громкости» (SndVol.exe) в меню «Пуск»."""
    lnk = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "Регулятор громкости.lnk")
    target = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "SndVol.exe")
    try:
        if not os.path.exists(lnk) and os.path.exists(target):
            ps = ("$ws = New-Object -ComObject WScript.Shell; $sc = $ws.CreateShortcut('%s'); "
                  "$sc.TargetPath = '%s'; $sc.Description = 'Регулятор громкости'; $sc.Save()" % (
                      lnk.replace("'", "''"), target.replace("'", "''")))
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=20)
    except Exception:
        log.exception("Не удалось создать ярлык регулятора громкости")
    return lnk if os.path.exists(lnk) else ""


def _tray_show_all(enable=True):
    """Показывать все значки в области уведомлений (0) или скрывать лишние (1)."""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer", 0, winreg.KEY_SET_VALUE)
        winreg.SetValueEx(key, "EnableAutoTray", 0, winreg.REG_DWORD, 0 if enable else 1)
        winreg.CloseKey(key)
        return True
    except Exception:
        log.exception("Не удалось изменить показ значков трея")
        return False


def add_volume_icon_to_taskbar():
    """Добавляет иконку регулятора громкости на панель задач: включает показ всех значков трея
    (включая громкость) и создаёт ярлык «Регулятор громкости» в меню «Пуск»."""
    try:
        # убираем возможный лишний ярлык из папки закреплённых (Windows его не зарегистрировала)
        orphan = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Internet Explorer", "Quick Launch", "User Pinned", "TaskBar", "Регулятор громкости.lnk")
        if os.path.exists(orphan):
            os.remove(orphan)
    except Exception:
        pass
    lnk = _ensure_volume_shortcut()
    before = None
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer", 0, winreg.KEY_READ)
        before, _ = winreg.QueryValueEx(k, "EnableAutoTray")
        winreg.CloseKey(k)
    except Exception:
        before = None
    ok = _tray_show_all(True)
    if not ok:
        return False, "Не получилось включить показ значка громкости на панели задач."
    if before != 0:
        _restart_explorer()
    msg = "Готово: значок громкости теперь виден на панели задач (в области уведомлений)."
    if lnk:
        msg += " Ярлык «Регулятор громкости» добавлен в меню «Пуск»."
    return True, msg
