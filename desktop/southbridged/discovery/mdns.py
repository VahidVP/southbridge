from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import time
from dataclasses import dataclass, field
from typing import Any

from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf

from ..config import Config
from ..protocol import MDNS_TYPE

log = logging.getLogger("southbridge.discovery")

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_BENCHMARK_NET = ipaddress.IPv4Network("198.18.0.0/15")
_VIRTUAL_SUBSTRINGS = (
    "wintun",
    "vpn",
    "zerotier",
    "tailscale",
    "wireguard",
    "nord",
    "expressvpn",
    "proton",
    "mullvad",
    "surfshark",
    "cyberghost",
    "hotspotshield",
    "openvpn",
    "dco",
    "tap-windows",
    "utun",
    "ppp",
    "slip",
    "docker",
    "vethernet",
    "hyper-v",
    "vmware",
    "virtualbox",
    "vbox",
    "wsl",
    "bluetooth",
    "hamachi",
    "radmin",
    "clash",
    "nekobox",
    "sing-box",
    "shadowsocks",
    "v2ray",
    "virtual port",
    "loopback",
)
_VIRTUAL_TOKEN_RE = re.compile(r"(?:^|[^a-z0-9])(tun|tap|wg)[0-9]*(?:$|[^a-z0-9])")
_USB_TETHER_SUBSTRINGS = ("rndis", "remote ndis", "tether", "usbnet")
_PHYSICAL_LAN_SUBSTRINGS = ("fiber", "wi-fi", "wifi", "wlan", "ethernet", "lan", "realtek", "intel", "killer")


@dataclass
class DiscoveredPeer:
    device_id: str
    name: str
    host: str
    tcp_port: int
    udp_port: int
    caps: list[str] = field(default_factory=list)
    adapters: list[dict[str, str]] = field(default_factory=list)
    last_seen: float = field(default_factory=time.monotonic)


def _is_usable_lan_ipv4(ip: str, prefix: int | None = None) -> bool:
    """True when `ip` is a non-tunnel, non-CGNAT, non-APIPA, non-loopback IPv4 address."""
    if prefix is not None and prefix >= 32:
        return False
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return not (
        addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr in _CGNAT_NET
        or addr in _BENCHMARK_NET
    )


def _is_vpn_or_virtual_adapter(
    name: str, description: str = "", if_type: int | None = None
) -> bool:
    """True for VPN, tunnel, loopback, Bluetooth PAN, and VM/container virtual adapters."""
    if if_type in (23, 24, 131):  # PPP, Software Loopback, Tunnel
        return True
    text = f"{name} {description}".lower()
    if any(tok in text for tok in _VIRTUAL_SUBSTRINGS):
        return True
    return bool(_VIRTUAL_TOKEN_RE.search(text))


def _is_usb_tether_adapter(name: str, description: str = "") -> bool:
    """True for phone USB tethering (RNDIS) adapters rather than physical LAN/Wi-Fi."""
    text = f"{name} {description}".lower()
    return any(tok in text for tok in _USB_TETHER_SUBSTRINGS)


def _netmask_to_prefix(netmask: str | None) -> int | None:
    if not netmask:
        return None
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{netmask}").prefixlen
    except ValueError:
        return None


def _score_adapter(
    ip: str, name: str, description: str, gateway: str, if_type: int | None, is_usb_tether: bool
) -> int:
    if ip.startswith("192.168."):
        score = 100
    elif ip.startswith("10."):
        score = 80
    elif _is_private_172(ip):
        score = 70
    else:
        score = 10
    if gateway and gateway != "0.0.0.0":
        score += 50
    text = f"{name} {description}".lower()
    if is_usb_tether:
        score -= 40
    elif if_type in (6, 71) or any(tok in text for tok in _PHYSICAL_LAN_SUBSTRINGS):
        score += 30
    return score


