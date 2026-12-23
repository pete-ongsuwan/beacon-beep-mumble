import sys
import time
from datetime import timezone
from unittest import mock

import pytest

from beacon import __version__, bot as bot_module, compat
from beacon.chat import (BotStatus, COMMANDS, ParsedCommand, accepts, format_duration,
                         parse_command, reply_text)
from beacon import chat as bot_chat
from beacon.history import HistoryEntry
from beacon.exit_codes import EXIT_OK
from beacon.schedule import load_time_zone

from fake_mumble import run_in_thread
from test_bot import ALICE, BOB, FULL_HOUR, RAW, make_bot, set_wall_clock, stop_bot, wait_for

# 2027-01-15 08:00:00 UTC
STATUS = BotStatus(version="mumble-beacon 1.2.3", now=FULL_HOUR + 9.9,
                   zone=load_time_zone("Asia/Bangkok"), next_beacon=FULL_HOUR + 599.9996,
                   running=2 * 86400 + 3723, connected=59.9)


@pytest.mark.parametrize("message, command", [
    ("/version", ("version", None)),
    ("/VERSION", ("version", None)),
    ("/Version", ("version", None)),
    ("  /date \n", ("date", None)),
    ("<p>/date</p>", ("date", None)),
    ("&#47;date&nbsp;", ("date", None)),
    ("/unknown", ("unknown", None)),
    ("/history 30", ("history", "30")),
    ("/History   5 ", ("history", "5")),
    ("<p>/history&nbsp;15</p>", ("history", "15")),
    ("/history abc", ("history", "abc")),
    ("/date now", ("date", "now")),
    ("/history 30 40", None),
    ("version", None),
    ("/", None),
    ("//date", None),
    ("say /date", None),
    ("/date2", None),
    ("/dat\u00e9", None),
    ("", None),
    ("/" + "a" * 2000, None),
])
def test_parse_command(message, command):
    assert parse_command(message) == (ParsedCommand(*command) if command else None)


@pytest.mark.parametrize("command, answered", [
    (ParsedCommand("date"), True),
    (ParsedCommand("date", "now"), False),       # takes no argument: not for this bot
    (ParsedCommand("history"), True),
    (ParsedCommand("history", "abc"), True),     # answered with the usage text
    (ParsedCommand("unknown"), False),
])
def test_accepts(command, answered):
    assert accepts(command, tuple(COMMANDS)) is answered


def test_history_is_not_answered_when_not_available():
    available = tuple(name for name in COMMANDS if name != "history")
    assert not accepts(ParsedCommand("history"), available)
    status = BotStatus("v", FULL_HOUR, timezone.utc, None, 0, 0, commands=available)
    assert "/history" not in reply_text("help", status)


def test_huge_message_is_rejected_quickly():
    start = time.perf_counter()
    assert parse_command("<" * 130_000) is None
    assert time.perf_counter() - start < 0.5


def test_replies():
    assert reply_text("version", STATUS) == "mumble-beacon 1.2.3"
    assert reply_text("date", STATUS) == "2027-01-15 15:00:09 +07"
    assert reply_text("status", STATUS) == (
        "Next beacon: 2027-01-15 15:10:00 +07 | running for 2 d 01:02:03 | "
        "connected for 00:00:59")
    assert reply_text("help", STATUS).split("<br/>") == [
        "Commands:",
        "/date - date and time",
        "/help - this list",
        "/history [min] - who talked in the last min minutes (default 10, max 60)",
        "/status - next beacon and uptime",
        "/version - version of the bot",
    ]


def test_status_without_beacon_and_utc():
    status = BotStatus("v", FULL_HOUR, timezone.utc, None, 0, 0)
    assert reply_text("status", status).startswith("Next beacon: off |")
    assert reply_text("date", status) == "2027-01-15 08:00:00 UTC"


def test_replies_have_no_html_except_line_breaks():
    for name in COMMANDS:
        assert not set("<>&\n") & set(reply_text(name, STATUS).replace("<br/>", ""))


