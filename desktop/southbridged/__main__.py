from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets
import signal
import sys
from pathlib import Path

if __package__ in (None, ""):
    pkg_root = str(Path(__file__).resolve().parents[1])
    if pkg_root not in sys.path:
        sys.path.insert(0, pkg_root)

from southbridged.admin import AdminServer, admin_request
from southbridged.config import Config, config_dir
from southbridged.daemon import SouthbridgeDaemon
from southbridged.protocol.crypto import generate_psk
from southbridged.tray import TrayApp


def _setup_logging(verbose: bool) -> None:
    handlers = None
    if getattr(sys, "frozen", False):
        log_dir = config_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers = [logging.FileHandler(log_dir / "southbridged.log", encoding="utf-8")]
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )


async def _run_daemon(args: argparse.Namespace) -> int:
    config = Config.load()
    tcp_port = getattr(args, "tcp_port", 0)
    udp_port = getattr(args, "udp_port", 0)
    if tcp_port:
        config.tcp_port = tcp_port
    if udp_port:
        config.udp_port = udp_port
    daemon = SouthbridgeDaemon(config)
    admin = AdminServer(daemon)

    # If the packaged app is opened again, reuse the already-running daemon and
    # bring its dashboard forward instead of failing on the listening ports.
    if not tcp_port and not udp_port:
        existing = await admin_request(config.admin_port, "status", timeout=2.0)
        try:
            status = json.loads(existing)
            is_southbridge = isinstance(status, dict) and "plugins" in status
        except (ValueError, TypeError):
            is_southbridge = False
        if is_southbridge:
            await admin_request(config.admin_port, "show-gui", timeout=2.0)
            return 0

    try:
        await daemon.start()
        await admin.start()
    except OSError as exc:
        await daemon.stop()
        winerror = getattr(exc, "winerror", None)
        errno = getattr(exc, "errno", None)
        if winerror == 10048 or errno in (48, 98, 10048):
            message = (
                f"A Southbridge port is already in use (TCP {config.tcp_port}, UDP {config.udp_port}, "
                f"admin {config.admin_port}). If another Southbridge window is open, use its tray icon; "
                "otherwise inspect the process using these ports."
            )
            logging.getLogger("southbridge").error(
                message,
            )
            if getattr(sys, "frozen", False) and sys.platform == "win32":
                import ctypes

                ctypes.windll.user32.MessageBoxW(None, message, "Southbridge is already running", 0x30)
            return 2
        raise

    loop = asyncio.get_running_loop()
    stop = loop.create_future()

    def _shutdown(*_) -> None:
        if not stop.done():
            stop.set_result(None)

    admin.on_quit = _shutdown

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _shutdown)
        except (NotImplementedError, RuntimeError):
            signal.signal(sig, lambda *_: _shutdown())

    async def admin_coro(command: str) -> str:
        return await admin_request(config.admin_port, command)

    daemon.loop = loop

    def show_gui() -> None:
        from southbridged.gui import open_gui

        open_gui(daemon)

    admin.on_show_gui = show_gui
    tray = TrayApp(daemon, admin_coro=admin_coro)
    tray.bind_loop(loop)
    if not getattr(args, "no_tray", False):
        tray.start()
    auto_gui = getattr(args, "gui", False) or (
        getattr(args, "cmd", None) is None and not getattr(args, "tray_only", False)
    )
    if auto_gui:
        show_gui()

    try:
        await stop
    finally:
        tray.stop()
        await admin.stop()
        await daemon.stop()
        logging.getLogger("southbridge").info("southbridged stopped")
    return 0


async def _admin_cli(args: argparse.Namespace) -> int:
    config = Config.load()
    port = args.admin_port or config.admin_port
    command = " ".join(args.command)
    resp = await admin_request(port, command, timeout=60.0 if command.startswith("auth") else 5.0)
    print(resp)
    return 0 if not resp.startswith("error") else 1


def _pair(args: argparse.Namespace) -> int:
    config = Config.load()
    if args.psk:
        config.psk_hex = generate_psk().hex()
        config.save()
        print(f"new PSK: {config.psk_hex}")
        return 0
    if not config.psk_hex:
        config.psk_hex = generate_psk().hex()
        config.save()
    # Prefer the running daemon so the live session picks up the code.
    live = asyncio.run(admin_request(config.admin_port, "pair", timeout=5.0))
    code = live if live and not live.startswith("error") else f"{secrets.randbelow(1000000):06d}"
    if code == "":
        code = f"{secrets.randbelow(1000000):06d}"
    if not live or live.startswith("error"):
        config.pair_code = code
        config.save()
        print("daemon not running — code written to config (used on next start)")
    print(f"pairing code: {code}")
    print(f"PSK stored at {config.path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="southbridged", description="Southbridge desktop daemon")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--tray-only",
        action="store_true",
        help="start in tray without opening the dashboard",
    )
    parser.add_argument(
        "--install-unitra-mic",
        action="store_true",
        help="install bundled Microsoft-signed Unitra Virtual Audio Cable driver (elevated)",
    )
    parser.add_argument(
        "--uninstall-unitra-mic",
        action="store_true",
        help="remove Southbridge-installed Unitra Virtual Audio Cable driver (elevated)",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_run = sub.add_parser("run", help="run the daemon (default)")
    p_run.add_argument("--tcp-port", type=int, default=0)
    p_run.add_argument("--udp-port", type=int, default=0)

    p_run.add_argument("--gui", action="store_true", help="open GUI dashboard window immediately")
    p_run.add_argument("--tray-only", action="store_true", help="start in tray without opening the dashboard")
    p_run.add_argument("--no-tray", action="store_true", help="disable system tray icon")

    p_admin = sub.add_parser("admin", help="send a command to the running daemon")
    p_admin.add_argument("command", nargs="+")
    p_admin.add_argument("--admin-port", type=int, default=0)

    p_auth = sub.add_parser("auth", help="request biometric auth from the phone")
    p_auth.add_argument("device_id", nargs="?")

    p_pair = sub.add_parser("pair", help="pairing helpers")
    p_pair.add_argument("--psk", action="store_true", help="rotate PSK")

    sub.add_parser("status", help="daemon status")
    sub.add_parser("gui", help="launch desktop UI dashboard")

    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if getattr(args, "install_unitra_mic", False):
        from southbridged.platform_io.unitra_mic import install_unitra_mic

        res = install_unitra_mic()
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1

    if getattr(args, "uninstall_unitra_mic", False):
        from southbridged.platform_io.unitra_mic import uninstall_unitra_mic

        res = uninstall_unitra_mic()
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1

    cmd = args.cmd or "run"
    if cmd == "gui":
        result = asyncio.run(admin_request(Config.load().admin_port, "show-gui", timeout=2.0))
        if result.startswith("error"):
            print("Start Southbridge first, then open its dashboard from the tray icon.")
            return 1
        return 0
    if cmd == "pair":
        return _pair(args)
    if cmd in ("auth", "status"):
        if cmd == "auth":
            device = getattr(args, "device_id", None)
            command = "auth" + (f" {device}" if device else "")
        else:
            command = "status"
        args.command = [command]
        args.admin_port = 0
        return asyncio.run(_admin_cli(args))
    if cmd == "admin":
        return asyncio.run(_admin_cli(args))
    return asyncio.run(_run_daemon(args))


if __name__ == "__main__":
    sys.exit(main())