def _windows_adapters() -> list[dict[str, Any]]:
    """Enumerate active IPv4 adapters via Win32 GetAdaptersAddresses with Description & IfType."""
    import ctypes
    from ctypes import wintypes

    class SOCKADDR(ctypes.Structure):
        _fields_ = [("sa_family", ctypes.c_ushort), ("sa_data", ctypes.c_byte * 14)]

    class SOCKET_ADDRESS(ctypes.Structure):
        _fields_ = [("lpSockaddr", ctypes.POINTER(SOCKADDR)), ("iSockaddrLength", ctypes.c_int)]

    class IP_ADAPTER_UNICAST_ADDRESS(ctypes.Structure):
        pass

    IP_ADAPTER_UNICAST_ADDRESS._fields_ = [
        ("Length", wintypes.ULONG),
        ("Flags", wintypes.DWORD),
        ("Next", ctypes.POINTER(IP_ADAPTER_UNICAST_ADDRESS)),
        ("Address", SOCKET_ADDRESS),
        ("PrefixOrigin", ctypes.c_int),
        ("SuffixOrigin", ctypes.c_int),
        ("DadState", ctypes.c_int),
        ("ValidLifetime", wintypes.ULONG),
        ("PreferredLifetime", wintypes.ULONG),
        ("LeaseLifetime", wintypes.ULONG),
        ("OnLinkPrefixLength", ctypes.c_ubyte),
    ]

    class IP_ADAPTER_GATEWAY_ADDRESS(ctypes.Structure):
        pass

    IP_ADAPTER_GATEWAY_ADDRESS._fields_ = [
        ("Length", wintypes.ULONG),
        ("Reserved", wintypes.DWORD),
        ("Next", ctypes.POINTER(IP_ADAPTER_GATEWAY_ADDRESS)),
        ("Address", SOCKET_ADDRESS),
    ]

    class IP_ADAPTER_ADDRESSES(ctypes.Structure):
        pass

    IP_ADAPTER_ADDRESSES._fields_ = [
        ("Length", wintypes.ULONG),
        ("IfIndex", wintypes.DWORD),
        ("Next", ctypes.POINTER(IP_ADAPTER_ADDRESSES)),
        ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.POINTER(IP_ADAPTER_UNICAST_ADDRESS)),
        ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p),
        ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", wintypes.LPWSTR),
        ("Description", wintypes.LPWSTR),
        ("FriendlyName", wintypes.LPWSTR),
        ("PhysicalAddress", ctypes.c_ubyte * 8),
        ("PhysicalAddressLength", wintypes.DWORD),
        ("Flags", wintypes.DWORD),
        ("Mtu", wintypes.DWORD),
        ("IfType", wintypes.DWORD),
        ("OperStatus", ctypes.c_int),
        ("Ipv6IfIndex", wintypes.DWORD),
        ("ZoneIndices", wintypes.DWORD * 16),
        ("FirstPrefix", ctypes.c_void_p),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("FirstWinsServerAddress", ctypes.c_void_p),
        ("FirstGatewayAddress", ctypes.POINTER(IP_ADAPTER_GATEWAY_ADDRESS)),
    ]

    iphlpapi = ctypes.windll.iphlpapi
    size = wintypes.ULONG(16384)
    buf = ctypes.create_string_buffer(size.value)
    gaa_flags = 0x0080  # GAA_FLAG_INCLUDE_GATEWAYS
    ret = iphlpapi.GetAdaptersAddresses(
        socket.AF_INET,
        gaa_flags,
        None,
        ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_ADDRESSES)),
        ctypes.byref(size),
    )
    if ret == 111:  # ERROR_BUFFER_OVERFLOW
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetAdaptersAddresses(
            socket.AF_INET,
            gaa_flags,
            None,
            ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_ADDRESSES)),
            ctypes.byref(size),
        )
    if ret != 0:
        raise OSError(f"GetAdaptersAddresses failed: {ret}")

    rows: list[dict[str, Any]] = []
    ptr = ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_ADDRESSES))
    while ptr:
        a = ptr.contents
        if a.OperStatus == 1:  # IfOperStatusUp
            name = (a.FriendlyName or "").strip()
            desc = (a.Description or "").strip()
            if_type = int(a.IfType)
            gateway = ""
            g = a.FirstGatewayAddress
            while g:
                sa = g.contents.Address.lpSockaddr.contents
                if sa.sa_family == socket.AF_INET:
                    gw_ip = socket.inet_ntoa(bytes((b & 0xFF) for b in sa.sa_data[2:6]))
                    if gw_ip and gw_ip != "0.0.0.0" and not gw_ip.startswith("169.254."):
                        gateway = gw_ip
                        break
                g = g.contents.Next

            u = a.FirstUnicastAddress
            while u:
                sa = u.contents.Address.lpSockaddr.contents
                if sa.sa_family == socket.AF_INET:
                    ip = socket.inet_ntoa(bytes((b & 0xFF) for b in sa.sa_data[2:6]))
                    prefix = int(u.contents.OnLinkPrefixLength)
                    rows.append(
                        {
                            "name": name or desc or "LAN",
                            "description": desc,
                            "ip": ip,
                            "prefix": prefix,
                            "gateway": gateway,
                            "if_type": if_type,
                        }
                    )
                u = u.contents.Next
        ptr = a.Next
    return rows


