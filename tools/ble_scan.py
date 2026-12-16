"""CLI BLE scanner and GATT inspector for DM58 / GloryFitPro watches."""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict, dataclass
from typing import Any

from bleak import BleakClient, BleakScanner

KNOWN_SERVICE_NAMES: dict[str, str] = {
    "000055ff-0000-1000-8000-00805f9b34fb": "GloryFitPro CMD Service (0x55ff)",
    "000056ff-0000-1000-8000-00805f9b34fb": "GloryFitPro DATA Service (0x56ff)",
    "000035f1-0000-1000-8000-00805f9b34fb": "GloryFitPro CMD Write (0x35f1)",
    "000035f2-0000-1000-8000-00805f9b34fb": "GloryFitPro CMD Notify (0x35f2)",
    "000034f1-0000-1000-8000-00805f9b34fb": "GloryFitPro DATA Write (0x34f1)",
    "000034f2-0000-1000-8000-00805f9b34fb": "GloryFitPro DATA Notify (0x34f2)",
    "00001800-0000-1000-8000-00805f9b34fb": "Generic Access",
    "00001801-0000-1000-8000-00805f9b34fb": "Generic Attribute",
    "0000180a-0000-1000-8000-00805f9b34fb": "Device Information",
    "0000180f-0000-1000-8000-00805f9b34fb": "Battery Service",
}


@dataclass
class DiscoveredDevice:
    """Summary of an advertised BLE peripheral."""

    name: str
    address: str
    rssi: int | None
    service_uuids: list[str]
    manufacturer_data: dict[str, str]


async def scan_devices(timeout: float = 6.0, filter_text: str | None = None) -> list[DiscoveredDevice]:
    """Scan nearby BLE devices and optionally filter by name or address."""
    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    results: list[DiscoveredDevice] = []
    needle = filter_text.lower() if filter_text else None

    for address, (device, adv) in discovered.items():
        name = adv.local_name or device.name or "(sin nombre)"
        if needle and needle not in name.lower() and needle not in address.lower():
            continue
        mfg = {f"0x{k:04x}": v.hex() for k, v in (adv.manufacturer_data or {}).items()}
        results.append(
            DiscoveredDevice(
                name=name,
                address=address,
                rssi=adv.rssi,
                service_uuids=list(adv.service_uuids or []),
                manufacturer_data=mfg,
            )
        )

    results.sort(key=lambda d: d.rssi if d.rssi is not None else -999, reverse=True)
    return results


async def inspect_gatt(address: str, read_values: bool = True) -> dict[str, Any]:
    """Connect to a BLE device and dump all GATT services and characteristics."""
    async with BleakClient(address, timeout=15.0) as client:
        services_out: list[dict[str, Any]] = []
        for service in client.services:
            chars_out: list[dict[str, Any]] = []
            for char in service.characteristics:
                value_hex: str | None = None
                value_utf8: str | None = None
                if read_values and "read" in char.properties:
                    try:
                        raw = await client.read_gatt_char(char.uuid)
                        value_hex = raw.hex()
                        decoded = raw.decode("utf-8", errors="ignore").strip("\x00")
                        if decoded and decoded.isprintable():
                            value_utf8 = decoded
                    except Exception as exc:  # noqa: BLE001 - diagnostic dump should continue
                        value_hex = f"ERR:{exc}"
                chars_out.append(
                    {
                        "uuid": char.uuid,
                        "label": KNOWN_SERVICE_NAMES.get(char.uuid.lower(), char.description),
                        "properties": list(char.properties),
                        "value_hex": value_hex,
                        "value_utf8": value_utf8,
                    }
                )
            services_out.append(
                {
                    "uuid": service.uuid,
                    "label": KNOWN_SERVICE_NAMES.get(service.uuid.lower(), service.description),
                    "characteristics": chars_out,
                }
            )
        return {
            "address": address,
            "mtu_size": client.mtu_size,
            "services": services_out,
        }


def _print_scan(devices: list[DiscoveredDevice]) -> None:
    if not devices:
        print("No se encontraron dispositivos BLE.")
        return
    print(f"Dispositivos encontrados ({len(devices)}):")
    for d in devices:
        uuids = ", ".join(d.service_uuids) if d.service_uuids else "-"
        print(f"  - {d.name:<24} | {d.address} | RSSI={d.rssi} | UUIDs={uuids}")


def _print_gatt(report: dict[str, Any]) -> None:
    print(f"GATT de {report['address']} (MTU={report['mtu_size']}):")
    for svc in report["services"]:
        print(f"\n[Service] {svc['uuid']} ({svc['label']})")
        for ch in svc["characteristics"]:
            props = ", ".join(ch["properties"])
            extra = ""
            if ch["value_utf8"]:
                extra = f" | utf8={ch['value_utf8']!r}"
            elif ch["value_hex"]:
                extra = f" | hex={ch['value_hex']}"
            print(f"  └── {ch['uuid']} ({ch['label']}) [{props}]{extra}")


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Escáner BLE e inspector GATT para DM58")
    sub = parser.add_subparsers(dest="command", required=True)

    scan_p = sub.add_parser("scan", help="Escanear dispositivos BLE cercanos")
    scan_p.add_argument("--timeout", type=float, default=6.0)
    scan_p.add_argument("--filter", type=str, default=None)
    scan_p.add_argument("--json", action="store_true")

    gatt_p = sub.add_parser("inspect", help="Inspeccionar servicios GATT de una MAC")
    gatt_p.add_argument("address", help="Dirección MAC BLE (ej. AA:BB:CC:DD:EE:FF)")
    gatt_p.add_argument("--no-read", action="store_true")
    gatt_p.add_argument("--json", action="store_true")

    args = parser.parse_args()
    if args.command == "scan":
        devices = await scan_devices(timeout=args.timeout, filter_text=args.filter)
        if args.json:
            print(json.dumps([asdict(d) for d in devices], indent=2, ensure_ascii=False))
        else:
            _print_scan(devices)
    elif args.command == "inspect":
        report = await inspect_gatt(args.address, read_values=not args.no_read)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            _print_gatt(report)


if __name__ == "__main__":
    asyncio.run(_main())
