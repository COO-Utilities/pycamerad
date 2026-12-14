"""Unit tests for the Camerad driver, needing neither the extension nor hardware."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import camerad  # noqa: E402
from camerad import Camerad, CameradError, ModuleNotAvailable, OutputStatus  # noqa: E402


class FakeCamera:
    """Records calls and replays canned replies, standing in for the extension."""

    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def _record(self, name, args=""):
        self.calls.append((name, args))
        return self.replies.get(name, "")

    def open(self):
        return self._record("open")

    def close(self):
        return self._record("close")

    def load(self, args=""):
        return self._record("load", args)

    def power(self, args=""):
        return self._record("power", args)

    def exptime(self, args=""):
        return self._record("exptime", args)

    def expose(self, args=""):
        return self._record("expose", args)

    def abort(self, args=""):
        return self._record("abort", args)

    def basename(self, args=""):
        return self._record("basename", args)

    def datacube(self, args=""):
        return self._record("datacube", args)

    def key(self, args=""):
        return self._record("key", args)

    def native(self, args=""):
        return self._record("native", args)

    def instrument_cmd(self, command, args=""):
        self.calls.append((command, args))
        return self.replies.get(command, "")

    def controller_cmd(self, command, args=""):
        self.calls.append((command, args))
        return self.replies.get(command, "")

    def bias(self, args=""):
        return self._record("bias", args)

    def output_status(self):
        return self.replies.get("output_status", [])


class TestLifecycle(unittest.TestCase):
    """Connect, load and power."""

    def test_initialize_runs_open_load_and_power_on(self):
        camera = FakeCamera({"power": "ON"})
        Camerad(camera).initialize()
        self.assertEqual(
            camera.calls,
            [("open", ""), ("load", ""), ("power", "on")],
        )

    def test_power_query_sends_no_argument(self):
        camera = FakeCamera({"power": "ON"})
        self.assertTrue(Camerad(camera).power())
        self.assertEqual(camera.calls, [("power", "")])

    def test_power_off_is_reported_as_false(self):
        camera = FakeCamera({"power": "OFF"})
        self.assertFalse(Camerad(camera).power(False))
        self.assertEqual(camera.calls, [("power", "off")])


class TestExposure(unittest.TestCase):
    """Exposure time and counted exposures."""

    def test_exptime_returns_a_float(self):
        camera = FakeCamera({"exptime": "0.250"})
        self.assertEqual(Camerad(camera).exptime(), 0.25)

    def test_setting_exptime_sends_seconds(self):
        camera = FakeCamera({"exptime": "1.5"})
        Camerad(camera).exptime(1.5)
        self.assertEqual(camera.calls, [("exptime", "1.5")])

    def test_expose_defaults_to_one_frame(self):
        camera = FakeCamera()
        Camerad(camera).expose()
        self.assertEqual(camera.calls, [("expose", "1")])

    def test_expose_sends_the_count(self):
        camera = FakeCamera()
        Camerad(camera).expose(4)
        self.assertEqual(camera.calls, [("expose", "4")])


class TestOutput(unittest.TestCase):
    """Filenames, datacube state, FITS keys and output status."""

    def test_basename_round_trips(self):
        camera = FakeCamera({"basename": "scripted"})
        self.assertEqual(Camerad(camera).basename("scripted"), "scripted")
        self.assertEqual(camera.calls, [("basename", "scripted")])

    def test_datacube_parses_the_reply(self):
        self.assertTrue(Camerad(FakeCamera({"datacube": "true"})).datacube())
        self.assertFalse(Camerad(FakeCamera({"datacube": "false"})).datacube())

    def test_fits_key_is_formatted_with_its_comment(self):
        camera = FakeCamera()
        Camerad(camera).set_fits_key("OBSERVER", "Mike", "who ran it")
        self.assertEqual(camera.calls, [("key", "OBSERVER=Mike//who ran it")])

    def test_output_status_becomes_dataclasses(self):
        camera = FakeCamera({"output_status": [
            {"name": "fits", "frames_written": 3, "frames_dropped": 1,
             "last_written": "/tmp/a.fits"},
        ]})
        self.assertEqual(
            Camerad(camera).output_status(),
            [OutputStatus(name="fits", frames_written=3, frames_dropped=1,
                          last_written="/tmp/a.fits")],
        )

    def test_output_status_carries_the_last_error(self):
        camera = FakeCamera({"output_status": [
            {"name": "fits", "frames_written": 3, "frames_dropped": 0,
             "last_written": "/tmp/a.fits", "last_error": "disk full"},
        ]})
        self.assertEqual(Camerad(camera).output_status()[0].last_error, "disk full")


class CommandError(RuntimeError):
    """Stands in for the extension's CommandError."""

    def __init__(self, text, command, messages):
        super().__init__(text)
        self.command = command
        self.messages = messages