def _psutil_adapters() -> list[dict[str, Any]]:
    import psutil

    stats = psutil.net_if_stats()
    rows: list[dict[str, Any]] = []
    for iface, addrs in psutil.net_if_addrs().items():
        st = stats.get(iface)
        if st is not None and not st.isup:
            continue
        for a in addrs:
            if a.family != socket.AF_INET:
                continue
            prefix = _netmask_to_prefix(a.netmask)
            rows.append(
                {
                    "name": iface,
                    "description": "",
                    "ip": a.address,
                    "prefix": prefix if prefix is not None else 24,
                    "gateway": "",
                    "if_type": None,
                }
            )
    return rows


def get_local_adapters(
    link_ip_override: str | None = None,
    include_usb_tether: bool = False,
) -> list[dict[str, Any]]:
    """Return usable local LAN IPv4 adapters with names, excluding VPNs and dead NICs."""
    raw_rows: list[dict[str, Any]] = []
    if os.name == "nt":
        try:
            raw_rows = _windows_adapters()
        except Exception as exc:
            log.debug("GetAdaptersAddresses fallback to psutil: %s", exc)
    if not raw_rows:
        try:
            raw_rows = _psutil_adapters()
        except Exception:
            raw_rows = []

    by_ip: dict[str, dict[str, Any]] = {}
    for row in raw_rows:
        name = row["name"]
        desc = row.get("description", "")
        if_type = row.get("if_type")
        ip = row["ip"]
        prefix = row.get("prefix")
        if _is_vpn_or_virtual_adapter(name, desc, if_type):
            continue
        is_usb_tether = _is_usb_tether_adapter(name, desc)
        if is_usb_tether and not include_usb_tether:
            continue
        if not _is_usable_lan_ipv4(ip, prefix):
            continue
        gateway = row.get("gateway", "")
        score = _score_adapter(ip, name, desc, gateway, if_type, is_usb_tether)
        entry = {
            "name": name,
            "description": desc,
            "ip": ip,
            "prefix": prefix if prefix is not None else 24,
            "gateway": gateway,
            "is_usb_tether": is_usb_tether,
            "score": score,
        }
        prev = by_ip.get(ip)
        if prev is None or score > prev["score"]:
            by_ip[ip] = entry

    override = (link_ip_override or "").strip()
    if override and override in by_ip:
        by_ip[override]["score"] = max(by_ip[override]["score"], 1000)

    adapters = list(by_ip.values())
    adapters.sort(key=lambda a: (a["score"], a["ip"]), reverse=True)
    return adapters


def sanitize_adapter_name(name: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f|=]+", " ", name)
    return " ".join(cleaned.split()) or "LAN"


