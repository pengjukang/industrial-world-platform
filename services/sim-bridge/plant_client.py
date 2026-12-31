"""
Reads live signals from a plant's OPC UA server. It can only read.

Nothing in this file writes a value, calls a method or changes the server in another way,
and test_plant.py checks that. All signals are fetched with one read request at a time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asyncua import Client, ua
from asyncua.crypto import security_policies
from asyncua.crypto.cert_gen import setup_self_signed_certificate
from cryptography.x509.oid import ExtendedKeyUsageOID

from coils import LIMITS

logger = logging.getLogger("uvicorn.error")
logging.getLogger("asyncua").setLevel(logging.CRITICAL)  # connection trouble is reported here, once

# How the simulated PLC (plc_sim.py) names itself, so that its values are never taken for real ones.
SIMULATED_PLC = "urn:forgeworld:simulated-plc"
TIMEOUT_SEC = 3.0
RETRY_SEC = 5.0

STANDS = range(1, 8)
ZONES = ("preheat", "heat1", "heat2", "soak")

# Every signal the twin can use, with its unit. "bool" is on/off, "text" is any text or number.
TAGS: dict[str, str] = {
    **{f"furnace.{zone}.{kind}": "°C" for zone in ZONES for kind in ("temp", "setpoint")},
    "descaler.spray": "bool",
    "scale_breaker.spray": "bool",
    "rougher.force": "MN",
    "rougher.speed": "m/s",
    "rougher.thickness": "mm",
    "rougher.temp": "°C",
    "rougher.pass": "count",
    "rougher.metal_in": "bool",
    "coilbox.occupied": "bool",
    "coilbox.temp": "°C",
    **{f"f{i}.{name}": unit for i in STANDS for name, unit in
       (("force", "MN"), ("speed", "m/s"), ("power", "MW"), ("metal_in", "bool"))},
    **{f"looper{i}.{name}": unit for i in range(1, 7) for name, unit in
       (("angle", "deg"), ("tension", "MPa"))},
    "finishing.entry_temp": "°C",
    "finishing.thickness": "mm",
    "finishing.temp": "°C",
    **{f"runout.bank{i}.flow": "%" for i in range(1, 13)},
    "runout.temp": "°C",
    "coiler.speed": "m/s",
    "coiler.tension": "MPa",
    "coiler.diameter": "mm",
    "coiler.coiling": "bool",
    "order.coil": "text",
    "order.grade": "text",
    "order.slab_thickness": "mm",
    "order.thickness": "mm",
    "order.width": "mm",
    "order.fdt_target": "°C",
    "order.ct_target": "°C",
    "line.running": "bool",
}

# Other units a plant may use, as (factor, offset) to the unit above.
CONVERSIONS: dict[str, dict[str, tuple[float, float]]] = {
    "°C": {"K": (1, -273.15), "°F": (5 / 9, -160 / 9)},
    "MN": {"kN": (1e-3, 0), "N": (1e-6, 0), "t": (9.80665e-3, 0)},
    "m/s": {"m/min": (1 / 60, 0), "mm/s": (1e-3, 0)},
    "mm": {"m": (1e3, 0), "um": (1e-3, 0), "µm": (1e-3, 0)},
    "MW": {"kW": (1e-3, 0), "W": (1e-6, 0)},
    "MPa": {"N/mm2": (1, 0), "kPa": (1e-3, 0)},
    "deg": {"rad": (180 / math.pi, 0)},
}

POLICIES = {
    "Basic256Sha256": security_policies.SecurityPolicyBasic256Sha256,
    "Aes128Sha256RsaOaep": security_policies.SecurityPolicyAes128Sha256RsaOaep,
    "Aes256Sha256RsaPss": security_policies.SecurityPolicyAes256Sha256RsaPss,
}


class PlantConfigError(ValueError):
    """The settings file is missing or wrong. The message is meant for the user."""


@dataclass
class Signal:
    node: str
    unit: str
    factor: float
    offset: float

    def convert(self, value: Any) -> Any:
        """The value in the twin's unit, or None when it is not usable."""
        if self.unit == "text":
            text = "" if value is None else str(value).strip()
            return text or None
        if isinstance(value, (list, tuple)) or not isinstance(value, (bool, int, float)):
            return None
        if self.unit == "bool":
            return bool(value)
        number = value * self.factor + self.offset
        return number if math.isfinite(number) else None


@dataclass
class PlantConfig:
    endpoint: str
    signals: dict[str, Signal]
    folder: Path
    interval_sec: float = 0.5
    security: str = "none"
    user: str | None = None
    geometry: dict[str, float] = field(default_factory=dict)
    coil_limits: dict[str, dict[str, float]] | None = None

    @property
    def password_file(self) -> Path:
        return self.folder / "plant_password"


