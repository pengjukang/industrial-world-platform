import ast
import asyncio
import json
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from asyncua import Client, Server, ua
from asyncua.crypto.cert_gen import setup_self_signed_certificate
from asyncua.crypto.permission_rules import SimpleRoleRuleset, User, UserRole
from asyncua.server.internal_session import InternalSession
from cryptography.x509.oid import ExtendedKeyUsageOID
from fastapi import HTTPException

import main
import plant_client
from plant import PlantAdapter, StripTracker, plant_coils, snapshot
from plant_client import GEOMETRY, TAGS, PlantConfigError, load_config
from plant_coils import CoilRecorder
from plc_sim import EXAMPLE, Plc, plc_values
from twin import TWIN_DIR, build_frame

SAMPLE = json.loads((TWIN_DIR / "snapshot.sample.json").read_text())
WORLD = "es_hsm_v31"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def settings(**changes) -> dict:
    return {**json.loads(EXAMPLE.read_text(encoding="utf-8")), **changes}


def view(values: dict, tracker: StripTracker | None = None) -> dict:
    tracker = tracker or StripTracker(GEOMETRY)
    tracker.update(values, 0)
    return build_frame(snapshot(values, tracker, GEOMETRY), WORLD)


class ReadOnlyTest(unittest.TestCase):
    def test_the_client_has_no_code_that_changes_the_server(self) -> None:
        allowed = {"write_bytes"}  # the server's certificate, into a local file
        for module in ("plant_client.py", "plant.py"):
            tree = ast.parse(Path(__file__).with_name(module).read_text(encoding="utf-8"))
            used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} - allowed
            for name in used:
                self.assertNotRegex(name, r"write|call_|set_value|set_attr|add_|delete|subscri|history", module)