def encode_nics_txt(adapters: list[dict[str, Any]], max_entry_bytes: int = 255) -> str:
    """Pack `ip=name|...` for mDNS TXT without exceeding 255 bytes for `nics=<val>`."""
    budget = max_entry_bytes - len(b"nics=")
    parts: list[str] = []
    used = 0
    for adapter in adapters:
        ip = adapter.get("ip", "")
        if not ip:
            continue
        name = sanitize_adapter_name(adapter.get("name", "LAN"))
        token = f"{ip}={name}"
        sep = 1 if parts else 0
        token_bytes = len(token.encode("utf-8"))
        if used + sep + token_bytes > budget:
            # Trim adapter name gracefully by whole Unicode code points to fit budget.
            prefix_bytes = len(f"{ip}=".encode())
            avail = budget - used - sep - prefix_bytes
            if avail < 2:
                break
            trimmed = ""
            cur = 0
            for ch in name:
                ch_len = len(ch.encode("utf-8"))
                if cur + ch_len > avail:
                    break
                trimmed += ch
                cur += ch_len
            if not trimmed.strip():
                break
            token = f"{ip}={trimmed.strip()}"
            token_bytes = len(token.encode("utf-8"))
        parts.append(token)
        used += sep + token_bytes
    return "|".join(parts)


def parse_nics_txt(raw: str) -> list[dict[str, str]]:
    """Decode a `nics` TXT string into `[{'ip': ..., 'name': ...}]`."""
    out: list[dict[str, str]] = []
    for item in raw.split("|"):
        if "=" not in item:
            continue
        ip, name = item.split("=", 1)
        ip = ip.strip()
        name = name.strip() or "LAN"
        if _is_usable_lan_ipv4(ip):
            out.append({"ip": ip, "name": name})
    return out