# Sizes no signal gives. They are only used to estimate where the steel is.
GEOMETRY = {"slab_length_m": 10.0, "stand_spacing_m": 5.5, "runout_length_m": 120.0, "mandrel_mm": 762.0}


def _signal(tag: str, entry: Any) -> Signal | None:
    if not isinstance(entry, dict) or not isinstance(entry.get("node", ""), str):
        raise PlantConfigError(f'{tag}: expected {{"node": "ns=2;s=...", "unit": "..."}}')
    if unknown := entry.keys() - {"node", "unit", "scale"}:
        raise PlantConfigError(f"{tag}: unknown setting {', '.join(sorted(unknown))}")
    node = entry.get("node", "").strip()
    if not node:
        return None  # the plant does not have this one
    try:
        if not node.startswith("nsu="):
            ua.NodeId.from_string(node)
    except (ua.UaError, ValueError) as exc:
        raise PlantConfigError(f"{tag}: '{node}' is not an OPC UA address") from exc
    unit, given, scale = TAGS[tag], entry.get("unit", TAGS[tag]), entry.get("scale", 1)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale == 0:
        raise PlantConfigError(f"{tag}: scale must be a number other than 0")
    conversions = {unit: (1, 0), **CONVERSIONS.get(unit, {})}
    if given not in conversions:
        raise PlantConfigError(f"{tag}: unknown unit '{given}'. Use {', '.join(conversions)}")
    factor, offset = conversions[given]
    return Signal(node, unit, scale * factor, offset)