def history_status(entries, received=FULL_HOUR + 600):
    """STATUS (Bangkok time) with a history lookup that filters `entries`."""
    calls = []

    def lookup(since, until):
        calls.append((since, until))
        return [e for e in entries if since <= e.started <= until]

    status = BotStatus("v", received + 1.2, load_time_zone("Asia/Bangkok"), None, 0, 0,
                       received=received, history=lookup)
    return status, calls


TABLE_HEAD = ('<table border="1" cellspacing="0" cellpadding="3">'
              "<tr><th>Time</th><th>Speaker</th><th>Duration</th><th>Sound</th><th>dBFS</th></tr>")


def row(time, name, duration, sound, level):
    return (f"<tr><td>{time}</td><td><b>{name}</b></td><td align=\"right\">{duration} s</td>"
            f"<td align=\"right\">{sound} s</td><td align=\"right\">{level}</td></tr>")


def test_history_reply_default_ten_minutes():
    entries = [HistoryEntry(FULL_HOUR - 5, "Early", 3.0, 2.0, -30.0),     # before the window
               HistoryEntry(FULL_HOUR + 72, "Alice", 12.44, 9.81, -28.46),
               HistoryEntry(FULL_HOUR + 220, "Bob <&>", 3.06, 2.0, -35.0),
               HistoryEntry(FULL_HOUR + 422, "Alice", 25.0, 20.04, -20.0)]
    status, calls = history_status(entries)
    assert reply_text("history", status) == (
        "Voice history, last 10 min (15:00:00 - 15:10:00):" + TABLE_HEAD
        + row("15:07:02", "Alice", "25.0", "20.0", "-20.0")         # newest first
        + row("15:03:40", "Bob &lt;&amp;&gt;", "3.1", "2.0", "-35.0")
        + row("15:01:12", "Alice", "12.4", "9.8", "-28.5")
        + "</table>3 transmissions, 40.5 s in total, 31.9 s of sound")
    assert calls == [(FULL_HOUR, FULL_HOUR + 600)]   # ends when the command was received


def test_history_reply_minutes_and_empty():
    status, calls = history_status([HistoryEntry(FULL_HOUR + 590, "Alice", 1.0, 0.6, -31.0)])
    assert reply_text("history", status, "1") == (
        "Voice history, last 1 min (15:09:00 - 15:10:00):" + TABLE_HEAD
        + row("15:09:50", "Alice", "1.0", "0.6", "-31.0")
        + "</table>1 transmission, 1.0 s in total, 0.6 s of sound")
    assert reply_text("history", status, "60").startswith("Voice history, last 60 min (14:10:00")
    assert calls[-1] == (FULL_HOUR - 3000, FULL_HOUR + 600)
    empty, _ = history_status([])
    assert reply_text("history", empty, "5") == "No voice in the last 5 min (15:05:00 - 15:10:00)"


@pytest.mark.parametrize("argument", ["0", "61", "abc", "-5", "1.5", "100", "\u0662"])
def test_history_usage_for_bad_minutes(argument):
    status, calls = history_status([])
    assert reply_text("history", status, argument) == (
        "Usage: /history [minutes], 1-60 (default 10)")
    assert calls == []


def test_history_reply_shows_the_newest_rows_only():
    entries = [HistoryEntry(FULL_HOUR + 10 * i, f"U{i}", 1.0, 0.5, -30.0) for i in range(35)]
    text = reply_text("history", history_status(entries)[0])
    rows = text.split("<tr>")[2:]                    # [0]: header text, [1]: column names
    assert len(rows) == 30
    assert "<b>U34</b>" in rows[0] and "<b>U5</b>" in rows[-1]   # newest first
    assert text.endswith("</table>(5 older not shown)<br/>"
                         "35 transmissions, 35.0 s in total, 17.5 s of sound")


def test_history_reply_stays_short_with_long_names():
    entries = [HistoryEntry(FULL_HOUR + 10 * i, "N" * 120, 1.0, 0.5, -30.0) for i in range(30)]
    text = reply_text("history", history_status(entries)[0])
    assert len(text) <= bot_chat.HISTORY_MAX_REPLY
    shown = text.count("<tr>") - 1
    assert 0 < shown < 30
    assert f"({30 - shown} older not shown)" in text