def build_txt(
    config: Config,
    caps: list[str],
    adapters: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    nic_list = get_local_adapters(config.link_ip) if adapters is None else adapters
    props = {
        "ver": "1",
        "udp": str(config.udp_port),
        "dev": config.device_id,
        "caps": ",".join(caps),
        "psk": "1" if config.psk_hex else "0",
    }
    nics = encode_nics_txt(nic_list)
    if nics:
        props["nics"] = nics
    return props


def parse_txt(props: dict) -> dict:
    out: dict = {}
    for key, value in props.items():
        k = key.decode() if isinstance(key, bytes) else str(key)
        v = value.decode() if isinstance(value, bytes) else str(value)
        out[k] = v
    return out


class MdnsDiscovery:
    """Advertises the PC daemon and browses for phones announcing the same service type."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._zc: Zeroconf | None = None
        self._info: ServiceInfo | None = None
        self._browser: ServiceBrowser | None = None
        self._registered = False
        self._last_adapters_key: list[tuple[str, str]] = []
        self.peers: dict[str, DiscoveredPeer] = {}
        self.on_peer = None

    def start(self) -> None:
        adapters = get_local_adapters(self._config.link_ip)
        lan_ips = [a["ip"] for a in adapters]
        self._last_adapters_key = [(a["name"], a["ip"]) for a in adapters]
        try:
            self._zc = Zeroconf(interfaces=lan_ips) if lan_ips else Zeroconf()
        except Exception as exc:
            log.warning("Zeroconf LAN interface bind failed (%s); falling back to default", exc)
            self._zc = Zeroconf()

        caps = [k for k, v in self._config.plugins.items() if v]
        adv_ips = lan_ips or [effective_link_ip(self._config.link_ip)]
        self._info = ServiceInfo(
            MDNS_TYPE,
            f"{self._config.instance_name}.{MDNS_TYPE}",
            addresses=[socket.inet_aton(ip) for ip in adv_ips],
            port=self._config.tcp_port,
            properties=build_txt(self._config, caps, adapters=adapters),
            server=f"southbridge-pc.{MDNS_TYPE}",
        )
        try:
            self._zc.register_service(self._info)
            self._registered = True
            summary = ", ".join(f"{a['name']}={a['ip']}" for a in adapters) or adv_ips[0]
            log.info(
                "mDNS advertised as %r on port %d (%s)",
                self._config.instance_name,
                self._config.tcp_port,
                summary,
            )
        except Exception as exc:
            log.warning("mDNS advertise failed (browsing only): %s", exc)
        try:
            self._browser = ServiceBrowser(self._zc, MDNS_TYPE, handlers=[self._on_service])
        except Exception as exc:
            log.warning("mDNS browse failed: %s", exc)

    def refresh_if_changed(self) -> bool:
        """Re-register mDNS on the current LAN adapters if interfaces or IPs changed."""
        if self._zc is None:
            return False
        adapters = get_local_adapters(self._config.link_ip)
        current_key = [(a["name"], a["ip"]) for a in adapters]
        if current_key == self._last_adapters_key:
            return False
        log.info("LAN adapters changed (%s -> %s); refreshing mDNS", self._last_adapters_key, current_key)
        self.stop()
        self.start()
        return True

    def stop(self) -> None:
        zc, self._zc = self._zc, None
        if zc is None:
            return
        if self._registered and self._info is not None:
            try:
                zc.unregister_service(self._info)
            except Exception as exc:
                log.debug("mDNS unregister skipped: %s", exc)
        self._registered = False
        self._info = None
        try:
            zc.close()
        except Exception as exc:
            log.debug("mDNS close skipped: %s", exc)

    def _on_service(
        self,
        zeroconf: Zeroconf,
        service_type: str | None = None,
        name: str = "",
        **kwargs,
    ) -> None:
        type_ = service_type or kwargs.get("type_") or MDNS_TYPE
        try:
            info = zeroconf.get_service_info(type_, name)
        except Exception as exc:
            log.debug("mDNS service info failed for %s: %s", name, exc)
            return
        if info is None:
            return
        txt = parse_txt(info.properties)
        device_id = txt.get("dev", name)
        if device_id == self._config.device_id:
            return
        candidates = [ip for ip in info.parsed_addresses() if _is_usable_lan_ipv4(ip)]
        txt_adapters = parse_nics_txt(txt.get("nics", ""))
        for item in txt_adapters:
            if item["ip"] not in candidates:
                candidates.append(item["ip"])
        host = candidates[0] if candidates else ""
        if not host and info.server:
            host = info.server.rstrip(".")
        if not host or not info.port:
            return
        peer = DiscoveredPeer(
            device_id=device_id,
            name=name.split(".")[0],
            host=host,
            tcp_port=info.port,
            udp_port=int(txt.get("udp", "0")),
            caps=txt.get("caps", "").split(",") if txt.get("caps") else [],
            adapters=txt_adapters,
        )
        peer.last_seen = time.monotonic()
        self.peers[device_id] = peer
        log.info("discovered peer %s at %s:%d", peer.name, host, info.port)
        if self.on_peer:
            self.on_peer(peer)


def _is_local_ipv4(ip: str) -> bool:
    """True when `ip` currently belongs to one of this machine's interfaces."""
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and addr.address == ip:
                    return True
        return False
    except Exception:
        return True


def effective_link_ip(link_ip: str) -> str:
    """The address to advertise / show: the user override only while it still
    belongs to a usable local LAN adapter on this machine."""
    override = (link_ip or "").strip()
    if override and any(a["ip"] == override for a in get_local_adapters()):
        return override
    return _primary_ipv4()


def _primary_ipv4() -> str:
    adapters = get_local_adapters()
    if adapters:
        return adapters[0]["ip"]
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))
            res = s.getsockname()[0]
            if _is_usable_lan_ipv4(res):
                return res
        finally:
            s.close()
    except OSError:
        pass
    return "127.0.0.1"


def _is_private_172(ip: str) -> bool:
    """172.16.0.0-172.31.255.255 is the private 172 block; 172.32+ is public."""
    parts = ip.split(".")
    if len(parts) != 4 or parts[0] != "172":
        return False
    try:
        second = int(parts[1])
    except ValueError:
        return False
    return 16 <= second <= 31


def get_all_lan_ips(link_ip_override: str | None = None) -> list[str]:
    """Return every usable LAN IPv4 on this machine, best first."""
    adapters = get_local_adapters(link_ip_override)
    if adapters:
        return [a["ip"] for a in adapters]
    return [effective_link_ip(link_ip_override or "")]
