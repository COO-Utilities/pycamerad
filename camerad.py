"""Typed access to a camerad camera through the camera_interface module.

Every command on ``Camera::Interface`` is string in and string out, so
``exptime("0")`` answers ``"0.000"`` and ``power("on")`` answers ``"ON"``.
Converting that to and from Python types is the same work for every
instrument, so it happens here once.

Instrument-specific commands are deliberately absent. Subclass ``Camerad`` and
wrap :meth:`Camerad.instrument_cmd` for those.
"""

from __future__ import annotations

import functools
import importlib
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union

DEFAULT_MODULE_NAME = "camera_interface"

# Fixed rather than __name__, which differs between the installed package and a checkout
logger = logging.getLogger("pycamerad")


class ModuleNotAvailable(RuntimeError):
    """Raised when the camera_interface extension cannot be imported."""


class CameradError(RuntimeError):
    """A camerad command failed.

    The text carries camerad's reason. ``command`` names the command and
    ``messages`` lists the ``(function, message)`` ERROR entries camerad
    logged while it ran.
    """

    def __init__(self, text: str, command: str = "",
                 messages: Iterable[Tuple[str, str]] = ()) -> None:
        super().__init__(text)
        self.command = command
        self.messages = list(messages)


class _RaisingCameradError:  # pylint: disable=too-few-public-methods
    """Wraps a camera_interface.Camera so every failed command raises CameradError."""

    def __init__(self, camera: Any) -> None:
        self.camera = camera

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self.camera, name)
        if not callable(attribute):
            return attribute

        @functools.wraps(attribute)
        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return attribute(*args, **kwargs)
            except CameradError:
                raise
            except RuntimeError as exc:
                raise CameradError(str(exc), getattr(exc, "command", name),
                                   getattr(exc, "messages", ())) from exc

        return call


@dataclass(frozen=True)
class OutputStatus:
    """A snapshot of what one frame output has done so far."""

    name: str
    frames_written: int
    frames_dropped: int
    last_written: str
    # A failure that reached no command, such as a FITS write after expose returned
    last_error: str = ""


# Imported on demand because the extension is optional and its name varies
@functools.cache
def _load_module(name: str) -> Any:
    """Import a camera_interface build, or explain how to install it."""
    try:
        module = importlib.import_module(name)
    except ImportError as exc:
        raise ModuleNotAvailable(
            f"{name} is not importable. Install it into this environment from "
            "a camera-interface checkout: pip install <camera-interface> "
            "--config-settings=cmake.define.INSTRUMENT=<instrument>"
        ) from exc
    # Builds older than the warning handler only log warnings to camerad's own file
    if hasattr(module, "set_warning_handler"):
        module.set_warning_handler(_log_warning)
    return module


def _log_warning(function: str, message: str) -> None:
    """Log a WARNING camerad logged, so it follows the caller's logging setup."""
    logger.warning("%s: %s", function, message)


def instrument_name(module_name: str = DEFAULT_MODULE_NAME) -> str:
    """Return the instrument the named module was built for."""
    return _load_module(module_name).instrument_name()


def controller_name(module_name: str = DEFAULT_MODULE_NAME) -> str:
    """Return the controller the named module was built for."""
    return _load_module(module_name).controller_name()


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def _true_false(value: bool) -> str:
    return "true" if value else "false"


def _config_values(reply: str) -> Dict[str, str]:
    """Parse ``KEY=VALUE`` reply lines."""
    return dict(line.split("=", 1) for line in reply.splitlines() if line)


def _channel_text(channel: Union[str, Tuple[int, int]]) -> str:
    """Format a channel as its label, quoted when it has spaces, or as ``mod chan``."""
    if isinstance(channel, str):
        if not channel or '"' in channel:
            raise ValueError("a channel label must be non-empty and free of double quotes")
        return f'"{channel}"' if any(character.isspace() for character in channel) else channel
    module, number = channel
    return f"{int(module)} {int(number)}"


def _config_text(key: str, value: Any) -> str:
    """Format one value for the config command, whose arguments split on spaces."""
    text = ("1" if value else "0") if isinstance(value, bool) else str(value)
    if not text or any(character.isspace() for character in text):
        raise ValueError(f"{key}: config values must be non-empty and free of whitespace")
    return text