def test_history_not_available():
    status = BotStatus("v", FULL_HOUR, timezone.utc, None, 0, 0)
    assert reply_text("history", status) == (
        "Voice history is not available (see the log of the bot)")


def test_format_duration():
    assert format_duration(0) == "00:00:00"
    assert format_duration(86399.9) == "23:59:59"
    assert format_duration(86400) == "1 d 00:00:00"


# ---------------------------------------------------------------- in the bot

@pytest.fixture
def sent(monkeypatch):
    """Replies sent by the bot: (time, text, channel_id, session)."""
    replies = []

    def send_text(_mumble, text, *, channel_id=None, session=None):
        replies.append((time.monotonic(), text, channel_id, session))

    monkeypatch.setattr(compat, "send_text", send_text)
    return replies


def start_chat_bot(**chat):
    raw = {**RAW, "beacon": {"channels": ["Beacon"], "interval": 3600, "start_delay": 3600},
           "chat": {"command_enabled": True, **chat}}
    bot, fake = make_bot(raw)
    fake.add_user(ALICE, "Alice", 7)
    fake.add_user(BOB, "Bob", 5)
    t, _ = run_in_thread(bot)
    assert wait_for(lambda: bot._next_beep is not None)  # joined the channel, loop runs
    return bot, fake, t


def test_command_is_answered_after_the_delay(sent):
    bot, fake, t = start_chat_bot()
    try:
        start = time.monotonic()
        fake.chat(ALICE, "/VERSION", channel_id=[7])
        assert wait_for(lambda: sent, timeout=3)
        when, text, channel_id, session = sent[0]
        assert 1.0 <= when - start < 1.6
        assert (text, channel_id, session) == (f"mumble-beacon {__version__}", 7, None)
    finally:
        stop_bot(bot, t)


def test_filter_and_spacing(sent, monkeypatch):
    monkeypatch.setattr(bot_module, "CHAT_REPLY_DELAY", 0.3)
    bot, fake, t = start_chat_bot()
    try:
        fake.chat(ALICE, "hello", channel_id=[7])
        fake.chat(ALICE, "/unknown", channel_id=[7])
        fake.chat(BOB, "/date", channel_id=[5])            # another channel
        fake.chat(1, "/date", channel_id=[7])              # the bot itself
        fake.chat(99, "/date", channel_id=[7])             # not a user (server message)
        fake.chat(BOB, "/version", session=[1])            # private
        fake.chat(ALICE, "/help", tree_id=[7])
        assert wait_for(lambda: len(sent) == 2, timeout=3)
        time.sleep(0.6)
        assert [(channel, session) for _, _, channel, session in sent] == [(None, BOB), (7, None)]
        assert sent[1][0] - sent[0][0] >= 0.3              # one after the other
    finally:
        stop_bot(bot, t)


def test_history_command_in_the_bot(sent, tmp_path):
    raw = {**RAW, "beacon": {"channels": ["Beacon"], "interval": 3600, "start_delay": 3600},
           "chat": {"command_enabled": True},
           "history": {"enabled": True, "file": str(tmp_path / "h.sqlite")}}
    bot, fake = make_bot(raw)
    fake.add_user(ALICE, "Alice", 7)
    t, _ = run_in_thread(bot)
    try:
        assert wait_for(lambda: bot._next_beep is not None)
        fake.talk(ALICE, 0.8)
        fake.chat(ALICE, "/history 5", channel_id=[7])    # right after: still recorded
        assert wait_for(lambda: sent, timeout=3)
        text = sent[0][1]
        assert text.startswith("Voice history, last 5 min (")
        assert ('<td><b>Alice</b></td><td align="right">0.8 s</td>'
                '<td align="right">0.8 s</td><td align="right">-25.0</td>') in text
        assert text.endswith("</table>1 transmission, 0.8 s in total, 0.8 s of sound")
    finally:
        stop_bot(bot, t)