class Failing(FakeCamera):
    """Fails every command with the given error."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def _record(self, name, args=""):
        raise self.error


class TestErrors(unittest.TestCase):
    """Failed commands raise CameradError."""

    def test_command_error_keeps_camerads_detail(self):
        error = CommandError('load failed: opening "x.acf"', "load",
                             [("ArchonController::load_acf", 'opening "x.acf"')])
        with self.assertRaises(CameradError) as raised:
            Camerad(Failing(error)).load("x.acf")
        self.assertEqual(str(raised.exception), 'load failed: opening "x.acf"')
        self.assertEqual(raised.exception.command, "load")
        self.assertEqual(raised.exception.messages,
                         [("ArchonController::load_acf", 'opening "x.acf"')])
        self.assertIs(raised.exception.__cause__, error)

    def test_plain_runtime_error_is_named_after_the_method(self):
        with self.assertRaises(CameradError) as raised:
            Camerad(Failing(RuntimeError("power failed: no detail"))).power(True)
        self.assertIsInstance(raised.exception, RuntimeError)
        self.assertEqual(raised.exception.command, "power")
        self.assertEqual(raised.exception.messages, [])

    def test_camera_is_the_unwrapped_extension_object(self):
        camera = FakeCamera()
        self.assertIs(Camerad(camera).camera, camera)


class TestWarnings(unittest.TestCase):
    """camerad's warnings reach the pycamerad logger."""

    def setUp(self):
        camerad._load_module.cache_clear()
        self.addCleanup(camerad._load_module.cache_clear)

    def test_loading_the_module_routes_its_warnings_to_the_logger(self):
        module = mock.Mock()
        with mock.patch("camerad.importlib.import_module", return_value=module):
            camerad._load_module("camera_interface")
        handler = module.set_warning_handler.call_args.args[0]

        with self.assertLogs("pycamerad", "WARNING") as logs:
            handler("Camera::make_frame_outputs", "FITS output failed to open; skipped")
        self.assertEqual(logs.output, [
            "WARNING:pycamerad:Camera::make_frame_outputs: FITS output failed to open; skipped",
        ])

    def test_a_build_without_the_handler_still_loads(self):
        module = mock.Mock(spec=["Camera"])
        with mock.patch("camerad.importlib.import_module", return_value=module):
            self.assertIs(camerad._load_module("camera_interface"), module)


class TestBuildIdentity(unittest.TestCase):
    """Asserting which build was loaded."""

    def test_require_instrument_accepts_a_match(self):
        with mock.patch("camerad.instrument_name", return_value="hispec_tracking_camera"):
            Camerad(FakeCamera()).require_instrument("hispec_tracking_camera")

    def test_require_instrument_rejects_a_mismatch(self):
        with mock.patch("camerad.instrument_name", return_value="cryoscope"):
            with self.assertRaises(ModuleNotAvailable):
                Camerad(FakeCamera()).require_instrument("hispec_tracking_camera")

    def test_from_config_explains_a_missing_extension(self):
        class Absent(Camerad):
            """Bound to a module name that is never installed."""

            MODULE_NAME = "camera_interface_absent"

        with self.assertRaises(ModuleNotAvailable) as raised:
            Absent.from_config("/tmp/nothing.cfg")
        self.assertIn("camera_interface_absent", str(raised.exception))
        self.assertIn("pip install", str(raised.exception))


class TestModules(unittest.TestCase):
    """Bias, heater and sensor passthroughs."""

    def test_bias_passes_the_command_grammar_through(self):
        fake = FakeCamera({"bias": 'MOD9 chan 2 HVLC V=24.0 LABEL="Output Drain b"\n'})
        camera = Camerad(fake)
        self.assertIn("Output Drain b", camera.bias("9 2"))
        self.assertEqual(("bias", "9 2"), fake.calls[-1])

    def test_bias_strips_the_reply(self):
        camera = Camerad(FakeCamera({"bias": "  MOD9 chan 2 HVLC V=24.0  \n"}))
        self.assertTrue(camera.bias("9 2").endswith("V=24.0"))

    def test_heater_and_sensor_route_through_the_controller(self):
        fake = FakeCamera({"heater": "20.0", "sensor": "100000"})
        camera = Camerad(fake)
        self.assertEqual("20.0", camera.heater("11 A"))
        self.assertEqual(("heater", "11 A"), fake.calls[-1])
        self.assertEqual("100000", camera.sensor("11 A"))
        self.assertEqual(("sensor", "11 A"), fake.calls[-1])

    def test_read_acf_does_not_send_the_load_command(self):
        fake = FakeCamera({"readacf": "ok"})
        self.assertEqual("ok", Camerad(fake).read_acf())
        self.assertEqual([("readacf", "")], fake.calls)

    def test_read_acf_passes_a_named_firmware_through(self):
        fake = FakeCamera()
        Camerad(fake).read_acf("/tmp/other.acf")
        self.assertEqual(("readacf", "/tmp/other.acf"), fake.calls[-1])