class Camerad:
    """A camerad camera, with its commands as typed methods.

    Construct with :meth:`from_config` for normal use. The constructor takes an
    already-built camera so a test can pass a stand-in.

    A subclass bound to one instrument sets :attr:`MODULE_NAME` to the build it
    needs.
    """

    MODULE_NAME = DEFAULT_MODULE_NAME

    def __init__(self, camera: Any) -> None:
        self._camera = _RaisingCameradError(camera)

    @classmethod
    def from_config(cls, config_path: str,
                    log_to_stderr: Optional[bool] = None) -> "Camerad":
        """Build a camera from a camerad .cfg file.

        Reads the config, initialises logging, and runs the same configure
        steps camerad does at startup. It does not connect; call
        :meth:`open` or :meth:`initialize` for that.
        """
        module = _load_module(cls.MODULE_NAME)
        return cls(module.Camera(config_path, log_to_stderr=log_to_stderr))

    @property
    def camera(self) -> Any:
        """Return the underlying camera_interface.Camera."""
        return self._camera.camera

    ### lifecycle

    def open(self) -> None:
        """Connect to the controller."""
        self._camera.open()

    def close(self) -> None:
        """Disconnect from the controller."""
        self._camera.close()

    def load(self, firmware: str = "") -> None:
        """Load firmware, defaulting to DEFAULT_FIRMWARE from the config."""
        self._camera.load(firmware)

    def read_acf(self, firmware: str = "") -> str:
        """Parse an ACF into the host without writing it to the controller.

        Gives the configuration a read needs, bias values, labels and the
        firmware-loaded state, while leaving the controller untouched. Unlike
        :meth:`load` this sends no configuration and performs no apply, so the
        detector's power is not disturbed.
        """
        return self.controller_cmd("readacf", firmware).strip()

    def power(self, on: Optional[bool] = None) -> bool:
        """Query whether power is on, or set it, returning the resulting state."""
        reply = self._camera.power("" if on is None else _on_off(on))
        return reply.strip().upper() == "ON"

    def initialize(self) -> None:
        """Connect, load firmware, and power on.

        Instruments needing more, such as a detector reset, extend this.
        """
        self.open()
        self.load()
        self.power(True)

    ### exposure

    def exptime(self, seconds: Optional[float] = None) -> float:
        """Query the exposure time in seconds, or set it."""
        reply = self._camera.exptime("" if seconds is None else f"{float(seconds)}")
        return float(reply)

    def expose(self, count: int = 1) -> None:
        """Take one exposure, or a counted series."""
        self._camera.expose(str(int(count)))

    def abort(self) -> None:
        """Abort the exposure in progress."""
        self._camera.abort()

    ### output

    def basename(self, name: Optional[str] = None) -> str:
        """Query the image base filename, or set it."""
        return self._camera.basename("" if name is None else name).strip()

    def datacube(self, enabled: Optional[bool] = None) -> bool:
        """Query whether frames are written as a datacube, or set it."""
        reply = self._camera.datacube("" if enabled is None else _true_false(enabled))
        return reply.strip().lower() == "true"

    def set_fits_key(self, name: str, value: str, comment: str = "") -> None:
        """Add or replace a user FITS header key."""
        self._camera.key(f"{name}={value}//{comment}")

    def output_status(self) -> List[OutputStatus]:
        """Return a snapshot of every configured frame output.

        A snapshot and not a barrier: the FITS writer queues and drops frames
        by design, so a caller wanting to see a file poll this rather than
        waiting on the writer.
        """
        return [OutputStatus(name=entry["name"],
                             frames_written=entry["frames_written"],
                             frames_dropped=entry["frames_dropped"],
                             last_written=entry["last_written"],
                             last_error=entry.get("last_error", ""))
                for entry in self._camera.output_status()]

    ### escape hatches

    def native(self, command: str) -> str:
        """Send a raw command straight to the controller."""
        return self._camera.native(command)

    def instrument_cmd(self, command: str, args: str = "") -> str:
        """Run an instrument-specific command."""
        return self._camera.instrument_cmd(command, args)

    def controller_cmd(self, command: str, args: str = "") -> str:
        """Run a controller-specific command such as mode, raw or heater."""
        return self._camera.controller_cmd(command, args)

    def bias(self, args: str = "") -> str:
        """Read or set a bias channel, or list them.

        Takes the command's own grammar, so ``bias("9 2")`` reports a channel,
        ``bias('"Bias Gate" 2.4')`` sets one by its label, and ``bias("list")``
        reports every configured one.
        """
        return self._camera.bias(args).strip()

    def clock(self, channel: Union[str, Tuple[int, int]], on: Optional[bool] = None) -> bool:
        """Report a clock channel's enable, or set it first when ``on`` is given.

        ``channel`` is the channel's ACF label or a ``(module, channel)`` pair.
        """
        args = _channel_text(channel)
        if on is not None:
            args += f" {_on_off(on)}"
        fields = dict(token.split("=", 1) for token in self.controller_cmd("clock", args).split()
                      if token.startswith("ENABLE="))
        return fields["ENABLE"] == "1"

    def clock_slewrate(self, channel: Union[str, Tuple[int, int]], fast: bool, rate: float) -> str:
        """Set a clock channel's fast or slow slew rate in V/us and return camerad's reply.

        The reply ends with the replaced value, which may be the name of a constant.
        """
        edge = "fast" if fast else "slow"
        args = f"{_channel_text(channel)} slewrate {edge} {rate:g}"
        return self.controller_cmd("clock", args).strip()

    def heater(self, args: str) -> str:
        """Read or set a heater, as ``<module> <A|B> [...]``."""
        return self.controller_cmd("heater", args).strip()

    def sensor(self, args: str) -> str:
        """Read or set a temperature sensor, as ``<module> <A|B|C> [...]``."""
        return self.controller_cmd("sensor", args).strip()

    ### configuration memory

    def config(self, key: str, *more_keys: str) -> Union[str, Dict[str, str]]:
        """Read configuration memory keys by their ACF names.

        Return the value for one key, or a dict of values for several.
        """
        values = _config_values(self.controller_cmd("config", " ".join((key, *more_keys))))
        return values if more_keys else values[key]

    def set_config(self, values: Optional[Mapping[str, Any]] = None,
                   **keyword_values: Any) -> Dict[str, str]:
        """Write configuration keys as one batch and return them as applied.

        Keys containing a slash, such as ``MOD9/LVHC_V1``, need the mapping
        form. Each affected module or subsystem is applied once, and an
        unknown key rejects the whole batch with :class:`CameradError`. Values last
        until the next :meth:`load`.
        """
        merged = {**(values or {}), **keyword_values}
        if not merged:
            raise ValueError("no configuration keys given")
        pairs = " ".join(f"{key}={_config_text(key, value)}" for key, value in merged.items())
        return _config_values(self.controller_cmd("config", pairs))

    def constant(self, name: str, value: Any = None) -> str:
        """Read an ACF constant by name, or write it first when ``value`` is given.

        A write re-applies every module, or reloads the timing, that uses the
        constant; the timing reload is refused during an exposure.
        """
        definition = name if value is None else f"{name}={_config_text(name, value)}"
        reply = _config_values(self.controller_cmd("config", f"constant {definition}"))
        return next(iter(reply.values())).partition("=")[2]

    def config_list(self, pattern: str = "*") -> Dict[str, str]:
        """Return every configuration key matching a shell glob, e.g. ``MOD9/*``."""
        return _config_values(self.controller_cmd("config", f"list {pattern}"))

    def config_diff(self) -> Dict[str, Tuple[str, str]]:
        """Return each key whose live value differs from the ACF, as ``(file, live)``."""
        drift = {}
        for line in self.controller_cmd("config", "diff").splitlines():
            if not line:
                continue
            live, _, file_value = line.partition("\tACF=")
            key, _, live_value = live.partition("=")
            drift[key] = (file_value, live_value)
        return drift

    ### introspection

    def instrument_commands(self) -> List[str]:
        """Return the instrument-specific command names this build supports."""
        return self._camera.instrument_commands()

    def is_instrument_command(self, command: str) -> bool:
        """Return True if this build's instrument handles the named command."""
        return self._camera.is_instrument_command(command)

    def exposure_modes(self) -> List[str]:
        """Return the exposure mode names this build supports."""
        return self._camera.exposure_modes()

    def require_instrument(self, expected: str) -> None:
        """Raise unless the loaded module was built for the expected instrument."""
        actual = instrument_name(self.MODULE_NAME)
        if actual != expected:
            raise ModuleNotAvailable(
                f"{self.MODULE_NAME} was built for instrument {actual!r}, "
                f"but {expected!r} is required"
            )
