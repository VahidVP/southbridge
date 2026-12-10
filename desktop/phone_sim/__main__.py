from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import sys

from southbridged.protocol import MDNS_TYPE


async def discover_daemon(timeout: float = 3.0) -> tuple[str, int, str] | None:
    """Browse mDNS for a running southbridged instance. Returns (host, port, psk_flag)."""
    try:
        from zeroconf import ServiceBrowser, Zeroconf
    except ImportError:
        return None

    found: dict = {}
    ready = asyncio.Event()

    class _Handler:
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=int(timeout * 1000))
            if info and info.port:
                host = (info.parsed_addresses() or [None])[0] or info.server.rstrip(".")
                props = {
                    (k.decode() if isinstance(k, bytes) else k): (
                        v.decode() if isinstance(v, bytes) else v
                    )
                    for k, v in (info.properties or {}).items()
                }
                found["host"] = host
                found["port"] = info.port
                found["dev"] = props.get("dev", "")
                found["psk"] = props.get("psk", "0")
                ready.set()

        def remove_service(self, zc, type_, name):
            pass

        def update_service(self, zc, type_, name):
            pass

    zc = Zeroconf()
    handler = _Handler()
    browser = ServiceBrowser(zc, MDNS_TYPE, handlers=[handler])
    try:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(ready.wait(), timeout=timeout)
    finally:
        browser.cancel()
        zc.close()
    if found:
        return found["host"], int(found["port"]), found.get("psk", "0")
    return None


async def _hud(sim, stop: asyncio.Event) -> None:
    clear = "\033[2J\033[H"
    try:
        while not stop.is_set():
            s = sim.stats
            tele = s.last_telemetry
            lines = [
                clear,
                "╔══════════════════════════════════════════════════╗",
                "║     SOUTHBRIDGE PHONE SIMULATOR  (desktop)       ║",
                "╚══════════════════════════════════════════════════╝",
                f"  link      : {'CONNECTED' if s.connected else 'down'}  {s.server}",
                f"  encrypted : {'AES-GCM ✓' if s.encrypted else 'no psk'}",
                f"  device    : {sim.identity.device_id[:8]}…  pubkey registered via HELLO",
                f"  IMU UDP   : {s.imu_sent:>8} frames  ({sim.rate_hz:.0f} Hz target)",
                f"  light/GPS : {s.light_sent} / {s.gps_sent}",
                f"  biometric : {s.biometric_ok}/{s.biometrics} ok",
                f"  telemetry : cpu={tele.get('cpu_u', '-')}% gpu={tele.get('gpu_u', '-')}% "
                f"mem={tele.get('mem_u', '-')}%",
                "",
                "  run `southbridged auth` on the daemon to trigger a challenge",
                "  Ctrl+C to quit",
            ]
            print("\n".join(lines), flush=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1.0)
    except asyncio.CancelledError:
        pass


async def _run(args) -> int:
    host, port = args.host, args.port
    if args.discover or not host:
        print("discovering daemon via mDNS…", flush=True)
        result = await discover_daemon(timeout=args.discover_timeout)
        if result is None:
            if host:
                print(f"mDNS not found, using manual {host}:{port or 8710}", flush=True)
            else:
                print("error: no daemon found — is southbridged running? (or pass --host)", file=sys.stderr)
                return 1
        else:
            host, port, _psk = result
            print(f"found daemon at {host}:{port}", flush=True)
    host = host or "127.0.0.1"

    import os
    from pathlib import Path

    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    cfg_path = base / "southbridge" / "config.json"
    psk_hex = ""
    cfg_data: dict = {}
    if cfg_path.exists():
        with contextlib.suppress(json.JSONDecodeError):
            cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        psk_hex = cfg_data.get("psk_hex", "")
    if not port:
        port = int(cfg_data.get("tcp_port", 8710))

    from .client import PhoneSimulator

    sim = PhoneSimulator(
        host=host,
        port=port,
        psk_hex=psk_hex,
        rate_hz=args.rate,
        biometric_mode=args.biometric,
        biometric_delay_s=args.biometric_delay,
        stream_imu=not args.no_imu,
        stream_light=not args.no_light,
        stream_gps=not args.no_gps,
        pair_code=args.pair_code,
    )

    stop = asyncio.Event()
    hud_task = None
    if not args.no_hud:
        hud_task = asyncio.create_task(_hud(sim, stop))

    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError, RuntimeError, TypeError):
        loop.add_signal_handler(signal.SIGINT, stop.set)

    run_task = asyncio.create_task(sim.run(duration_s=args.duration))
    presser = (
        asyncio.create_task(_macro_presser(sim, args.macro_interval, stop))
        if args.macro_interval
        else None
    )

    waiter = asyncio.create_task(_wait_stop(stop, run_task))
    await asyncio.wait([run_task, waiter], return_when=asyncio.FIRST_COMPLETED)
    stop.set()
    if hud_task:
        hud_task.cancel()
    if presser:
        presser.cancel()
    stats = await run_task if not run_task.done() else run_task.result()
    print(
        f"\n[sim] bye — imu={stats.imu_sent} biometric_ok={stats.biometric_ok}/{stats.biometrics}",
        flush=True,
    )
    return 0


async def _wait_stop(stop: asyncio.Event, run_task: asyncio.Task) -> None:
    try:
        while not stop.is_set() and not run_task.done():
            await asyncio.sleep(0.2)
    except asyncio.CancelledError:
        pass
    stop.set()


async def _macro_presser(sim, interval: float, stop: asyncio.Event) -> None:
    n = 1
    try:
        while not stop.is_set():
            await asyncio.sleep(interval)
            await sim.send_macro((n % 4) + 1, True)
            n += 1
    except asyncio.CancelledError:
        pass


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="phone_sim",
        description="Southbridge phone simulator — run the phone side on this desktop",
    )
    parser.add_argument("--host", default="", help="daemon host (default: mDNS discovery)")
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="daemon TCP port (default: from config, else 8710)",
    )
    parser.add_argument("--discover", action="store_true", help="force mDNS discovery")
    parser.add_argument("--discover-timeout", type=float, default=3.0)
    parser.add_argument("--rate", type=float, default=200.0, help="IMU Hz")
    parser.add_argument(
        "--biometric",
        choices=("auto", "prompt"),
        default="auto",
        help="auto-sign challenges or wait for Enter",
    )
    parser.add_argument("--biometric-delay", type=float, default=0.15, help="simulated finger latency (s)")
    parser.add_argument("--no-imu", action="store_true")
    parser.add_argument("--no-light", action="store_true")
    parser.add_argument("--no-gps", action="store_true")
    parser.add_argument(
        "--pair-code",
        default="",
        help="6-digit pairing code from `southbridged pair` (unwraps the PSK)",
    )
    parser.add_argument("--no-hud", action="store_true")
    parser.add_argument("--duration", type=float, default=None, help="exit after N seconds")
    parser.add_argument("--macro-interval", type=float, default=0.0, help="send a macro every N seconds")
    parser.add_argument("-v", "--verbose", action="store_true")

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("discover", help="find a daemon on the LAN and print it")
    sub.add_parser("run", help="connect and stream (default)")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("southbridge").setLevel(logging.WARNING)
    logging.getLogger("phone_sim").setLevel(logging.DEBUG if args.verbose else logging.INFO)

    if args.cmd == "discover":
        result = asyncio.run(discover_daemon(timeout=args.discover_timeout))
        if result is None:
            print("not found")
            return 1
        print(json.dumps({"host": result[0], "port": result[1], "psk": result[2]}))
        return 0

    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 0


if __name__ == "__main__":
    sys.exit(main())
