"""Command line entry point: `mumble-beacon --config FILE` or `python -m beacon --config FILE`."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading

from . import __version__
from .config import ConfigError, load_config

DEFAULT_CONFIG = "/etc/mumble-beacon/default.toml"

log = logging.getLogger("beacon")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="mumble-beacon",
        description="Play a beacon beep in a Mumble channel at a fixed interval.")
    p.add_argument("-c", "--config", default=DEFAULT_CONFIG,
                   help=f"path to the TOML config file (default: {DEFAULT_CONFIG})")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check-config", action="store_true",
                      help="validate the config, print it and exit")
    mode.add_argument("--once", action="store_true",
                      help="connect, send one beep and exit (for testing)")
    mode.add_argument("--register", action="store_true",
                      help="register the bot user on the server (needs certfile) and exit")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = p.parse_args(argv)

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2

    if args.check_config:
        print(json.dumps(cfg.to_dict(), indent=2))
        print("config OK", file=sys.stderr)
        return 0

    _setup_logging(cfg.logging.level)

    if args.register and not cfg.server.certfile:
        log.error("--register needs [server] certfile: Mumble registers the certificate")
        return 2

    from .bot import BeaconBot

    try:
        import pymumble_py3  # noqa: F401  (imports opuslib, which loads libopus)
    except Exception as e:
        log.error("cannot load pymumble: %s (install libopus: apt install libopus0 / "
                  "dnf install opus)", e)
        return 3

    bot = BeaconBot(cfg)

    def on_signal(signum, _frame):
        log.info("received %s", signal.Signals(signum).name)
        bot.stop()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    if args.register:
        return bot.register()
    return bot.run(once=args.once)


def _setup_logging(level: str) -> None:
    # Under systemd, journald adds its own timestamps.
    if os.environ.get("INVOCATION_ID"):
        fmt = "%(levelname)s %(name)s: %(message)s"
    else:
        fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(level=level, format=fmt, stream=sys.stdout)

    def thread_excepthook(args):  # errors in the pymumble thread, e.g. login rejected
        log.error("%s in thread %s: %s", args.exc_type.__name__,
                  args.thread.name if args.thread else "?", args.exc_value)

    threading.excepthook = thread_excepthook


if __name__ == "__main__":
    sys.exit(main())
