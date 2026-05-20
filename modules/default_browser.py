"""
AAF - Detección UNIVERSAL del navegador por defecto del sistema.

A diferencia de la versión vieja, esta NO depende de un catálogo cerrado.
Lee directamente del SO el ejecutable real del navegador por defecto:

  - Windows: HKCU\\...\\UserChoice -> ProgId -> HKCR\\<ProgId>\\shell\\open\\command -> exe
  - macOS:   LaunchServices -> bundle id -> mdfind -> .app path -> exe
  - Linux:   xdg-settings -> .desktop file -> parsear Exec= -> exe

El catálogo EXE_CATALOG solo se usa para ENRIQUECER el resultado (nombre
bonito, user-data-dir típico). Si el navegador NO está en el catálogo, igual
se devuelve lo que el SO dice. NUNCA cae a Chrome arbitrariamente.
"""
import logging
import os
import platform
import re
import shutil
import subprocess
import time

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────
# Catálogo de enriquecimiento (sólo nombres bonitos + user-data-dir típico).
# El detector NO depende de esta tabla; sólo la usa para agregar info.
# ──────────────────────────────────────────────────────────────────────────
EXE_CATALOG = {
    # Windows
    "chrome.exe":  {"name": "Google Chrome", "chromium": True,
                    "udd": r"%LOCALAPPDATA%\Google\Chrome\User Data"},
    "msedge.exe":  {"name": "Microsoft Edge", "chromium": True,
                    "udd": r"%LOCALAPPDATA%\Microsoft\Edge\User Data"},
    "brave.exe":   {"name": "Brave", "chromium": True,
                    "udd": r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data"},
    "opera.exe":   {"name": "Opera", "chromium": True,
                    "udd": r"%APPDATA%\Opera Software\Opera Stable"},
    "vivaldi.exe": {"name": "Vivaldi", "chromium": True,
                    "udd": r"%LOCALAPPDATA%\Vivaldi\User Data"},
    "arc.exe":     {"name": "Arc", "chromium": True,
                    "udd": r"%LOCALAPPDATA%\Arc\User Data"},
    "chromium.exe":{"name": "Chromium", "chromium": True,
                    "udd": r"%LOCALAPPDATA%\Chromium\User Data"},
    "firefox.exe": {"name": "Firefox", "chromium": False},
    "iexplore.exe":{"name": "Internet Explorer", "chromium": False},

    # macOS / Linux
    "google chrome":  {"name": "Google Chrome", "chromium": True,
                       "udd": "~/Library/Application Support/Google/Chrome"},
    "microsoft edge": {"name": "Microsoft Edge", "chromium": True,
                       "udd": "~/Library/Application Support/Microsoft Edge"},
    "brave browser":  {"name": "Brave", "chromium": True,
                       "udd": "~/Library/Application Support/BraveSoftware/Brave-Browser"},
    "opera":          {"name": "Opera", "chromium": True,
                       "udd_mac": "~/Library/Application Support/com.operasoftware.Opera",
                       "udd_linux": "~/.config/opera"},
    "vivaldi":        {"name": "Vivaldi", "chromium": True,
                       "udd_mac": "~/Library/Application Support/Vivaldi",
                       "udd_linux": "~/.config/vivaldi"},
    "arc":            {"name": "Arc", "chromium": True,
                       "udd": "~/Library/Application Support/Arc/User Data"},
    "google-chrome":  {"name": "Google Chrome", "chromium": True,
                       "udd_linux": "~/.config/google-chrome"},
    "google-chrome-stable": {"name": "Google Chrome", "chromium": True,
                             "udd_linux": "~/.config/google-chrome"},
    "microsoft-edge": {"name": "Microsoft Edge", "chromium": True,
                       "udd_linux": "~/.config/microsoft-edge"},
    "microsoft-edge-stable": {"name": "Microsoft Edge", "chromium": True,
                              "udd_linux": "~/.config/microsoft-edge"},
    "brave-browser":  {"name": "Brave", "chromium": True,
                       "udd_linux": "~/.config/BraveSoftware/Brave-Browser"},
    "brave":          {"name": "Brave", "chromium": True,
                       "udd_linux": "~/.config/BraveSoftware/Brave-Browser"},
    "firefox":        {"name": "Firefox", "chromium": False},
    "safari":         {"name": "Safari", "chromium": False},
}


def get_os() -> str:
    s = platform.system()
    if s == "Darwin": return "mac"
    if s == "Windows": return "win"
    return "linux"


# ══════════════════════════════════════════════════════════════════════════
# DETECCIÓN
# ══════════════════════════════════════════════════════════════════════════

def detect_default_browser() -> dict:
    """Detecta el navegador por defecto leyendo la fuente real del SO."""
    os_name = get_os()
    try:
        if os_name == "win":
            raw = _read_windows()
        elif os_name == "mac":
            raw = _read_mac()
        else:
            raw = _read_linux()
    except Exception as e:
        logger.error(f"Detector falló: {e}", exc_info=True)
        return {"success": False, "error": str(e), "raw": {}, "debug": []}

    if raw.get("error") and not raw.get("exe"):
        return {"success": False, "error": raw["error"], "raw": raw,
                "debug": raw.get("debug", [])}
    return _enrich(raw, os_name)


def _enrich(raw: dict, os_name: str) -> dict:
    exe = raw.get("exe", "")
    if not exe:
        return {"success": False, "error": "No pude resolver el ejecutable",
                "raw": raw, "debug": raw.get("debug", [])}

    exe_base = os.path.basename(exe).lower()
    cat_key = exe_base
    if cat_key not in EXE_CATALOG and raw.get("bundle_name"):
        bn = raw["bundle_name"].lower()
        if bn in EXE_CATALOG:
            cat_key = bn
    cat = EXE_CATALOG.get(cat_key, {})

    udd = cat.get("udd") or cat.get(f"udd_{os_name}") or ""
    udd_expanded = os.path.expandvars(os.path.expanduser(udd)) if udd else ""

    name = cat.get("name") or raw.get("bundle_name") or exe_base.replace(".exe", "").title()
    chromium = bool(cat.get("chromium", False))

    return {
        "success": True,
        "exe": exe,
        "exe_exists": os.path.exists(exe),
        "name": name,
        "chromium_based": chromium,
        "user_data_dir": udd_expanded,
        "process_name": os.path.basename(exe),
        "raw": raw,
        "debug": raw.get("debug", []),
    }


# ── Windows ───────────────────────────────────────────────────────────────

def _read_windows() -> dict:
    import winreg
    debug = []
    progid = None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        ) as k:
            progid, _ = winreg.QueryValueEx(k, "ProgId")
        debug.append(f"HKCU UserChoice ProgId: {progid}")
    except FileNotFoundError:
        return {"error": "No pude leer HKCU UserChoice/ProgId", "debug": debug}

    cmd_template = None
    attempts = [
        ("HKCR", winreg.HKEY_CLASSES_ROOT,
         fr"{progid}\shell\open\command"),
        ("HKCU\\Software\\Classes", winreg.HKEY_CURRENT_USER,
         fr"Software\Classes\{progid}\shell\open\command"),
    ]
    for label, hive, path in attempts:
        try:
            with winreg.OpenKey(hive, path) as k:
                cmd_template, _ = winreg.QueryValueEx(k, None)
            debug.append(f"{label}\\{path}: {cmd_template}")
            break
        except FileNotFoundError:
            debug.append(f"{label}\\{path}: no existe")

    if not cmd_template:
        return {"error": f"No encontré 'open' command para ProgId {progid}",
                "progid": progid, "debug": debug}

    exe = _extract_exe(cmd_template)
    exe = os.path.expandvars(exe)
    debug.append(f"Ejecutable extraído: {exe}")
    return {"progid": progid, "command": cmd_template, "exe": exe, "debug": debug}


