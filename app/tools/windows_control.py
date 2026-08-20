from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import webbrowser
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import quote_plus

try:
    import screen_brightness_control as sbc
except ImportError:
    sbc = None

try:
    from pycaw.pycaw import AudioUtilities
except Exception:
    AudioUtilities = None


@dataclass
class ActionResult:
    ok: bool
    message: str


class WindowsControlTool:
    """Safe Windows desktop controls.

    App launching is intentionally *not* limited to a tiny hard-coded list.
    Friday discovers apps registered in the Windows Start menu via Get-StartApps,
    then launches only those registered applications (plus a small set of built-in
    Windows commands). This lets it open installed desktop/MSIX apps without giving
    the LLM arbitrary shell execution.
    """

    BUILTINS = {
        "notepad": "notepad.exe",
        "calculator": "calc.exe",
        "calc": "calc.exe",
        "settings": "ms-settings:",
        "task manager": "taskmgr.exe",
        "cmd": "cmd.exe",
        "command prompt": "cmd.exe",
        "powershell": "powershell.exe",
        "snipping tool": "snippingtool.exe",
    }

    # Natural names -> names Windows normally exposes in Start Apps.
    ALIASES = {
        "chrome": "Google Chrome",
        "google": "Google Chrome",
        "google chrome": "Google Chrome",
        "brave": "Brave",
        "brave browser": "Brave",
        "edge": "Microsoft Edge",
        "microsoft edge": "Microsoft Edge",
        "opera": "Opera Stable",
        "opera browser": "Opera Stable",
        "whatsapp": "WhatsApp",
        "whats app": "WhatsApp",
        "what's app": "WhatsApp",
        "watch app": "WhatsApp",
        "watchup": "WhatsApp",
        "chatgpt": "ChatGPT",
        "chat gpt": "ChatGPT",
        "claude": "Claude",
        "copilot": "Copilot",
        "microsoft copilot": "Copilot",
        "word": "Word",
        "excel": "Excel",
        "powerpoint": "PowerPoint",
        "power point": "PowerPoint",
        "onenote": "OneNote",
        "one note": "OneNote",
        "outlook": "Outlook",
        "outlook classic": "Outlook (classic)",
        "publisher": "Publisher",
        "access": "Access",
        "teams": "Microsoft Teams",
        "microsoft teams": "Microsoft Teams",
        "zoom": "Zoom Workplace",
        "visual studio": "Microsoft Visual Studio",
        "visual studio 2022": "Microsoft Visual Studio 2022",
        "visual studio insiders": "Microsoft Visual Studio Insiders",
        "vs": "Microsoft Visual Studio",
        "file explorer": "File Explorer",
        "explorer": "File Explorer",
        "paint": "Paint",
        "camera": "Camera",
        "photos": "Photos",
        "media player": "Media Player",
        "phone link": "Phone Link",
        "one drive": "Microsoft OneDrive",
        "onedrive": "Microsoft OneDrive",
        "microsoft store": "Microsoft Store",
        "store": "Microsoft Store",
        "proton mail": "Proton Mail",
        "protonmail": "Proton Mail",
        "power automate": "Power Automate",
        "xbox": "XBOX",
        "game bar": "Game Bar",
        "weather": "Weather",
        "clock": "Clock",
    }

    # Explicit process names for safe close operations. We avoid guessing process
    # names because task-killing the wrong executable is worse than refusing.
    CLOSE_PROCESSES = {
        "chrome": ["chrome.exe"],
        "google": ["chrome.exe"],
        "google chrome": ["chrome.exe"],
        "brave": ["brave.exe"],
        "brave browser": ["brave.exe"],
        "edge": ["msedge.exe"],
        "microsoft edge": ["msedge.exe"],
        "opera": ["opera.exe"],
        "opera stable": ["opera.exe"],
        "whatsapp": ["WhatsApp.exe", "WhatsApp.Root.exe"],
        "whats app": ["WhatsApp.exe", "WhatsApp.Root.exe"],
        "what's app": ["WhatsApp.exe", "WhatsApp.Root.exe"],
        "watch app": ["WhatsApp.exe", "WhatsApp.Root.exe"],
        "chatgpt": ["ChatGPT.exe"],
        "chat gpt": ["ChatGPT.exe"],
        "claude": ["claude.exe", "Claude.exe"],
        "notepad": ["notepad.exe"],
        "calculator": ["CalculatorApp.exe", "calc.exe"],
        "paint": ["mspaint.exe"],
        "word": ["WINWORD.EXE"],
        "excel": ["EXCEL.EXE"],
        "powerpoint": ["POWERPNT.EXE"],
        "power point": ["POWERPNT.EXE"],
        "onenote": ["ONENOTE.EXE"],
        "outlook": ["olk.exe", "OUTLOOK.EXE"],
        "outlook classic": ["OUTLOOK.EXE"],
        "teams": ["ms-teams.exe", "Teams.exe"],
        "microsoft teams": ["ms-teams.exe", "Teams.exe"],
        "zoom": ["Zoom.exe"],
        "visual studio": ["devenv.exe"],
        "visual studio 2022": ["devenv.exe"],
        "visual studio insiders": ["devenv.exe"],
        "media player": ["Microsoft.Media.Player.exe", "wmplayer.exe"],
        "phone link": ["PhoneExperienceHost.exe"],
        "onedrive": ["OneDrive.exe"],
        "one drive": ["OneDrive.exe"],
        "proton mail": ["Proton Mail.exe", "ProtonMail.exe"],
    }

    @staticmethod
    def _norm(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    @lru_cache(maxsize=1)
    def _start_apps(self) -> list[dict[str, str]]:
        """Return Windows Start-menu registered apps as {Name, AppID}."""
        if os.name != "nt":
            return []
        ps = "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
        try:
            p = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if p.returncode != 0 or not p.stdout.strip():
                return []
            data = json.loads(p.stdout)
            if isinstance(data, dict):
                data = [data]
            return [x for x in data if isinstance(x, dict) and x.get("Name") and x.get("AppID")]
        except Exception:
            return []

    def available_apps(self) -> list[str]:
        names = {str(x["Name"]) for x in self._start_apps()}
        names.update(self.BUILTINS.keys())
        return sorted(names, key=str.lower)

    def app_count(self) -> ActionResult:
        names = self.available_apps()
        if not names:
            return ActionResult(False, "I couldn't read the Windows app list.")
        return ActionResult(True, f"I can currently see {len(names)} launchable apps registered with Windows.")

    def _find_start_app(self, requested: str) -> dict[str, str] | None:
        wanted = self.ALIASES.get(self._norm(requested), requested)
        wn = self._norm(wanted)
        apps = self._start_apps()

        # Exact normalized name first.
        for app in apps:
            if self._norm(str(app["Name"])) == wn:
                return app

        # Then safe fuzzy containment, preferring shortest matching display name.
        matches = [
            app for app in apps
            if wn and (wn in self._norm(str(app["Name"])) or self._norm(str(app["Name"])) in wn)
        ]
        if matches:
            return sorted(matches, key=lambda a: len(str(a["Name"])))[0]
        return None

    @staticmethod
    def _launch_app_id(app_id: str) -> None:
        # Explorer's AppsFolder shell namespace launches both classic and MSIX apps.
        subprocess.Popen(
            ["explorer.exe", f"shell:AppsFolder\\{app_id}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def open_app(self, name: str) -> ActionResult:
        key = self._norm(name)

        # WhatsApp Desktop registers a URI protocol on most current Windows
        # installs.  Try it before Start-menu discovery because Store/MSIX
        # registrations can be inconsistent across machines.
        if key in {"whatsapp", "whats app", "what s app", "watch app", "watchup"}:
            try:
                os.startfile("whatsapp:")
                return ActionResult(True, "Opening WhatsApp.")
            except Exception:
                # Fall through to Windows Start-app discovery below.
                pass

        # Built-in Windows commands/URIs first.
        builtin = self.BUILTINS.get(key)
        if builtin:
            try:
                if builtin.endswith(":"):
                    os.startfile(builtin)
                else:
                    subprocess.Popen([builtin], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return ActionResult(True, f"Opening {name}.")
            except Exception as exc:
                return ActionResult(False, f"I couldn't open {name}: {exc}")

        # Registered Start-menu apps: handles Chrome, Brave, WhatsApp, Store apps, Office, etc.
        app = self._find_start_app(name)
        if app:
            try:
                self._launch_app_id(str(app["AppID"]))
                return ActionResult(True, f"Opening {app['Name']}.")
            except Exception as exc:
                return ActionResult(False, f"I found {app['Name']}, but couldn't open it: {exc}")

        # Last safe fallback: executable already on PATH. Only allow simple names,
        # never arbitrary paths/arguments from the LLM.
        simple = re.fullmatch(r"[A-Za-z0-9_.-]+", name.strip())
        if simple:
            exe = shutil.which(name.strip())
            if exe:
                try:
                    subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return ActionResult(True, f"Opening {name}.")
                except Exception as exc:
                    return ActionResult(False, f"I couldn't open {name}: {exc}")

        return ActionResult(False, f"I can't find an installed app named {name}.")

    def _known_processes_for(self, name: str) -> list[str]:
        """Return safe executable names we are allowed to terminate for an app."""
        key = self._norm(name)
        processes = self.CLOSE_PROCESSES.get(key)
        if processes:
            return processes

        # An alias such as "google chrome" may map to a Start-menu display name.
        # Check both the mapped display name and every alias that maps to it.
        mapped = self._norm(self.ALIASES.get(key, key))
        processes = self.CLOSE_PROCESSES.get(mapped)
        if processes:
            return processes

        for alias, display_name in self.ALIASES.items():
            if self._norm(display_name) == mapped and alias in self.CLOSE_PROCESSES:
                return self.CLOSE_PROCESSES[alias]
        return []

    @staticmethod
    def _running_process_names() -> set[str]:
        """Read current process executable names without requiring admin rights."""
        try:
            import psutil
            names: set[str] = set()
            for proc in psutil.process_iter(["name"]):
                try:
                    n = (proc.info.get("name") or "").strip()
                    if n:
                        names.add(n.lower())
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return names
        except Exception:
            return set()

    def _close_by_window_title(self, name: str) -> bool:
        """Fallback for Store/MSIX apps whose process name changes between versions.

        We only stop processes that own a visible top-level window whose title
        matches the requested *registered app name*.  This is safer than guessing
        process names and fixes apps such as modern WhatsApp/Office packages.
        """
        requested = self.ALIASES.get(self._norm(name), name)
        # Keep the title pattern intentionally small/specific.
        tokens = [x for x in self._norm(requested).split() if len(x) >= 3]
        if not tokens:
            return False

        # Prefer the most distinctive final token (WhatsApp, Word, Excel, etc.).
        # Explicit aliases below avoid display names like "Microsoft Word" becoming
        # too broad.
        title_terms = {
            "whatsapp": "WhatsApp",
            "whats app": "WhatsApp",
            "what s app": "WhatsApp",
            "watch app": "WhatsApp",
            "word": "Word",
            "excel": "Excel",
            "powerpoint": "PowerPoint",
            "power point": "PowerPoint",
            "outlook": "Outlook",
            "teams": "Teams",
            "zoom": "Zoom",
            "chatgpt": "ChatGPT",
            "claude": "Claude",
            "brave": "Brave",
            "chrome": "Chrome",
        }
        term = title_terms.get(self._norm(name), tokens[-1])

        # PowerShell receives the pattern as a single quoted literal. Escape the
        # only character that could terminate the string even though app names
        # are not arbitrary shell input.
        safe_term = term.replace("'", "''")
        ps = (
            "$p = Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and "
            f"$_.MainWindowTitle -like '*{safe_term}*' }}; "
            "if ($p) { $p | Stop-Process -Force; exit 0 } else { exit 3 }"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=8,
            )
            return result.returncode == 0
        except Exception:
            return False

    def close_app(self, name: str) -> ActionResult:
        processes = self._known_processes_for(name)
        running = self._running_process_names()

        # First use exact, allow-listed process names. /F is needed for several
        # modern desktop apps that ignore a normal taskkill close request.
        for exe in processes:
            if running and exe.lower() not in running:
                continue
            try:
                p = subprocess.run(
                    ["taskkill", "/F", "/IM", exe, "/T"],
                    capture_output=True, text=True, timeout=8,
                )
                if p.returncode == 0:
                    return ActionResult(True, f"Closed {name}.")
            except Exception:
                pass

        # Current Store versions of WhatsApp and some Office apps can run under
        # package-specific executable names. Close the visible window owner rather
        # than telling the user the app is not running when it clearly is.
        if self._close_by_window_title(name):
            return ActionResult(True, f"Closed {name}.")

        if not processes:
            return ActionResult(False, f"I don't have a safe close rule for {name} yet.")
        return ActionResult(False, f"I found the close rule for {name}, but I couldn't find its running window or process.")

    def open_url(self, url: str) -> ActionResult:
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        opened = webbrowser.open(url)
        return ActionResult(bool(opened), "Opening it in your browser." if opened else "I couldn't open the browser.")

    def web_search(self, query: str) -> ActionResult:
        opened = webbrowser.open("https://www.google.com/search?q=" + quote_plus(query))
        return ActionResult(bool(opened), f"Searching the web for {query}." if opened else "I couldn't open the browser search.")

    def play_music(self, query: str | None = None) -> ActionResult:
        q = (query or "music mix").strip()
        url = "https://www.youtube.com/results?search_query=" + quote_plus(q)
        opened = webbrowser.open(url)
        return ActionResult(bool(opened), f"Opening YouTube results for {q}." if opened else "I couldn't open music in the browser.")

    def volume(self, action: str, steps: int = 5) -> ActionResult:
        keys = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}
        vk = keys[action]
        count = 1 if action == "mute" else max(1, min(20, steps))
        for _ in range(count):
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
        return ActionResult(True, "Volume muted or unmuted." if action == "mute" else f"Volume {action}.")

    def set_volume(self, percent: int) -> ActionResult:
        percent = max(0, min(100, int(percent)))
        if AudioUtilities is None:
            return ActionResult(False, "Exact volume control isn't available because pycaw isn't installed correctly.")
        try:
            device = AudioUtilities.GetSpeakers()
            endpoint = device.EndpointVolume
            endpoint.SetMasterVolumeLevelScalar(percent / 100.0, None)
            return ActionResult(True, f"Volume set to {percent} percent.")
        except Exception as exc:
            return ActionResult(False, f"I couldn't set the exact volume: {exc}")

    def brightness(self, percent: int) -> ActionResult:
        if sbc is None:
            return ActionResult(False, "Brightness control package is not installed.")
        try:
            percent = max(0, min(100, int(percent)))
            sbc.set_brightness(percent)
            return ActionResult(True, f"Brightness set to {percent} percent.")
        except Exception as exc:
            return ActionResult(False, f"I couldn't change brightness: {exc}")

    def brightness_adjust(self, delta: int) -> ActionResult:
        if sbc is None:
            return ActionResult(False, "Brightness control package is not installed.")
        try:
            values = sbc.get_brightness()
            current = int(values[0] if isinstance(values, list) else values)
            target = max(0, min(100, current + int(delta)))
            sbc.set_brightness(target)
            return ActionResult(True, f"Brightness set to {target} percent.")
        except Exception as exc:
            return ActionResult(False, f"I couldn't change brightness: {exc}")

    def lock(self) -> ActionResult:
        ctypes.windll.user32.LockWorkStation()
        return ActionResult(True, "Locking the computer.")

    def power(self, action: str) -> ActionResult:
        """Perform a confirmed Windows power action.

        Sleep uses the documented PowrProf SetSuspendState API instead of the
        rundll32 shortcut, which can hibernate on some Windows configurations.
        """
        try:
            if action == "sleep":
                powrprof = ctypes.WinDLL("PowrProf.dll")
                suspend = powrprof.SetSuspendState
                suspend.argtypes = [ctypes.c_bool, ctypes.c_bool, ctypes.c_bool]
                suspend.restype = ctypes.c_bool
                ok = bool(suspend(False, False, False))  # sleep, don't force, allow wake events
                if not ok:
                    return ActionResult(False, "Windows refused the sleep request.")
                return ActionResult(True, "Sleep command sent.")

            cmds = {
                "shutdown": ["shutdown", "/s", "/t", "0"],
                "restart": ["shutdown", "/r", "/t", "0"],
            }
            if action not in cmds:
                return ActionResult(False, f"Unknown power action: {action}.")
            subprocess.Popen(cmds[action])
            return ActionResult(True, f"{action.capitalize()} command sent.")
        except Exception as exc:
            return ActionResult(False, f"I couldn't {action} the computer: {exc}")

    def wifi_disconnect(self) -> ActionResult:
        try:
            p = subprocess.run(["netsh", "wlan", "disconnect"], capture_output=True, text=True)
            if p.returncode == 0:
                return ActionResult(True, "Disconnected from Wi-Fi.")
            return ActionResult(False, "I couldn't disconnect from Wi-Fi.")
        except Exception as exc:
            return ActionResult(False, f"I couldn't disconnect from Wi-Fi: {exc}")

    def wifi(self, enabled: bool) -> ActionResult:
        state = "enabled" if enabled else "disabled"
        ps = (
            "Get-NetAdapter -Physical | Where-Object {$_.InterfaceDescription -match 'Wireless|Wi-Fi|WiFi'} | "
            + ("Enable-NetAdapter -Confirm:$false" if enabled else "Disable-NetAdapter -Confirm:$false")
        )
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
            return ActionResult(
                p.returncode == 0,
                f"Wi-Fi {state}." if p.returncode == 0 else "I couldn't change the Wi-Fi adapter; Windows may require administrator permission.",
            )
        except Exception as exc:
            return ActionResult(False, f"I couldn't change Wi-Fi: {exc}")

    def open_bluetooth_settings(self) -> ActionResult:
        try:
            os.startfile("ms-settings:bluetooth")
            return ActionResult(True, "Opening Bluetooth settings.")
        except Exception as exc:
            return ActionResult(False, f"I couldn't open Bluetooth settings: {exc}")

# --- Phase 3A completion helpers are attached below and bound to the class. ---
def _wc_media(self, action: str) -> ActionResult:
    keys = {
        "play_pause": 0xB3,
        "next": 0xB0,
        "previous": 0xB1,
        "stop": 0xB2,
    }
    vk = keys.get(action)
    if vk is None:
        return ActionResult(False, "I don't recognize that media action.")
    try:
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
        labels = {
            "play_pause": "Toggled play/pause.",
            "next": "Skipping to the next track.",
            "previous": "Going to the previous track.",
            "stop": "Stopping media playback.",
        }
        return ActionResult(True, labels[action])
    except Exception as exc:
        return ActionResult(False, f"I couldn't control media playback: {exc}")


def _wc_screenshot(self) -> ActionResult:
    """Capture all screens with built-in Windows/.NET APIs; no extra package needed."""
    try:
        pictures = os.path.join(os.path.expanduser("~"), "Pictures", "Friday Screenshots")
        os.makedirs(pictures, exist_ok=True)
        from datetime import datetime
        path = os.path.join(pictures, datetime.now().strftime("Friday_%Y-%m-%d_%H-%M-%S.png"))
        # PowerShell uses System.Drawing and Windows.Forms already present on Windows.
        safe = path.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
            "$g=[System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); "
            f"$bmp.Save('{safe}',[System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose();"
        )
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15)
        if p.returncode == 0 and os.path.exists(path):
            return ActionResult(True, f"Screenshot saved to {path}.")
        detail = (p.stderr or p.stdout or "unknown Windows error").strip()
        return ActionResult(False, f"I couldn't take the screenshot: {detail[:180]}")
    except Exception as exc:
        return ActionResult(False, f"I couldn't take the screenshot: {exc}")


def _wc_open_folder(self, requested: str) -> ActionResult:
    key = self._norm(requested)
    home = os.path.expanduser("~")
    folders = {
        "desktop": os.path.join(home, "Desktop"),
        "documents": os.path.join(home, "Documents"),
        "downloads": os.path.join(home, "Downloads"),
        "pictures": os.path.join(home, "Pictures"),
        "music": os.path.join(home, "Music"),
        "videos": os.path.join(home, "Videos"),
        "home": home,
        "user folder": home,
        "this pc": "shell:MyComputerFolder",
    }
    path = folders.get(key)
    if not path:
        return ActionResult(False, f"I don't have a safe folder shortcut for {requested} yet.")
    try:
        subprocess.Popen(["explorer.exe", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ActionResult(True, f"Opening {requested}.")
    except Exception as exc:
        return ActionResult(False, f"I couldn't open {requested}: {exc}")


def _wc_find_file(self, query: str) -> ActionResult:
    """Search the user's profile only; never execute arbitrary shell input."""
    q = query.strip().strip('"\'')
    if not q or len(q) > 120:
        return ActionResult(False, "Give me a shorter file or folder name to search for.")
    home = os.path.expanduser("~")
    # PowerShell receives values as environment variables to avoid command injection.
    env = os.environ.copy()
    env["FRIDAY_SEARCH_ROOT"] = home
    env["FRIDAY_SEARCH_QUERY"] = q
    ps = (
        "$root=$env:FRIDAY_SEARCH_ROOT; $q=$env:FRIDAY_SEARCH_QUERY; "
        "$items=Get-ChildItem -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Name -like ('*'+$q+'*') } | Select-Object -First 5 -ExpandProperty FullName; "
        "$items | ConvertTo-Json -Compress"
    )
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15, env=env)
        raw = p.stdout.strip()
        if not raw:
            return ActionResult(False, f"I couldn't find anything named {q} in your user folders.")
        data = json.loads(raw)
        matches = [data] if isinstance(data, str) else list(data)
        first = matches[0]
        if os.path.isdir(first):
            subprocess.Popen(["explorer.exe", first], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["explorer.exe", "/select,", first], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        extra = len(matches) - 1
        suffix = f" I found {extra} more match{'es' if extra != 1 else ''}." if extra else ""
        return ActionResult(True, f"I found {os.path.basename(first)} and opened its location.{suffix}")
    except subprocess.TimeoutExpired:
        return ActionResult(False, "The file search took too long. Try a more specific name.")
    except Exception as exc:
        return ActionResult(False, f"I couldn't search your files: {exc}")


def _wc_bluetooth(self, enabled: bool) -> ActionResult:
    """Attempt a real Bluetooth radio toggle; report permission failures instead of pretending."""
    verb = "Enable-PnpDevice" if enabled else "Disable-PnpDevice"
    desired = "on" if enabled else "off"
    ps = (
        "$d=Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
        "Where-Object {$_.FriendlyName -match 'Bluetooth' -and $_.InstanceId}; "
        "if(-not $d){exit 4}; "
        f"$d | {verb} -Confirm:$false -ErrorAction Stop"
    )
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=12)
        if p.returncode == 0:
            return ActionResult(True, f"Bluetooth turned {desired}.")
        # Most PCs require elevation or do not expose the radio this way.
        try:
            os.startfile("ms-settings:bluetooth")
            return ActionResult(False, f"Windows wouldn't let me turn Bluetooth {desired} directly without extra permission, so I opened Bluetooth settings.")
        except Exception:
            return ActionResult(False, f"Windows wouldn't let me turn Bluetooth {desired} directly.")
    except Exception as exc:
        return ActionResult(False, f"I couldn't change Bluetooth: {exc}")


WindowsControlTool.media = _wc_media
WindowsControlTool.screenshot = _wc_screenshot
WindowsControlTool.open_folder = _wc_open_folder
WindowsControlTool.find_file = _wc_find_file
WindowsControlTool.bluetooth = _wc_bluetooth