if __name__ == "__main__":
    unittest.main()


class TestConfig(unittest.TestCase):
    """Runtime configuration memory reads and writes."""

    def test_one_key_returns_its_value(self):
        fake = FakeCamera({"config": "LINECOUNT=512\n"})
        self.assertEqual("512", Camerad(fake).config("LINECOUNT"))
        self.assertEqual(("config", "LINECOUNT"), fake.calls[-1])

    def test_several_keys_return_a_dict(self):
        fake = FakeCamera({"config": "MOD9/LVHC_V1=3.3\nMOD9/LVHC_V2=5\n"})
        values = Camerad(fake).config("MOD9/LVHC_V1", "MOD9/LVHC_V2")
        self.assertEqual({"MOD9/LVHC_V1": "3.3", "MOD9/LVHC_V2": "5"}, values)
        self.assertEqual(("config", "MOD9/LVHC_V1 MOD9/LVHC_V2"), fake.calls[-1])

    def test_set_sends_one_batch(self):
        fake = FakeCamera({"config": "MOD9/LVHC_V1=3.3\nLINECOUNT=512\nRAWENABLE=1\n"})
        applied = Camerad(fake).set_config({"MOD9/LVHC_V1": 3.3}, LINECOUNT=512, RAWENABLE=True)
        self.assertEqual(("config", "MOD9/LVHC_V1=3.3 LINECOUNT=512 RAWENABLE=1"), fake.calls[-1])
        self.assertEqual("512", applied["LINECOUNT"])

    def test_set_rejects_whitespace_and_empty_batches(self):
        camera = Camerad(FakeCamera())
        with self.assertRaises(ValueError):
            camera.set_config({"MOD9/LABEL1": "two words"})
        with self.assertRaises(ValueError):
            camera.set_config()

    def test_list_sends_the_glob(self):
        fake = FakeCamera({"config": "MOD9/LVHC_V1=3.3\n"})
        self.assertEqual({"MOD9/LVHC_V1": "3.3"}, Camerad(fake).config_list("MOD9/*"))
        self.assertEqual(("config", "list MOD9/*"), fake.calls[-1])

    def test_constant_reads_by_name(self):
        fake = FakeCamera({"config": "CONSTANT1=FASTSLEW=500\n"})
        self.assertEqual("500", Camerad(fake).constant("FASTSLEW"))
        self.assertEqual(("config", "constant FASTSLEW"), fake.calls[-1])

    def test_constant_writes_by_name(self):
        fake = FakeCamera({"config": "CONSTANT1=FASTSLEW=750\n"})
        self.assertEqual("750", Camerad(fake).constant("FASTSLEW", 750))
        self.assertEqual(("config", "constant FASTSLEW=750"), fake.calls[-1])

    def test_diff_reports_file_and_live_values(self):
        fake = FakeCamera({"config": "SHP1=161\tACF=160\nMOD9/LABEL1=a=b\tACF=c\n"})
        self.assertEqual({"SHP1": ("160", "161"), "MOD9/LABEL1": ("c", "a=b")},
                         Camerad(fake).config_diff())


class TestClock(unittest.TestCase):
    """Clock channel enables by label or number."""

    def test_reads_by_label(self):
        fake = FakeCamera({"clock": 'MOD4 chan 2 ENABLE=1 LABEL="PhiDes Q1"\n'})
        self.assertTrue(Camerad(fake).clock("PhiDes Q1"))
        self.assertEqual(("clock", '"PhiDes Q1"'), fake.calls[-1])

    def test_sets_by_number(self):
        fake = FakeCamera({"clock": 'MOD4 chan 2 ENABLE=0 LABEL="PhiDes Q1"\n'})
        self.assertFalse(Camerad(fake).clock((4, 2), on=False))
        self.assertEqual(("clock", "4 2 off"), fake.calls[-1])

    def test_clock_slewrate_sends_edge_and_rate(self):
        reply = 'MOD4 chan 1 ENABLE=1 FASTSLEWRATE=300 SLOWSLEWRATE=100 LABEL="VRstOn" (was FASTSLEW)'
        fake = FakeCamera({"clock": reply + "\n"})
        self.assertEqual(reply, Camerad(fake).clock_slewrate("VRstOn", fast=True, rate=300.0))
        self.assertEqual(("clock", "VRstOn slewrate fast 300"), fake.calls[-1])

    def test_rejects_a_label_with_quotes(self):
        with self.assertRaises(ValueError):
            Camerad(FakeCamera()).clock('a "b"')