def _extract_exe(cmd_template: str) -> str:
    m = re.match(r'^\s*"([^"]+)"', cmd_template)
    if m:
        return m.group(1)
    return cmd_template.split()[0].strip('"')


# ── macOS ─────────────────────────────────────────────────────────────────

def _read_mac() -> dict:
    debug = []
    try:
        out = subprocess.run(
            ["defaults", "read",
             "com.apple.LaunchServices/com.apple.launchservices.secure"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception as e:
        return {"error": f"defaults read falló: {e}", "debug": debug}

    bundle_id = ""
    for block in re.findall(r"\{([^}]+)\}", out, flags=re.S):
        scheme = re.search(r'LSHandlerURLScheme\s*=\s*"?(\w+)"?;', block)
        if scheme and scheme.group(1) == "http":
            m = re.search(r'LSHandlerRoleAll\s*=\s*"([^"]+)"', block)
            if m:
                bundle_id = m.group(1).lower()
                break
    debug.append(f"Bundle id default http: {bundle_id or 'no encontrado'}")
    if not bundle_id:
        return {"error": "No encontré default browser en LaunchServices",
                "debug": debug}

    app_path = ""
    try:
        out2 = subprocess.run(
            ["mdfind", f"kMDItemCFBundleIdentifier == '{bundle_id}'"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        lines = [l for l in out2.split("\n") if l.strip()]
        if lines:
            app_path = lines[0]
        debug.append(f"mdfind app path: {app_path or 'no encontrado'}")
    except Exception as e:
        debug.append(f"mdfind falló: {e}")

    exe, bundle_name = "", ""
    if app_path:
        bundle_name = os.path.basename(app_path).replace(".app", "")
        macos_dir = os.path.join(app_path, "Contents", "MacOS")
        if os.path.isdir(macos_dir):
            for fn in os.listdir(macos_dir):
                full = os.path.join(macos_dir, fn)
                if os.path.isfile(full) and os.access(full, os.X_OK):
                    exe = full
                    break
    return {"bundle_id": bundle_id, "app_path": app_path,
            "bundle_name": bundle_name, "exe": exe, "debug": debug}


# ── Linux ─────────────────────────────────────────────────────────────────

def _read_linux() -> dict:
    debug = []
    try:
        desktop_file = subprocess.run(
            ["xdg-settings", "get", "default-web-browser"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip()
    except Exception as e:
        return {"error": f"xdg-settings falló: {e}", "debug": debug}
    debug.append(f".desktop file: {desktop_file}")
    if not desktop_file:
        return {"error": "xdg-settings no devolvió nada", "debug": debug}

    candidates = [
        os.path.expanduser(f"~/.local/share/applications/{desktop_file}"),
        f"/usr/share/applications/{desktop_file}",
        f"/usr/local/share/applications/{desktop_file}",
        f"/var/lib/flatpak/exports/share/applications/{desktop_file}",
        os.path.expanduser(f"~/.local/share/flatpak/exports/share/applications/{desktop_file}"),
    ]
    desktop_path = ""
    for p in candidates:
        if os.path.exists(p):
            desktop_path = p
            break
    debug.append(f".desktop path: {desktop_path or 'no encontrado'}")
    if not desktop_path:
        return {"desktop_file": desktop_file,
                "error": "No encontré el .desktop", "debug": debug}

    exec_line, name = "", ""
    try:
        with open(desktop_path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line.startswith("Exec=") and not exec_line:
                    exec_line = line[5:]
                elif line.startswith("Name=") and not name:
                    name = line[5:]
    except Exception as e:
        return {"desktop_file": desktop_file, "desktop_path": desktop_path,
                "error": f"No pude leer .desktop: {e}", "debug": debug}

    exec_clean = re.sub(r"\s*%[a-zA-Z]\s*", " ", exec_line).strip()
    parts = exec_clean.split()
    exe = parts[0] if parts else ""
    if exe and not os.path.isabs(exe):
        exe = shutil.which(exe) or exe
    debug.append(f"Exec={exec_line} → exe={exe}")
    return {"desktop_file": desktop_file, "desktop_path": desktop_path,
            "exec": exec_line, "exe": exe, "bundle_name": name, "debug": debug}


# ══════════════════════════════════════════════════════════════════════════
# CONTROL DE PROCESOS
# ══════════════════════════════════════════════════════════════════════════

def is_browser_running(browser_info: dict) -> bool:
    pname = browser_info.get("process_name") or ""
    if not pname:
        return False
    os_name = get_os()
    try:
        if os_name == "win":
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5,
            ).stdout.lower()
            return pname.lower() in out
        out = subprocess.run(
            ["ps", "-A"], capture_output=True, text=True, timeout=5,
        ).stdout
        return pname.lower() in out.lower()
    except Exception as e:
        logger.warning(f"is_browser_running: {e}")
        return False


def kill_browser(browser_info: dict) -> dict:
    pname = browser_info.get("process_name") or ""
    if not pname:
        return {"success": False, "error": "Sin process_name"}
    os_name = get_os()
    try:
        if os_name == "win":
            r = subprocess.run(["taskkill", "/F", "/IM", pname],
                               capture_output=True, text=True, timeout=10)
        else:
            r = subprocess.run(["pkill", "-f", pname],
                               capture_output=True, text=True, timeout=10)
        time.sleep(1.5)
        return {"success": True, "stdout": r.stdout, "stderr": r.stderr}
    except Exception as e:
        return {"success": False, "error": str(e)}


def launch_with_cdp(browser_info: dict, port: int = 9222) -> dict:
    exe = browser_info.get("exe")
    if not exe or not os.path.exists(exe):
        return {"success": False, "error": f"Ejecutable no existe: {exe!r}"}

    cmd = [exe, f"--remote-debugging-port={port}"]
    udd = browser_info.get("user_data_dir")
    if udd:
        cmd.append(f"--user-data-dir={udd}")

    try:
        kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                  "stdin": subprocess.DEVNULL}
        if get_os() == "win":
            DETACHED_PROCESS = 0x00000008
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)

        import socket
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
                s.close()
                return {"success": True, "command": " ".join(cmd), "port": port}
            except Exception:
                time.sleep(0.4)
        return {"success": False, "command": " ".join(cmd),
                "error": ("Lancé el navegador pero el puerto CDP no abrió en 10s. "
                          "Si el navegador ya estaba abierto, Chromium ignora el "
                          "flag. Cerralo completamente y reintentá.")}
    except Exception as e:
        return {"success": False, "error": str(e), "command": " ".join(cmd)}
