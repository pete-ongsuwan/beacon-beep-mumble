"""Command line entry point: `mumble-beacon --config FILE` or `python -m beacon --config FILE`."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from typing import Callable

from . import __version__
from .config import Config, ConfigError, load_config
from .exit_codes import EXIT_CONFIG_ERROR, EXIT_FAILURE, EXIT_NO_OPUS, EXIT_OK

DEFAULT_CONFIG = "/etc/mumble-beacon/default.toml"

log = logging.getLogger("beacon")


def main(argv: list[str] | None = None) -> int:
    """Parse the command line, load the config and run the selected mode.

    Returns the process exit code (see exit_codes.py). argparse exits by itself
    (code 2) on bad arguments and for --help/--version.
    """
    args = _build_parser().parse_args(argv)

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    if args.check_config:
        _print_config(cfg)
        return EXIT_OK
    if args.history is not None:   # 0 = no limit given
        return _print_history(cfg, args.history or None)

    _setup_logging(cfg.logging.level)
    _install_thread_excepthook()

    if args.register and not cfg.server.certfile:
        log.error("--register needs [server] certfile: Mumble registers the certificate")
        return EXIT_CONFIG_ERROR

    if not _pymumble_available():
        return EXIT_NO_OPUS

    from .bot import BeaconBot  # after the check above: the bot needs pymumble at run time

    bot = BeaconBot(cfg)
    _install_signal_handlers(bot.stop)
    if args.register:
        return bot.register()
    return bot.run(once=args.once)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mumble-beacon",
        description="Play a beacon beep in a Mumble channel at a fixed interval "
                    "or at fixed minutes of every hour.")
    parser.add_argument("-c", "--config", default=DEFAULT_CONFIG,
                        help=f"path to the TOML config file (default: {DEFAULT_CONFIG})")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-config", action="store_true",
                      help="validate the config, print it and exit")
    mode.add_argument("--once", action="store_true",
                      help="connect, send one beep and exit (for testing)")
    mode.add_argument("--register", action="store_true",
                      help="register the bot user on the server (needs certfile) and exit")
    mode.add_argument("--history", nargs="?", const=0, type=_positive_int, metavar="N",
                      help="print the voice history ([history] file) as a markdown table, "
                           "newest first: all rows, or only the newest N; then exit")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _positive_int(text: str) -> int:
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number of 1 or more, not '{text}'")
    return int(text)


def _print_history(cfg: Config, limit: int | None) -> int:
    """--history: works without libopus and while the service writes to the file."""
    from .history import HistoryError, read_history
    from .report import history_summary, history_table
    from .schedule import load_time_zone

    try:
        rows, total = read_history(cfg.history.file, limit)
    except HistoryError as e:
        print(f"voice history: {e}", file=sys.stderr)
        return EXIT_FAILURE
    if not rows:
        print(f"no transmissions recorded in {cfg.history.file}", file=sys.stderr)
        return EXIT_OK
    print(history_table(rows, load_time_zone(cfg.beacon.time_zone)), flush=True)
    print(history_summary(rows, total), file=sys.stderr)
    return EXIT_OK


def _print_config(cfg: Config) -> None:
    print(json.dumps(cfg.to_dict(), indent=2))  # secrets are shown as ***
    print("config OK", file=sys.stderr)


def _setup_logging(level: str) -> None:
    # Under systemd (INVOCATION_ID is set), journald adds its own timestamps.
    if os.environ.get("INVOCATION_ID"):
        fmt = "%(levelname)s %(name)s: %(message)s"
    else:
        fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(level=level, format=fmt, stream=sys.stdout)


def _install_thread_excepthook() -> None:
    """Log errors of the pymumble thread (e.g. login rejected) as one line, not a traceback."""
    def thread_excepthook(args: threading.ExceptHookArgs) -> None:
        log.error("%s in thread %s: %s", args.exc_type.__name__,
                  args.thread.name if args.thread else "?", args.exc_value)

    threading.excepthook = thread_excepthook


def _pymumble_available() -> bool:
    try:
        import pymumble_py3  # noqa: F401  (imports opuslib, which loads libopus)
    except Exception as e:  # opuslib raises a plain Exception when libopus is missing
        log.error("cannot load pymumble: %s (install libopus: apt install libopus0 / "
                  "dnf install opus)", e)
        return False
    return True


def _install_signal_handlers(stop: Callable[[], None]) -> None:
    """SIGINT (Ctrl+C) and SIGTERM (systemctl stop) end the bot cleanly."""
    def on_signal(signum: int, _frame: object) -> None:
        log.info("received %s", signal.Signals(signum).name)
        stop()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)


if __name__ == "__main__":
    sys.exit(main())