class SettingsTest(unittest.TestCase):
    def load(self, raw) -> plant_client.PlantConfig:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "plant.json"
            path.write_text(raw if isinstance(raw, str) else json.dumps(raw))
            return load_config(path)

    def test_the_example_has_every_tag(self) -> None:
        self.assertEqual(len(TAGS), 86)
        self.assertEqual(self.load(settings()).signals.keys(), TAGS.keys())

    def test_units_are_converted(self) -> None:
        def convert(tag, value, **entry):
            return self.load(settings(tags={tag: {"node": "ns=2;s=A", **entry}})).signals[tag].convert(value)

        self.assertAlmostEqual(convert("f1.force", 21500, unit="kN"), 21.5)
        self.assertAlmostEqual(convert("f1.speed", 600, unit="m/min"), 10)
        self.assertAlmostEqual(convert("runout.temp", 1022, unit="°F"), 550)
        self.assertAlmostEqual(convert("finishing.thickness", 2004, unit="mm", scale=0.001), 2.004)
        self.assertIs(convert("line.running", 1), True)
        self.assertEqual(convert("order.coil", 4711), "4711")
        for bad in (float("nan"), "12", None, [1.0]):
            self.assertIsNone(convert("f1.force", bad))

    def test_the_plants_coil_limits(self) -> None:
        limits = {n: {"marginal": 1, "reject": 2} for n in ("thickness_mm", "fdt_c", "ct_c")}
        self.assertIsNone(self.load(settings()).coil_limits)
        self.assertEqual(self.load(settings(coil_limits=limits)).coil_limits, limits)
        for wrong in ({}, [], {**limits, "ct_c": {"marginal": 3, "reject": 2}}, {**limits, "ct_c": {"marginal": 3}}):
            with self.assertRaisesRegex(PlantConfigError, "coil_limits"):
                self.load(settings(coil_limits=wrong))

    def test_mistakes_are_explained(self) -> None:
        tag = {"f1.force": {"node": "ns=2;s=A"}}
        for raw, reason in (
            ("{", "Could not read"),
            ({}, "'tags' is missing"),
            (settings(endpoint="http://x"), "opc.tcp"),
            (settings(endpoint="opc.tcp://me:secret@x:4840"), "Do not put a login"),
            (settings(tags={"f8.force": {"node": "ns=2;s=A"}}), "f8.force"),
            (settings(tags={"f1.force": {"node": "F1 force"}}), "not an OPC UA address"),
            (settings(tags={"f1.force": {"node": "ns=2;s=A", "unit": "bar"}}), "unknown unit 'bar'"),
            (settings(tags={"f1.force": {"node": ""}}), "No tag has an address"),
            (settings(tags=tag, interval_ms=1), "interval_ms"),
            (settings(tags=tag, user="viewer"), "needs an encrypted connection"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(PlantConfigError, reason):
                self.load(raw)
        with self.assertRaisesRegex(PlantConfigError, "not set up yet"):
            load_config(Path("/nonexistent/plant.json"))


class PlantFrameTest(unittest.TestCase):
    """The simulated mill, sent through the signals, must come out as it went in."""

    def test_measured_values_arrive_unchanged(self) -> None:
        sim, live = build_frame(SAMPLE, WORLD), view(plc_values(SAMPLE))
        self.assertEqual(live["summary"]["exit_gauge_mm"], sim["summary"]["exit_gauge_mm"])
        self.assertEqual(live["summary"]["exit_gauge_error_um"], sim["summary"]["exit_gauge_error_um"])
        self.assertAlmostEqual(live["summary"]["total_power_mw"], sim["summary"]["total_power_mw"], delta=0.02)
        self.assertEqual(live["summary"]["furnace_temp_c"], sim["summary"]["furnace_temp_c"])
        for i in range(1, 8):
            a, b = live["equipment"][f"hsm_f{i}"], sim["equipment"][f"hsm_f{i}"]
            for key in ("force_kn", "speed_ms", "tension_mpa"):
                self.assertEqual(a.get(key), b.get(key), f"f{i} {key}")
        self.assertEqual(live["tags"]["hsm.fdt"], sim["tags"]["hsm.fdt"])
        self.assertEqual(live["alarms"], [])

    def test_unmeasured_values_stay_empty(self) -> None:
        live = view(plc_values(SAMPLE))
        self.assertNotIn("temp_c", live["equipment"]["hsm_f3"])
        self.assertIsNone(live["process"]["production"])
        self.assertTrue(all(b["temp_c"] is None for b in live["process"]["runout"]["banks"]))

    def test_no_signals_at_all_gives_an_empty_mill(self) -> None:
        live = view(dict.fromkeys(TAGS))
        self.assertEqual(live["tags"], {})
        self.assertEqual({k: v for k, v in live["summary"].items() if v}, {})
        json.dumps(live, allow_nan=False)

    def test_any_single_signal_may_be_missing(self) -> None:
        values = plc_values(SAMPLE)
        for tag in TAGS:
            with self.subTest(tag=tag):
                json.dumps(view({**values, tag: None}), allow_nan=False)
        for world in main.twin.world_ids:
            build_frame(snapshot(values, StripTracker(GEOMETRY), GEOMETRY), world)

    def test_idle_sensors_are_not_shown_as_measurements(self) -> None:
        idle = {tag: "" if unit == "text" else False if unit == "bool" else 0.0 for tag, unit in TAGS.items()}
        live = view(idle)
        self.assertIsNone(live["summary"]["exit_gauge_mm"])
        self.assertNotIn("hsm.fdt", live["tags"])
        self.assertNotIn("hsm.ct", live["tags"])

    def test_thickness_between_stands_follows_the_speeds(self) -> None:
        values = dict.fromkeys(TAGS) | {f"f{i}.metal_in": True for i in range(1, 8)}
        values |= {f"f{i}.speed": float(i) for i in range(1, 8)} | {"finishing.thickness": 2.0}
        exits = [s["exit_mm"] for s in view(values)["process"]["finishing"]["stands"]]
        self.assertEqual(exits, [14, 7, 4.667, 3.5, 2.8, 2.333, 2])


class TrackerTest(unittest.TestCase):
    def test_a_strip_passes_through_the_line(self) -> None:
        tracker, speed, dt = StripTracker(GEOMETRY), 5.0, 0.5
        spacing, length = 5.5, 200.0
        for step in range(200):
            head = step * dt * speed
            tail = head - length
            at = lambda x: tail < x <= head  # noqa: E731, B023
            values = {f"f{i + 1}.metal_in": at(i * spacing) for i in range(7)}
            # A stand that has lost the strip may already stand still.
            values |= {f"f{i + 1}.speed": speed if at(i * spacing) else 0.0 for i in range(7)} | {"coiler.speed": speed}
            values["coiler.coiling"] = at(7 * spacing + 120)
            tracker.update(values, dt)
            if 0 < head < 38:
                self.assertAlmostEqual(tracker.head, head, delta=speed * dt)
            if 0 < tail < 33:
                self.assertAlmostEqual(tracker.tail, tail, delta=2 * speed * dt)
            if 39 < head < 155:
                self.assertAlmostEqual(tracker.rot_head, head - 38.5, delta=2 * speed * dt)
            if 36 < tail < 155:
                self.assertAlmostEqual(tracker.rot_tail, tail - 38.5, delta=2 * speed * dt)
        self.assertIsNone(tracker.head)
        self.assertIsNone(tracker.rot_head)

    def test_a_reversing_pass_moves_the_bar_both_ways(self) -> None:
        tracker = StripTracker(GEOMETRY)
        base = dict.fromkeys(TAGS) | {"order.slab_thickness": 250.0, "rougher.thickness": 200.0}

        def position(**signals):
            values = base | signals
            tracker.update(values, 1)
            return tracker.rougher_position(values, tracker.bar_length(values))

        def run(number, speed):
            signals = {"rougher.pass": number, "rougher.speed": speed}
            return [position(**signals, **{"rougher.metal_in": i < 5}) for i in range(6)]

        forward, back = run(1, 2.0), run(2, -2.0)
        self.assertEqual(forward, sorted(forward))
        self.assertEqual(back, sorted(back, reverse=True))
        self.assertLess(forward[0], 0.5)
        self.assertGreater(forward[-1], 0.5)


class CoilTest(unittest.TestCase):
    """Strips with a thickness and temperatures that depend only on the place along the strip."""

    SPEED, LENGTH, RUNOUT = 10.0, 600.0, 120.0
    thickness = staticmethod(lambda at: 2 + at / 10000)
    coiling = staticmethod(lambda at: 550 + at / 20)

    def roll(self, heads: dict[str, float], until: float, start: float = 0.0, dt: float = 0.5, change=None) -> list:
        """Roll strips whose heads enter F7 at the given times. Returns the finished coils."""
        recorder, coils = CoilRecorder(GEOMETRY), []
        for step in range(int(start / dt), int(until / dt)):
            t = step * dt
            at_f7 = {n: (t - head) * self.SPEED for n, head in heads.items()}
            in_f7 = next((n for n, at in at_f7.items() if 0 <= at < self.LENGTH), None)
            coiled = next((at - self.RUNOUT for at in at_f7.values() if 0 <= at - self.RUNOUT < self.LENGTH), None)
            values = {
                "f7.metal_in": in_f7 is not None, "f7.speed": self.SPEED, "coiler.speed": self.SPEED,
                "finishing.thickness": self.thickness(at_f7[in_f7]) if in_f7 else 0.0,
                "finishing.temp": 880.0 if in_f7 else 0.0,
                "coiler.coiling": coiled is not None,
                "runout.temp": self.coiling(coiled) if coiled is not None else 0.0,
                "order.coil": in_f7 or "", "order.grade": "50W800", "order.width": 1250.0,
                "order.thickness": 2.0, "order.fdt_target": 880.0, "order.ct_target": 560.0,
            }
            if change:
                change(t, values)
            if coil := recorder.update(values, dt):
                coils.append(coil)
        self.recorder = recorder
        return coils

    def check(self, coil: dict, holes: int = 0) -> None:
        self.assertAlmostEqual(coil["length_m"], self.LENGTH, delta=2 * self.SPEED * 0.5)
        spacing = coil["spacing_m"]
        for name, expected, slope in (("thickness_mm", self.thickness, 1 / 10000), ("ct_c", self.coiling, 1 / 20)):
            values = coil["profile"][name]
            self.assertEqual(len(values), len(coil["profile"]["fdt_c"]))
            self.assertLessEqual(values[1:-2].count(None), holes)
            for i, value in enumerate(values[1:-2], 1):
                if value is None:
                    continue
                self.assertAlmostEqual(value, expected(i * spacing), delta=12 * slope, msg=f"{name} {i}")

    def test_readings_belong_to_their_place_on_the_strip(self) -> None:
        coil, = self.roll({"A-17/3": 5}, until=100)
        self.check(coil)
        self.assertEqual((coil["coil"], coil["grade"], coil["width_mm"]), ("A-17/3", "50W800", 1250))
        self.assertEqual(coil["targets"], {"thickness_mm": 2, "fdt_c": 880, "ct_c": 560})
        self.assertIsNone(coil["weight_t"])  # not measured

    def test_the_next_strip_may_be_in_f7_while_the_last_is_coiled(self) -> None:
        coils = self.roll({"1": 5, "2": 5 + 66, "3": 5 + 132}, until=230)
        self.assertEqual([c["coil"] for c in coils], ["1", "2", "3"])
        for coil in coils:
            self.check(coil)

    def test_a_strip_that_was_not_seen_from_its_head_is_left_out(self) -> None:
        for start in (30, 68, 74):  # in F7 and on the coiler, only on the coiler, and just before its end
            with self.subTest(start=start):
                coils = self.roll({"1": 5, "2": 85}, start=start, until=180)
                self.assertEqual([c["coil"] for c in coils], ["2"])
                self.check(coils[0])

    def test_a_strip_that_never_reaches_the_coiler_is_not_a_coil(self) -> None:
        def cobble(t, values):
            if t < 85:
                values["coiler.coiling"] = False

        coils = self.roll({"1": 5, "2": 85}, until=180, change=cobble)
        self.assertEqual([c["coil"] for c in coils], ["2"])
        self.check(coils[0])

    def test_flickering_signals_do_not_split_a_coil(self) -> None:
        def flicker(t, values):
            if t in (20, 50):
                values["f7.metal_in"] = values["coiler.coiling"] = False
            if t == 40:
                values.update(dict.fromkeys(("f7.metal_in", "f7.speed", "coiler.coiling")))
            if t == 71:
                values["coiler.coiling"] = False

        coil, = self.roll({"1": 5}, until=100, change=flicker)
        self.check(coil, holes=3)  # one for each read without a signal

    def test_missing_signals_stay_empty(self) -> None:
        def without(*tags):
            return lambda t, values: [values.pop(tag) for tag in tags]

        coil, = self.roll({"1": 5}, until=100, change=without("runout.temp", "order.ct_target", "order.coil"))
        self.assertEqual(set(coil["profile"]["ct_c"]), {None})
        self.assertEqual((coil["coil"], coil["targets"]["ct_c"]), (None, None))
        for tag in ("f7.metal_in", "f7.speed", "coiler.coiling"):
            self.assertEqual(self.roll({"1": 5, "2": 85, "3": 165, "4": 245, "5": 325}, until=420, change=without(tag)), [])
            self.assertLessEqual(len(self.recorder.strips), 3)

    def test_lines_have_no_holes_at_full_speed(self) -> None:
        for dt in (0.1, 0.5, 2.0):
            coil, = self.roll({"1": 6}, until=100, dt=dt)
            self.assertNotIn(None, coil["profile"]["thickness_mm"][1:-1], dt)


async def until(condition, seconds=8.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("did not happen in time")
        await asyncio.sleep(0.02)


class Viewers:
    """Accepts one login, so the test does not depend on any real one."""

    def get_user(self, iserver, username=None, password=None, certificate=None):
        return User(role=UserRole.User) if (username, password) == ("viewer", "test-only") else None


class SecurePlc(Plc):
    def __init__(self, endpoint: str, folder: Path) -> None:
        super().__init__(endpoint)
        self.folder = folder
        self.server = Server(user_manager=Viewers())

    async def setup(self) -> None:
        key, certificate = self.folder / "key.pem", self.folder / "certificate.der"
        await setup_self_signed_certificate(
            key, certificate, "urn:freeopcua:python:server", "127.0.0.1",
            [ExtendedKeyUsageOID.SERVER_AUTH], {"commonName": "test plc"},
        )
        await self.server.load_certificate(str(certificate))
        await self.server.load_private_key(str(key))
        self.server.set_security_policy(
            [ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt], permission_ruleset=SimpleRoleRuleset()
        )
        self.server.set_identity_tokens([ua.UserNameIdentityToken])


class ServerTest(unittest.IsolatedAsyncioTestCase):
    """Against a real OPC UA server on this machine."""

    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.endpoint = f"opc.tcp://127.0.0.1:{free_port()}"
        for name, value in (("RETRY_SEC", 0.2), ("TIMEOUT_SEC", 1.0)):
            patch = mock.patch.object(plant_client, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.changes = 0
        for name in ("write", "call", "add_nodes", "delete_nodes", "create_subscription"):
            original = getattr(InternalSession, name)

            def counted(session, *args, _original=original, **kwargs):
                self.changes += session.name != "Internal"  # the server sets its own clock
                return _original(session, *args, **kwargs)

            patch = mock.patch.object(InternalSession, name, counted)
            patch.start()
            self.addCleanup(patch.stop)

    def plant(self, **changes) -> PlantAdapter:
        path = self.folder / "plant.json"
        path.write_text(json.dumps(settings(endpoint=self.endpoint, interval_ms=100, **changes)))
        plant = PlantAdapter.from_file(path)
        self.addAsyncCleanup(plant.stop)
        plant.start()
        return plant

    async def test_values_arrive_and_nothing_is_written(self) -> None:
        async with Plc(self.endpoint) as plc:
            await plc.publish(plc_values(SAMPLE))
            before = self.changes
            plant = self.plant()
            await until(lambda: "summary" in plant.step(0))
            self.assertEqual(plant.values, plc_values(SAMPLE))
            self.assertEqual(plant.last_frame["signals"], {"good": 86, "total": 86, "missing": {}})
            await plc.publish({"order.coil": ""})  # between two strips
            await asyncio.sleep(1)
            self.assertEqual(plant.step(0)["signals"]["missing"], {})
            for attempt in (lambda: plant.update_controls({"running": False}), plant.reset, plant.clear_faults,
                            plant.inject_disturbance):
                with self.assertRaisesRegex(ValueError, "only be viewed"):
                    attempt()
            self.assertEqual(self.changes, before)

            # Prove that the count would have noticed a write.
            await plc.nodes["f1.force"].set_writable()
            async with Client(self.endpoint) as other:
                await other.get_node(plc.nodes["f1.force"].nodeid).write_value(1.0)
            self.assertGreater(self.changes, before)

    async def test_stopping_works_when_a_cancellation_is_swallowed(self) -> None:
        plant, swallowed = self.plant(), 0

        async def stubborn() -> None:
            nonlocal swallowed
            while True:
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    swallowed += 1
                    if swallowed == 2:
                        raise

        await plant.stop()
        plant._task = asyncio.create_task(stubborn())
        await asyncio.sleep(0)
        await asyncio.wait_for(plant.stop(), 5)
        self.assertEqual(swallowed, 2)

    async def test_coils_of_a_simulated_plc_are_kept_apart(self) -> None:
        async with Plc(self.endpoint) as plc:
            coils = plant_coils(self.folder)
            plant = self.plant()
            plant.coils = coils
            await until(lambda: "summary" in plant.step(0))
            self.assertTrue(plant.last_frame["simulated_plc"])
            self.assertIsNone(plant.last_frame["latest_coil"])
            speed = {"f7.speed": 100.0, "coiler.speed": 100.0, "finishing.thickness": 2.01, "order.coil": "7"}
            for change in ({"f7.metal_in": False, "coiler.coiling": False, **speed}, {"f7.metal_in": True},
                           {"coiler.coiling": True}, {"f7.metal_in": False}):
                await plc.publish(change)
                await asyncio.sleep(1.2)
            await plc.publish({"coiler.coiling": False})
            await until(lambda: plant.step(0)["latest_coil"])
        summary, = coils["simulated_plc"].summaries()
        self.assertEqual((summary["coil"], summary["source"]), ("7", "simulated_plc"))
        self.assertEqual(coils["plant"].summaries(), [])
        again = plant_coils(self.folder)
        self.assertEqual(again["simulated_plc"].summaries(), [summary])
        self.assertFalse((self.folder / "plant_coils.jsonl").exists())
        with mock.patch.object(main, "coils", {"simulation": main.twin.history, **again}):
            with mock.patch.object(main, "plant", plant):
                self.assertEqual(main.list_coils(), [summary])
            self.assertEqual(main.list_coils("simulated_plc"), [summary])
            self.assertEqual(main.list_coils("plant"), [])
            self.assertEqual(main.get_coil(summary["key"])["coil"], "7")

    async def test_bad_signals_and_wrong_addresses_stay_empty(self) -> None:
        tags = settings()["tags"]
        tags["f2.force"]["node"] = "ns=2;s=HSM.F2.NoSuchSignal"
        tags["f3.force"]["node"] = "nsu=urn:forgeworld:simulated-plc;s=HSM.F3.Force"
        tags["f4.force"]["node"] = "nsu=urn:elsewhere;s=HSM.F4.Force"
        async with Plc(self.endpoint) as plc:
            await plc.publish(plc_values(SAMPLE))
            await plc.server.write_attribute_value(plc.nodes["finishing.temp"].nodeid, ua.DataValue(
                ua.Variant.from_python(880.0), ua.StatusCode(ua.StatusCodes.BadSensorFailure)))
            await plc.server.write_attribute_value(plc.nodes["runout.temp"].nodeid, ua.DataValue(
                ua.Variant.from_python(550.0), ua.StatusCode(ua.StatusCodes.UncertainLastUsableValue)))
            plant = self.plant(tags=tags)
            await until(lambda: "summary" in plant.step(0))
            frame = plant.last_frame
            self.assertNotIn("hsm.fdt", frame["tags"])
            self.assertNotIn("force_kn", frame["equipment"]["hsm_f2"])
            self.assertIn("force_kn", frame["equipment"]["hsm_f3"])
            self.assertEqual(frame["signals"]["missing"], {
                "finishing.temp": "BadSensorFailure",
                "runout.temp": "UncertainLastUsableValue",
                "f2.force": "BadNodeIdUnknown",
                "f4.force": "no namespace urn:elsewhere",
            })

    async def test_a_lost_connection_is_shown_and_comes_back(self) -> None:
        with mock.patch("plant.STALE_AFTER_SEC", 0.6):
            async with Plc(self.endpoint) as plc:
                await plc.publish(plc_values(SAMPLE))
                plant = self.plant()
                await until(lambda: "summary" in plant.step(0))
            await until(lambda: "waiting" in plant.step(0))
            self.assertNotIn("summary", plant.last_frame)
            await until(lambda: "No plant data" in plant.step(0)["waiting"])
            async with Plc(self.endpoint) as plc:
                await plc.publish({**plc_values(SAMPLE), "f1.force": 12.0})
                await until(lambda: plant.step(0).get("equipment", {}).get("hsm_f1", {}).get("force_kn") == 12000)

    async def test_a_server_that_hangs_is_noticed(self) -> None:
        async def swallow(reader, writer):
            await reader.read()
            writer.close()

        port = int(self.endpoint.rsplit(":", 1)[1])
        server = await asyncio.start_server(swallow, "127.0.0.1", port)
        plant = self.plant()
        await until(lambda: "No plant data" in plant.step(0)["waiting"])
        await plant.stop()
        server.close()

    async def test_encryption_and_login(self) -> None:
        password = self.folder / "plant_password"
        login = {"security": "Basic256Sha256", "user": "viewer"}
        async with SecurePlc(self.endpoint, self.folder) as plc:
            await plc.publish(plc_values(SAMPLE))
            plant = self.plant(**login)
            await until(lambda: "plant_password" in plant.step(0).get("waiting", ""))
            password.write_text("wrong")
            await until(lambda: "BadUserAccessDenied" in plant.step(0).get("waiting", "")
                        or "Identity" in plant.last_frame.get("waiting", "")
                        or "denied" in plant.last_frame.get("waiting", "").lower())
            self.assertFalse((self.folder / "plant_server.der").exists())
            password.write_text("test-only\n")
            await until(lambda: "summary" in plant.step(0))
            await plant.stop()
            self.assertEqual(os.stat(self.folder / "plant_client.pem").st_mode & 0o777, 0o600)

        # Another server at the same address must not get the password.
        (self.folder / "key.pem").unlink()
        (self.folder / "certificate.der").unlink()
        async with SecurePlc(self.endpoint, self.folder) as plc:
            plant = self.plant(**login)
            await until(lambda: "certificate has changed" in plant.step(0).get("waiting", ""))


class SourceSwitchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, value in (("PLANT_FILE", self.folder / "plant.json"), ("SOURCE_FILE", self.folder / "live_source"),
                            ("plant", None), ("sim", main.twin)):
            patch = mock.patch.object(main, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(main.twin, "start")
        self.start = patch.start()
        self.addCleanup(patch.stop)

    async def test_switching_there_and_back(self) -> None:
        with self.assertRaises(HTTPException) as refused:
            await main.select_source("plant")
        self.assertIn("not set up", refused.exception.detail)
        self.assertIs(main.sim, main.twin)

        main.PLANT_FILE.write_text(json.dumps(settings(endpoint=f"opc.tcp://127.0.0.1:{free_port()}")))
        await main.select_source("plant")
        self.assertEqual((main.sim.name, main.sim.last_frame["live_source"]), ("plant", "plant"))
        reply = await main.handle_client_message('{"type": "controls", "patch": {"running": false}}')
        self.assertIn("only be viewed", reply["message"])
        for message in ({"type": "clear_faults"}, {"type": "disturbance", "delta_mm": 1}):
            self.assertIn("only be viewed", (await main.handle_client_message(json.dumps(message)))["message"])

        # Another world and back keeps the plant.
        await main.select_world("tcm5_plant")
        self.assertEqual(main.sim.name, "tcm5")
        await main.select_world(WORLD)
        self.assertEqual(main.sim.name, "plant")
        self.start.assert_called()

        shown = main.sim
        await main.handle_client_message('{"type": "select_source", "source": "simulation"}')
        self.assertIs(main.sim, main.twin)
        self.assertIsNone(shown._task)
        self.assertEqual(main.SOURCE_FILE.read_text(), "simulation")

    async def test_the_choice_survives_a_restart(self) -> None:
        main.PLANT_FILE.write_text(json.dumps(settings(endpoint=f"opc.tcp://127.0.0.1:{free_port()}")))
        main.SOURCE_FILE.write_text("plant")
        with mock.patch.dict(os.environ, FORGEWORLD_START_WORLD=WORLD):
            async with main.lifespan(main.app):
                self.assertEqual(main.sim.name, "plant")


if __name__ == "__main__":
    unittest.main()
