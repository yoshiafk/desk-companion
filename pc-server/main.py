from __future__ import annotations

import argparse
import asyncio
import ctypes
from ctypes import wintypes
import os
import sys
import threading
from pathlib import Path

from config_loader import CONFIG_PATH, ConfigManager, get_lan_ip
from server import DeskCompanionServer

STARTUP_CMD_NAME = "DeskCompanion.cmd"


def startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_CMD_NAME


def is_startup_enabled() -> bool:
    return startup_shortcut_path().exists()


def toggle_startup() -> bool:
    p = startup_shortcut_path()
    if p.exists():
        p.unlink()
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    py_exe = Path(sys.executable)
    pythonw = py_exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else py_exe
    script = Path(__file__).resolve()
    p.write_text(f'@echo off\nstart "" "{launcher}" "{script}"\n', encoding="utf-8")
    return True


def make_tray_icon():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (17, 17, 16, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((5, 11, 59, 53), radius=8, outline=(74, 70, 63, 255), width=3)
    draw.line((13, 40, 22, 32, 30, 36, 38, 22, 43, 28), fill=(143, 185, 168, 255), width=4)
    draw.rectangle((47, 20, 53, 26), fill=(237, 232, 223, 255))
    draw.rectangle((47, 29, 53, 35), fill=(237, 232, 223, 255))
    draw.rectangle((47, 38, 53, 44), fill=(143, 185, 168, 255))
    return img


def install_shutdown_hook(srv: DeskCompanionServer) -> None:
    """Detect real Windows shutdown/restart (NOT lock screen) so the phone sleeps only on PC off."""
    try:
        HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

        def _handler(ctrl_type: int) -> bool:
            if ctrl_type in (5, 6):  # CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT
                srv.notify_shutdown()
            return False

        # Keep reference alive on module globals
        global _CONSOLE_HANDLER_REF
        _CONSOLE_HANDLER_REF = HandlerRoutine(_handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_CONSOLE_HANDLER_REF, True)
    except Exception:
        pass


_CONSOLE_HANDLER_REF = None
_WNDPROC_REF = None
_POWER_HOOK_CLASS_NAME = "DeskCompanionPowerHookWnd"
_POWER_HOOK_THREAD = None
_SINGLETON_MUTEX_HANDLE = None
_SINGLETON_MUTEX_NAME = "Local\\DeskCompanionServerSingleton"

WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016


def install_win32_shutdown_hook(srv: DeskCompanionServer) -> None:
    """Create a hidden Win32 window so pythonw.exe reliably receives WM_QUERYENDSESSION / WM_ENDSESSION."""
    if os.name != "nt":
        return
    global _POWER_HOOK_THREAD
    if _POWER_HOOK_THREAD is not None:
        return

    def _pump() -> None:
        global _WNDPROC_REF
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            LRESULT = ctypes.c_ssize_t
            WPARAM = ctypes.c_size_t
            LPARAM = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k32.GetModuleHandleW.restype = wintypes.HINSTANCE

            u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
            u32.DefWindowProcW.restype = LRESULT
            u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
            u32.RegisterClassW.restype = wintypes.ATOM
            u32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            u32.CreateWindowExW.restype = wintypes.HWND
            u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            u32.GetMessageW.restype = ctypes.c_int
            u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.TranslateMessage.restype = wintypes.BOOL
            u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.DispatchMessageW.restype = LRESULT
            u32.ShutdownBlockReasonCreate.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
            u32.ShutdownBlockReasonCreate.restype = wintypes.BOOL
            u32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
            u32.ShutdownBlockReasonDestroy.restype = wintypes.BOOL

            def _wndproc(hwnd, msg, wparam, lparam):
                if msg == WM_QUERYENDSESSION:
                    try:
                        u32.ShutdownBlockReasonCreate(hwnd, "Powering down Desk Companion...")
                        srv.notify_shutdown()
                    finally:
                        try:
                            u32.ShutdownBlockReasonDestroy(hwnd)
                        except Exception:
                            pass
                    return 1
                if msg == WM_ENDSESSION:
                    if wparam:
                        srv.notify_shutdown()
                    return 0
                return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

            _WNDPROC_REF = WNDPROC(_wndproc)
            hinst = k32.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.lpfnWndProc = _WNDPROC_REF
            wc.hInstance = hinst
            wc.lpszClassName = _POWER_HOOK_CLASS_NAME
            u32.RegisterClassW(ctypes.byref(wc))

            hwnd = u32.CreateWindowExW(
                0,
                _POWER_HOOK_CLASS_NAME,
                "Desk Companion Power Hook",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                return

            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass

    _POWER_HOOK_THREAD = threading.Thread(target=_pump, daemon=True, name="Win32PowerHook")
    _POWER_HOOK_THREAD.start()


def acquire_single_instance_lock() -> bool:
    """Return True if this process is the sole Desk Companion instance."""
    if os.name != "nt":
        return True
    global _SINGLETON_MUTEX_HANDLE
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    ctypes.set_last_error(0)
    handle = k32.CreateMutexW(None, False, _SINGLETON_MUTEX_NAME)
    err = ctypes.get_last_error()
    if not handle:
        return err not in (183, 5)
    if err in (183, 5):  # ERROR_ALREADY_EXISTS or ERROR_ACCESS_DENIED (elevated instance)
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle(handle)
        return False
    _SINGLETON_MUTEX_HANDLE = handle
    return True


def run_tray(srv: DeskCompanionServer) -> None:
    import pystray

    install_shutdown_hook(srv)
    install_win32_shutdown_hook(srv)
    server_thread = threading.Thread(target=lambda: asyncio.run(srv.run_async()), daemon=True)
    server_thread.start()

    def status_label(_item) -> str:
        usb = "USB" if srv.adb.usb_connected else "No USB"
        return f"Desk Companion ({get_lan_ip()}:{srv.port} | {usb} | {len(srv.clients)} client)"

    def on_resync(_icon, _item) -> None:
        threading.Thread(target=srv.adb.sync_reverse, daemon=True).start()

    def on_wake_app(_icon, _item) -> None:
        threading.Thread(target=srv.adb.wake_and_launch, daemon=True).start()

    def on_preview_boot(_icon, _item) -> None:
        srv.trigger_boot_preview()

    def on_game_boost(_icon, _item) -> None:
        srv.run_game_boost_now()

    def on_open_config(_icon, _item) -> None:
        if CONFIG_PATH.exists():
            os.startfile(str(CONFIG_PATH))  # type: ignore[attr-defined]

    def on_toggle_startup(_icon, _item) -> None:
        toggle_startup()

    def on_quit(icon, _item) -> None:
        srv.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(status_label, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Bring up phone app", on_wake_app),
        pystray.MenuItem("Preview Boot Sequence", on_preview_boot),
        pystray.MenuItem("Run Game Boost (Free RAM)", on_game_boost),
        pystray.MenuItem("Re-sync USB (adb reverse)", on_resync),
        pystray.MenuItem("Open config.json", on_open_config),
        pystray.MenuItem(
            "Start with Windows",
            on_toggle_startup,
            checked=lambda _item: is_startup_enabled(),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", on_quit),
    )

    icon = pystray.Icon("desk-companion", make_tray_icon(), "Desk Companion", menu)
    icon.run()


def main() -> int:
    parser = argparse.ArgumentParser(description="Desk Companion PC Service")
    parser.add_argument("--headless", action="store_true", help="Run without system tray icon")
    parser.add_argument("--write-ico", type=str, default="", help="Generate .ico file and exit")
    args = parser.parse_args()

    if args.write_ico:
        img = make_tray_icon()
        img.save(args.write_ico, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
        print(f"Wrote {args.write_ico}")
        return 0

    if not acquire_single_instance_lock():
        return 0

    cfg = ConfigManager()
    srv = DeskCompanionServer(cfg)

    if args.headless:
        install_shutdown_hook(srv)
        install_win32_shutdown_hook(srv)
        try:
            asyncio.run(srv.run_async())
        except KeyboardInterrupt:
            srv.stop()
        return 0

    run_tray(srv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