def test_history_command_is_ignored_without_history(sent):
    bot, fake, t = start_chat_bot()
    try:
        fake.chat(ALICE, "/history", channel_id=[7])
        fake.chat(ALICE, "/help", channel_id=[7])
        assert wait_for(lambda: sent, timeout=3)
        time.sleep(1.3)
        assert len(sent) == 1 and "/history" not in sent[0][1]
    finally:
        stop_bot(bot, t)


def test_too_many_commands_are_dropped():
    bot, fake = make_bot({**RAW, "chat": {"command_enabled": True}})
    fake.add_user(ALICE, "Alice", 0)
    bot._chat_on = True
    bot._connect()
    for _ in range(20):
        fake.chat(ALICE, "/date", channel_id=[0])
    assert len(bot._commands) == bot_module.MAX_WAITING_COMMANDS
    bot._handle_connection_change()                        # new connection: forget them
    assert not bot._commands


def test_status_of_the_running_bot(monkeypatch):
    set_wall_clock(monkeypatch, FULL_HOUR + 60)
    bot, _ = make_bot({**RAW, "beacon": {"clock_mode": [10], "time_zone": "Asia/Bangkok"}})
    bot._schedule_first_beep()
    text = reply_text("status", bot._status(time.monotonic()))
    assert text == ("Next beacon: 2027-01-15 15:10:00 +07 | running for 00:00:00 | "
                    "connected for 00:00:00")


def test_chat_is_off_by_default_and_with_once():
    bot, fake = make_bot()
    assert bot.run(once=True) == EXIT_OK
    assert compat.CLBK_TEXT_RECEIVED not in fake.callbacks
    bot, fake = make_bot({**RAW, "chat": {"command_enabled": True}})
    assert bot.run(once=True) == EXIT_OK
    assert compat.CLBK_TEXT_RECEIVED not in fake.callbacks


# ---------------------------------------------------------------- real pymumble

@pytest.fixture
def pymumble(monkeypatch):
    """The real pymumble module; opuslib is replaced, so that libopus is not needed."""
    def loaded():
        return [name for name in sys.modules if name.split(".")[0] == "pymumble_py3"]

    before = {name: sys.modules.pop(name) for name in loaded()}
    monkeypatch.setitem(sys.modules, "opuslib", mock.MagicMock())
    try:
        yield pytest.importorskip("pymumble_py3")
    finally:  # other tests must not see the module with the replaced opuslib
        for name in loaded():
            del sys.modules[name]
        sys.modules.update(before)


def test_send_text_with_real_pymumble(pymumble):
    m = pymumble.Mumble("localhost", "bot")     # not started, not connected
    m.init_connection()
    m.users.myself_session = 1
    compat.send_text(m, "to channel", channel_id=7)    # must not block
    compat.send_text(m, "private", session=10)

    m.send_message = mock.Mock()
    while m.commands.is_cmd():
        m.treat_command(m.commands.pop_cmd())
    channel, private = [call.args[1] for call in m.send_message.call_args_list]
    assert (channel.message, list(channel.channel_id)) == ("to channel", [7])
    assert (private.message, list(private.session), list(private.channel_id)) == \
        ("private", [10], [])


def test_text_callback_with_real_message(pymumble, sent):
    """A real protobuf message through pymumble's callback dispatch (own thread)."""
    from pymumble_py3 import mumble_pb2
    from pymumble_py3.callbacks import CallBacks

    bot, fake = make_bot({**RAW, "chat": {"command_enabled": True}})
    fake.add_user(ALICE, "Alice", 0)
    bot.mumble = fake
    message = mumble_pb2.TextMessage(actor=ALICE, channel_id=[0], message="/Date")
    callbacks = CallBacks()
    callbacks.set_callback(compat.CLBK_TEXT_RECEIVED, bot._on_text_received)
    callbacks(compat.CLBK_TEXT_RECEIVED, message)
    assert wait_for(lambda: len(bot._commands) == 1)
    assert (bot._commands[0].command, bot._commands[0].channel_id) == ("date", 0)