def _coil_limits(raw: Any) -> dict[str, dict[str, float]] | None:
    """How far a coil may be off target, when the plant's own limits are given."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or raw.keys() != LIMITS.keys() or not all(
        isinstance(limit, dict) and limit.keys() == {"marginal", "reject"}
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in limit.values())
        and 0 < limit["marginal"] <= limit["reject"] < 1e4
        for limit in raw.values()
    ):
        raise PlantConfigError(
            f'coil_limits needs {", ".join(LIMITS)}, each like {{"marginal": 0.02, "reject": 0.05}}'
        )
    return raw


def load_config(path: Path) -> PlantConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PlantConfigError(
            "Plant data is not set up yet. Copy services/sim-bridge/plant.example.json to "
            "services/sim-bridge/data/plant.json and fill in your plant's addresses"
        ) from None
    except (OSError, ValueError) as exc:
        raise PlantConfigError(f"Could not read {path.name}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("tags"), dict):
        raise PlantConfigError(f"{path.name}: 'tags' is missing")
    if unknown := raw.keys() - {"endpoint", "security", "user", "interval_ms", "geometry", "coil_limits", "tags"}:
        raise PlantConfigError(f"{path.name}: unknown setting {', '.join(sorted(unknown))}")
    endpoint = raw.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith("opc.tcp://"):
        raise PlantConfigError("endpoint must look like opc.tcp://server:4840")
    if "@" in endpoint:
        raise PlantConfigError("Do not put a login in the endpoint. Use 'user' and the file plant_password")
    if unknown := raw["tags"].keys() - TAGS.keys():
        raise PlantConfigError(f"Unknown tag {', '.join(sorted(unknown))}")
    signals = {tag: s for tag, entry in raw["tags"].items() if (s := _signal(tag, entry))}
    if not signals:
        raise PlantConfigError("No tag has an address yet")
    interval = raw.get("interval_ms", 500)
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not 100 <= interval <= 2000:
        raise PlantConfigError("interval_ms must be between 100 and 2000")
    security, user = raw.get("security", "none"), raw.get("user") or None
    if security != "none" and security not in POLICIES:
        raise PlantConfigError(f"security must be none, {', '.join(POLICIES)}")
    if user is not None and not isinstance(user, str):
        raise PlantConfigError("user must be text")
    if user and security == "none":
        raise PlantConfigError("A login needs an encrypted connection. Set security to Basic256Sha256")
    geometry = raw.get("geometry", {})
    if not isinstance(geometry, dict) or geometry.keys() - GEOMETRY.keys() or not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e5 for v in geometry.values()
    ):
        raise PlantConfigError(f"geometry may have {', '.join(GEOMETRY)}, each above 0")
    return PlantConfig(endpoint, signals, path.parent, interval / 1000, security, user,
                       {**GEOMETRY, **geometry}, _coil_limits(raw.get("coil_limits")))


def _reason(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "no answer"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    return str(exc).split("\n")[0] or type(exc).__name__


class PlantReader:
    """Connects, reads all signals again and again, and connects again after a failure.

    `on_read` gets a value or None for each configured tag, and why the missing ones are missing.
    """

    def __init__(self, config: PlantConfig, on_read: Callable[[dict[str, Any], dict[str, str]], None]) -> None:
        self.config = config
        self.on_read = on_read
        self.problem: str | None = None
        self.simulated = False  # connected to plc_sim.py instead of a plant

    async def run(self) -> None:
        while True:
            try:
                await self._read_until_failure()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # whatever the server or network does, try again
                problem = f"No plant data: {_reason(exc)}"
                if problem != self.problem:
                    logger.warning("%s (%s)", problem, self.config.endpoint)
                self.problem = problem
            await asyncio.sleep(RETRY_SEC)

    async def _read_until_failure(self) -> None:
        client = Client(self.config.endpoint, timeout=TIMEOUT_SEC)
        client.name = client.description = "ForgeWorld (read only)"
        client.application_uri = "urn:forgeworld:twin"
        remember = await self._secure(client)
        if self.config.user:
            client.set_user(self.config.user)
            client.set_password(self._password())
        try:
            await asyncio.wait_for(client.connect(), 4 * TIMEOUT_SEC)
            if remember:
                self._server_certificate.write_bytes(remember)
            self.simulated = SIMULATED_PLC in await client.get_namespace_array()
            nodes, unknown = await self._nodes(client)
            loop = asyncio.get_running_loop()
            due = loop.time()
            while True:
                results = await asyncio.wait_for(
                    client.uaclient.read_attributes(list(nodes.values()), ua.AttributeIds.Value), TIMEOUT_SEC
                )
                values: dict[str, Any] = dict.fromkeys(self.config.signals)
                missing = dict(unknown)
                for tag, result in zip(nodes, results, strict=True):
                    status = result.StatusCode
                    if status is not None and not status.is_good():
                        missing[tag] = status.name
                        continue
                    value = self.config.signals[tag].convert(result.Value.Value if result.Value else None)
                    values[tag] = value
                    # An empty text is an answer, such as no coil number between two strips.
                    if value is None and self.config.signals[tag].unit != "text":
                        missing[tag] = "no usable value"
                if self.problem:
                    logger.info("Plant data is back")
                self.problem = None
                self.on_read(values, missing)
                due = max(due + self.config.interval_sec, loop.time())
                await asyncio.sleep(due - loop.time())
        finally:
            try:
                await asyncio.wait_for(client.disconnect(), TIMEOUT_SEC)
            except Exception:
                logger.debug("Could not close the plant connection cleanly", exc_info=True)

    async def _nodes(self, client: Client) -> tuple[dict[str, ua.NodeId], dict[str, str]]:
        """The addresses. nsu=<namespace>;s=... stays right when the server renumbers its namespaces."""
        nodes, unknown = {}, {}
        spaces = None
        for tag, signal in self.config.signals.items():
            node = signal.node
            if node.startswith("nsu="):
                spaces = spaces or await client.get_namespace_array()
                space, _, rest = node[4:].partition(";")
                if space not in spaces:
                    unknown[tag] = f"no namespace {space}"
                    continue
                node = f"ns={spaces.index(space)};{rest}"
            nodes[tag] = ua.NodeId.from_string(node)
        if not nodes:
            raise ValueError("none of the namespaces in plant.json exist on the server")
        return nodes, unknown

    # ------------------------------------------------------------ encryption and login

    @property
    def _server_certificate(self) -> Path:
        return self.config.folder / "plant_server.der"

    async def _secure(self, client: Client) -> bytes | None:
        """Encrypt the connection. Returns the server's certificate when it was not known before.

        As with SSH, the first certificate is remembered and another one is refused later.
        """
        if self.config.security == "none":
            return None
        policy = POLICIES[self.config.security]
        key, certificate = self.config.folder / "plant_client.pem", self.config.folder / "plant_client.der"
        await setup_self_signed_certificate(
            key, certificate, client.application_uri, "forgeworld",
            [ExtendedKeyUsageOID.CLIENT_AUTH], {"commonName": "ForgeWorld (read only)"},
        )
        os.chmod(key, 0o600)
        mode = ua.MessageSecurityMode.SignAndEncrypt
        endpoints = await client.connect_and_get_server_endpoints()
        offered = Client.find_endpoint(endpoints, mode, policy.URI).ServerCertificate
        if not offered:
            raise ValueError("the server has no certificate")
        known = self._server_certificate.read_bytes() if self._server_certificate.exists() else None
        if known and known != offered:
            raise ValueError(
                "the server's certificate has changed. If the plant confirms this, delete data/plant_server.der"
            )
        await client.set_security(policy, certificate, key, server_certificate=offered, mode=mode)
        return None if known else offered

    def _password(self) -> str:
        try:
            return self.config.password_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise ValueError("put the password in data/plant_password") from None
