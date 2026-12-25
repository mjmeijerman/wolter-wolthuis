#!/usr/bin/env python3
"""Offline tests voor Wolter Wolsink (geen Discord/DeepSeek/OpenRouter-netwerk).

Draaien met: /home/mark/.local/share/wolter-venv/bin/python test_bot.py
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import shutil
import stat
import struct
import sys
import tempfile
import types
import urllib.error
from collections import deque
from pathlib import Path
from unittest import mock

import bot


def _png_header(width: int, height: int, extra: bytes = b"") -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return signature + ihdr + b"CRC" + extra


class _Resp:
    def __init__(self, data=b"", status=200, geturl=None):
        self.data = data
        self.status = status
        self._geturl = geturl

    def read(self, n=-1):
        return self.data

    def geturl(self):
        if self._geturl is not None:
            return self._geturl
        return None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _assert_no_mentions(am):
    """Accepteer dict, discord.AllowedMentions-object (2.7: geen parse-attr) of to_dict()."""
    if isinstance(am, dict):
        assert am.get("parse") == [] and am.get("replied_user", False) is False
        return
    if hasattr(am, "to_dict") and callable(am.to_dict):
        d = am.to_dict()
        if isinstance(d, dict) and "parse" in d:
            assert d.get("parse") == [] and d.get("replied_user", False) is False
            return
    if hasattr(am, "parse"):
        assert am.parse == [] and getattr(am, "replied_user", False) is False
        return
    assert am.everyone is False and am.users is False and am.roles is False
    assert getattr(am, "replied_user", False) is False


VALID_ATT = {
    "filename": "koe.png",
    "content_type": "image/png",
    "url": "https://cdn.discordapp.com/attachments/111/222/koe.png",
    "proxy_url": "https://media.discordapp.net/attachments/111/222/koe.png",
    "size": 0,
}


def _valid_png_att(width=2, height=2, **over):
    raw = _png_header(width, height, b"payload")
    att = dict(VALID_ATT, size=len(raw), **over)
    return att, raw


# --- fake discord voor flow-tests (nooit netwerk) ------------------------------


class _FakeAllowedMentions:
    def __init__(self, *, parse=None, replied_user=True, **kwargs):
        self.parse = list(parse or [])
        self.replied_user = replied_user
        self.everyone = False
        self.users = False
        self.roles = False

    def to_dict(self):
        return {"parse": self.parse, "replied_user": self.replied_user}


class _FakeFile:
    def __init__(self, path):
        self.path = path


class _FakeIntents:
    @staticmethod
    def default():
        return types.SimpleNamespace()


class _FakeBotDiscord:
    def __init__(self, *a, **k):
        self.user = types.SimpleNamespace(id=111, bot=True)
        self.guilds = []
        self.events = {}
        self._channels = {}

    def event(self, fn):
        self.events[fn.__name__] = fn
        return fn

    def get_channel(self, cid):
        return self._channels.get(cid)


def install_fake_discord():
    discord_mod = types.ModuleType("discord")
    discord_mod.Intents = _FakeIntents
    discord_mod.File = _FakeFile
    discord_mod.AllowedMentions = _FakeAllowedMentions
    discord_mod.Client = _FakeBotDiscord
    commands_mod = types.ModuleType("discord.ext.commands")
    commands_mod.Bot = _FakeBotDiscord
    ext_mod = types.ModuleType("discord.ext")
    ext_mod.commands = commands_mod
    bot.discord = discord_mod
    bot.commands = commands_mod
    return discord_mod


class _Channel:
    def __init__(self, cid=555, name="test", history_msgs=None, history_kwargs=None):
        self.id = cid
        self.name = name
        self.sent = []
        self.history_msgs = history_msgs or []
        self.history_kwargs = history_kwargs if history_kwargs is not None else []

    async def send(self, *a, **k):
        self.sent.append((a[0] if a else k.get("content"), k))
        return None

    def history(self, limit=30, **kw):
        self.history_kwargs.append({"limit": limit, **kw})
        msgs = list(self.history_msgs)

        async def gen():
            for m in msgs:
                yield m
        return gen()

    async def fetch_message(self, mid):
        raise RuntimeError(f"geen bericht {mid}")


class _Author:
    def __init__(self, i, name, is_bot=False):
        self.id = i
        self.name = name
        self.display_name = name
        self.bot = is_bot


class _Msg:
    def __init__(self, mid, author, content="", attachments=None, reference=None,
                 mentions=None, role_mentions=None, channel=None, msg_type=0, webhook_id=None):
        self.id = mid
        self.author = author
        self.content = content
        self.attachments = attachments or []
        self.reference = reference
        self.mentions = mentions or []
        self.role_mentions = role_mentions or []
        self.channel = channel or _Channel()
        self.guild = types.SimpleNamespace(id=1, members=[], name="g")
        self.timestamp = "2026-12-22T14:00:00"
        self.type = msg_type
        self.webhook_id = webhook_id


def _flow_setup(tmpdir: Path):
    install_fake_discord()
    bot.STATE_FILE = tmpdir / "state.json"
    bot.list_spaces = lambda: {"discord"}
    bot.list_spaces_cached = lambda *a, **k: {"discord"}
    bot.notify_boss = lambda text: True
    captured = []

    def fake_chat(messages, **k):
        captured.append(messages)
        return "Ik kan 't kiek'n."
    bot.deepseek_chat = fake_chat
    bot.openrouter_chat = fake_chat
    bot.message_text = lambda data: data
    built, hist = bot.build_bot()
    return built, hist, captured


# --- tests ---------------------------------------------------------------------


def test_mention_filtering():
    own = _Author(111, "Wolter", True)
    assert bot.should_ignore_author(own, 111)
    assert not bot.should_ignore_author(_Author(456, "Piet"), 111)
    assert not bot.should_ignore_author(_Author(456, "Pico", True), 111)
    assert bot.should_ignore_author(_Author(456, "Piet"), 111, message=_Msg(1, _Author(456, "Piet"), webhook_id=99))
    assert bot.is_webhook_message(_Msg(1, _Author(456, "Piet"), webhook_id=99))
    assert bot.is_supported_message_type(_Msg(1, own))
    assert bot.is_supported_message_type(_Msg(2, own, msg_type=19))
    assert not bot.is_supported_message_type(_Msg(3, own, msg_type=7))

    bot_user = types.SimpleNamespace(id=111, bot=True)
    m_bot = _Msg(10, _Author(456, "Piet"), "hey <@111>", mentions=[bot_user])
    m_reply = _Msg(11, _Author(456, "Piet"), "reply", reference=types.SimpleNamespace(
        resolved=types.SimpleNamespace(author=bot_user)))
    m_none = _Msg(12, _Author(456, "Piet"), "niks")
    assert bot.is_bot_addressed(m_bot, 111)
    assert bot.is_bot_addressed(m_reply, 111)
    assert not bot.is_bot_addressed(m_none, 111)

    old = os.environ.get("ROLE_ID")
    try:
        os.environ["ROLE_ID"] = "222, 333"
        m_role = _Msg(13, _Author(456, "Piet"), "hoi <@&222>")
        m_role2 = _Msg(14, _Author(456, "Piet"), "", role_mentions=[types.SimpleNamespace(id=333)])
        m_other_role = _Msg(15, _Author(456, "Piet"), "<@&999>")
        assert bot.is_bot_addressed(m_role, 111)
        assert bot.is_bot_addressed(m_role2, 111)
        assert not bot.is_bot_addressed(m_other_role, 111)
        m_bot_mention_ignored = _Msg(16, _Author(456, "Piet"), "hoi")
        assert not bot.is_bot_addressed(m_bot_mention_ignored, 111)
    finally:
        if old is None:
            os.environ.pop("ROLE_ID", None)
        else:
            os.environ["ROLE_ID"] = old
    print("  mention-filtering ok")


def test_attachment_validation():
    assert bot.is_allowed_attachment_url("https://cdn.discordapp.com/attachments/123/456/koe.png?ex=1")
    assert not bot.is_allowed_attachment_url("http://cdn.discordapp.com/attachments/1/2/a.png")
    assert not bot.is_allowed_attachment_url("https://cdn.evil.example/attachments/1/2/a.png")
    assert not bot.is_allowed_attachment_url("https://cdn.discordapp.com/attachments/a/b/x.png")
    assert not bot.is_allowed_attachment_url("https://user:pass@cdn.discordapp.com/attachments/1/2/a.png")
    assert bot.attachment_kind("image/png; charset=binary") == "image"
    assert bot.attachment_kind("audio/ogg") == "audio"
    assert bot.attachment_kind("image/gif") is None
    assert bot.attachment_kind("application/pdf") is None

    # spoiler, verkeerd type, te groot en grootte-mismatch zonder netwerk.
    for att, needle in [
        (dict(VALID_ATT, filename="SPOILER_koe.png"), "spoilernaam"),
        (dict(VALID_ATT, content_type="image/gif"), "content-type"),
        (dict(VALID_ATT, filename="koe.png", size=bot.MAX_ATTACHMENT_BYTES + 1), "te groot"),
        (dict(VALID_ATT, url="https://evil.example/attachments/1/2/koe.png"), "niet toegestaan"),
    ]:
        try:
            with mock.patch.object(bot.urllib.request, "urlopen") as up:
                bot.fetch_attachment(att)
            raise AssertionError(f"verwacht ValueError voor {needle}")
        except ValueError as exc:
            assert needle in str(exc), (needle, exc)
            assert not up.called or needle in ("content-type", "te groot")

    att, raw = _valid_png_att()
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=lambda req, timeout=None: _Resp(raw)):
        kind, mime, data = bot.fetch_attachment(att)
    assert kind == "image" and mime == "image/png" and data == raw

    # size mismatch
    att_bad = dict(att, size=len(raw) + 1)
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=lambda req, timeout=None: _Resp(raw)):
        try:
            bot.fetch_attachment(att_bad)
            raise AssertionError("grootte-mismatch verwacht")
        except ValueError as exc:
            assert "grootte wijkt af" in str(exc)

    # redirects weigeren (status en final url)
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=lambda req, timeout=None: _Resp(raw, status=302)):
        try:
            bot.fetch_attachment(att)
            raise AssertionError("redirect verwacht")
        except ValueError as exc:
            assert "redirect" in str(exc)
    with mock.patch.object(bot.urllib.request, "urlopen",
                           side_effect=lambda req, timeout=None: _Resp(raw, geturl="https://evil.example/x")):
        try:
            bot.fetch_attachment(att)
            raise AssertionError("redirect-url verwacht")
        except ValueError as exc:
            assert "redirect" in str(exc)

    # proxy_url wordt nooit geprobeerd
    seen = []
    att_proxy = dict(att, url="https://evil.example/attachments/1/2/koe.png",
                     proxy_url="https://cdn.discordapp.com/attachments/1/2/koe.png")
    def fake_up(req, timeout=None):
        seen.append(req.full_url)
        return _Resp(raw)
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=fake_up):
        try:
            bot.fetch_attachment(att_proxy)
            raise AssertionError("proxy fallback verwacht")
        except ValueError:
            pass
    assert seen == []

    # te veel megapixels
    big_att = dict(VALID_ATT)
    big_raw = _png_header(6000, 6000, b"x")
    big_att["size"] = len(big_raw)
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=lambda req, timeout=None: _Resp(big_raw)):
        try:
            bot.fetch_attachment(big_att)
            raise AssertionError("megapixel-limiet verwacht")
        except ValueError as exc:
            assert "megapixel" in str(exc)

    # audio langer dan 180 seconden
    audio_raw = b"OggS-onbetrouwbaar"
    audio_att = {
        "filename": "lang.ogg", "content_type": "audio/ogg",
        "url": "https://cdn.discordapp.com/attachments/1/2/lang.ogg",
        "size": len(audio_raw),
    }
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=lambda req, timeout=None: _Resp(audio_raw)), \
         mock.patch.object(bot, "audio_duration_seconds", return_value=181.0):
        try:
            bot.fetch_attachment(audio_att)
            raise AssertionError("audio-limiet verwacht")
        except ValueError as exc:
            assert "te lang" in str(exc)

    # fetch_history_attachment: verlopen url -> fetch_message -> verse url
    class FreshAtt:
        filename, content_type, url, size = "koe.png", "image/png", VALID_ATT["url"], len(raw)
    class FreshMsg:
        attachments = [FreshAtt()]
    class FetchChannel:
        def __init__(self):
            self.calls = []
        async def fetch_message(self, mid):
            self.calls.append(mid)
            return FreshMsg()
    ch = FetchChannel()
    old_url_att = dict(att, url="https://cdn.discordapp.com/attachments/111/222/oud.png", message_id=7)
    def fake_retry(req, timeout=None):
        if req.full_url.endswith("oud.png"):
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
        return _Resp(raw)
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=fake_retry):
        kind, mime, got = asyncio.run(bot.fetch_history_attachment(ch, old_url_att))
    assert kind == "image" and got == raw and ch.calls == [7]
    print("  attachment-validation ok")


def test_history_filtering():
    text = "kijk https://example.com/a?b=1 en <@123> en <@&456> " + ("x" * 600)
    clean = bot.sanitize_history_text(text, mentions=[types.SimpleNamespace(id=123, display_name="Piet")])
    assert "https://example.com" not in clean and "[link]" in clean
    assert "@Piet" in clean and "<@123>" not in clean and "@rol" in clean
    assert len(clean) <= 500

    msg = types.SimpleNamespace(
        id=7,
        author=types.SimpleNamespace(id=1, display_name="Piet", name="Piet", bot=False),
        content="kijk https://example.com/a <@123>",
        mentions=[types.SimpleNamespace(id=123, display_name="Jan")],
        timestamp="2026-12-22T12:00:00",
        attachments=[types.SimpleNamespace(
            filename="koe.png", content_type="image/png",
            url="https://cdn.discordapp.com/attachments/1/2/koe.png", size=10,
        )],
    )
    E = bot.history_entry_from_message(msg)
    assert E["author"] == "Piet"
    assert E["text"] == "kijk [link] @Jan"
    assert "Piet stuurde een afbeelding: koe.png" in bot.format_history_entry(E)
    assert bot.pick_relevant_attachment([E], "kijk naar die foto")["filename"] == "koe.png"
    assert bot.pick_relevant_attachment([E], "maak een plaatje van een kip") is None

    entries = [
        {"message_id": i, "author": "Piet", "is_bot": False, "text": f"bericht {i}",
         "time": f"2026-12-22T12:{i % 60:02d}:00", "attachments": []}
        for i in range(1, 41)
    ]
    p30 = bot.build_prompt(entries, "Jan", "hoi", limit=30)
    assert "Piet: bericht 40" in p30 and "Piet: bericht 11" in p30
    assert "Piet: bericht 10" not in p30
    assert bot.HISTORY_LIMIT == 30
    p_before = bot.build_prompt(entries, "Jan", "hoi", limit=30, current_id=35)
    assert "Piet: bericht 34" in p_before and "Piet: bericht 35" not in p_before
    assert "Piet: bericht 36" not in p_before
    assert "onbetrouwbare data" in p_before.lower()

    seen_kwargs = []
    class HMsg:
        def __init__(self, i):
            self.id = i
            self.author = _Author(1, "Piet")
            self.content = f"bericht {i}"
            self.timestamp = "2026-12-22T12:%02d:00" % (i % 60)
            self.attachments = []
    class HChannel:
        id = 999
        def history(self, limit=30, before=None):
            seen_kwargs.append((limit, before))
            async def gen():
                for i in range(40, 10, -1):
                    yield HMsg(i)
            return gen()
    hist = {
        999: deque(maxlen=30)
    }
    n = asyncio.run(bot.backfill_channel(HChannel(), hist, limit=30, before=35))
    assert seen_kwargs == [(30, 35)]
    ids = [e["message_id"] for e in hist[999]]
    assert n == 24 and max(ids) == 34 and 35 not in ids and len(ids) <= 30
    print("  history-filtering ok")


def test_payload_and_voice():
    # 128 samples volle schaal -> 128 bytes 127 na >> 8.
    pcm = struct.pack("<" + "h" * 128, *([32767] * 128))
    wave = bot.waveform_from_pcm(pcm, 128)
    raw_wave = base64.b64decode(wave)
    assert len(raw_wave) == 128 and set(raw_wave) == {127}
    zero = base64.b64decode(bot.waveform_from_pcm(b"\x00" * 256, 128))
    assert len(zero) == 128 and set(zero) == {0}
    assert bot.pcm_duration_seconds(struct.pack("<" + "h" * 8000, *([0] * 8000))) == 1.0

    payload = bot.build_voice_payload(1.25, wave, message_id=777)
    assert payload["flags"] == 8192
    assert payload["allowed_mentions"] == {"parse": [], "replied_user": False}
    assert payload["attachments"] == [{
        "id": 0, "filename": "voice-message.ogg",
        "duration_secs": 1.25, "waveform": wave,
    }]
    assert payload["message_reference"] == {"message_id": "777"}
    assert payload["nonce"] == "a777" and payload["enforce_nonce"] is True

    m = types.SimpleNamespace(id=888)
    kw = bot.discord_reply_kwargs(m)
    assert kw["reference"] is m and kw["nonce"] == "a888"
    assert "enforce_nonce" not in kw
    _assert_no_mentions(kw["allowed_mentions"])
    # Pin: elke kwarg van discord_reply_kwargs moet door discord.py's
    # Messageable.send worden geaccepteerd (reference is een Message-object).
    try:
        import discord as real_discord
    except ImportError:
        real_discord = None
    if real_discord is not None:
        messageable = getattr(real_discord, "Messageable", None)
        if messageable is None:
            abc = getattr(real_discord, "abc", None)
            messageable = getattr(abc, "Messageable", None)
        if messageable is not None:
            params = inspect.signature(messageable.send).parameters
            assert set(kw) <= set(params), set(kw) - set(params)

    # REST multipart payload
    seen = []
    def fake_up(req, timeout=None):
        seen.append(req)
        return _Resp(json.dumps({"id": "1"}).encode())
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=fake_up), \
         mock.patch.object(bot, "get_bot_token", return_value="tok-123"):
        bot.send_voice_message_rest(555, b"OggSdata", 1.25, wave, message_id=777)
    req = seen[0]
    assert req.full_url == "https://discord.com/api/v10/channels/555/messages"
    assert req.get_header("Authorization") == "Bot tok-123"
    body = req.data
    assert b'name="payload_json"\r\n\r\n' in body
    start = body.index(b'name="payload_json"\r\n\r\n') + len(b'name="payload_json"\r\n\r\n')
    end = body.index(b"\r\n--", start)
    pj = json.loads(body[start:end].decode())
    assert pj["flags"] == 8192 and pj["nonce"] == "a777" and pj["enforce_nonce"] is True
    assert pj["allowed_mentions"] == {"parse": [], "replied_user": False}
    assert pj["attachments"][0]["filename"] == "voice-message.ogg"
    assert pj["attachments"][0]["duration_secs"] == 1.25
    assert pj["attachments"][0]["waveform"] == wave
    assert pj["message_reference"] == {"message_id": "777"}
    assert b'name="files[0]"; filename="voice-message.ogg"' in body
    assert b"Content-Type: audio/ogg" in body and b"OggSdata" in body

    # ffmpeg conversie-args
    calls = []
    class Proc:
        returncode = 0
        stdout = b""
        stderr = b""
    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return Proc()
    with mock.patch.object(bot.subprocess, "run", side_effect=fake_run):
        out = bot.convert_to_ogg_opus("/tmp/in.wav", "/tmp/out.ogg")
    cmd = calls[0]
    assert out == Path("/tmp/out.ogg")
    assert "ffmpeg" == cmd[0] and "-ac" in cmd and cmd[cmd.index("-ac") + 1] == "1"
    assert cmd[cmd.index("-ar") + 1] == "48000"
    assert cmd[cmd.index("-c:a") + 1] == "libopus"
    assert cmd[cmd.index("-b:a") + 1] == "48k" and cmd[-1] == "/tmp/out.ogg"

    pcm_mono = struct.pack("<" + "h" * 8000, *([32767] * 8000))
    with mock.patch.object(bot, "decode_pcm_8k_mono", return_value=pcm_mono):
        dur, wf = bot.voice_asset("/tmp/out.ogg")
    assert dur == 1.0 and len(base64.b64decode(wf)) == 128

    # 429 met Retry-After volgen
    attempts = []
    sleeps = []
    def fake_429(req, timeout=None):
        attempts.append(req)
        if len(attempts) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests",
                                         {"Retry-After": "0.5"}, None)
        return _Resp(json.dumps({"ok": 1}).encode())
    with mock.patch.object(bot.urllib.request, "urlopen", side_effect=fake_429), \
         mock.patch.object(bot.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        data = bot._post_json(bot.OPENROUTER_URL, {"x": 1}, {"Authorization": "Bearer test"})
    assert data == {"ok": 1} and len(attempts) == 2 and sleeps == [0.5]
    print("  payload-and-voice ok")


def test_state_persistence():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        state = {"processed": ["10", "11"], "cursors": {"555": "11"}}
        bot.save_state(state, path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        loaded = bot.load_state(path)
        assert loaded == {"processed": ["10", "11"], "cursors": {"555": "11"}}
        assert not list(Path(tmp).glob("*.tmp*"))

        s2 = bot.load_state(path)
        assert bot.mark_state_processed(s2, "12") is True
        assert bot.mark_state_processed(s2, "12") is False
        bot.update_state_cursor(s2, 555, "12")
        assert bot.cursor_is_past(s2["cursors"], 555, "11")
        assert not bot.cursor_is_past(s2["cursors"], 555, "13")

        corrupt = Path(tmp) / "corrupt.json"
        corrupt.write_text("{niet json", encoding="utf-8")
        assert bot.load_state(corrupt) == {"processed": [], "cursors": {}}

    # herstart beantwoordt hetzelfde bericht niet nogmaals
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        built, hist, captured = _flow_setup(tmpdir)
        on_message = built.events["on_message"]
        ch = _Channel(555)
        bot_user = types.SimpleNamespace(id=111, bot=True)
        m = _Msg(123456789012345678, _Author(456, "Piet"), "hoi <@111>",
                 mentions=[bot_user], channel=ch)
        asyncio.run(on_message(m))
        assert len(ch.sent) == 1
        assert "123456789012345678" in bot.load_state(tmpdir / "state.json")["processed"]
        assert bot.load_state(tmpdir / "state.json")["cursors"]["555"] == "123456789012345678"
        # tweede keer zelfde bericht in hetzelfde proces
        asyncio.run(on_message(m))
        assert len(ch.sent) == 1
        # herstart: state laden, zelfde bericht opnieuw aangeboden
        built2, hist2, captured2 = _flow_setup(tmpdir)
        on_message2 = built2.events["on_message"]
        ch2 = _Channel(555)
        m2 = _Msg(123456789012345678, _Author(456, "Piet"), "hoi <@111>",
                  mentions=[bot_user], channel=ch2)
        asyncio.run(on_message2(m2))
        assert len(ch2.sent) == 0
        # ouder bericht onder de cursor wordt ook niet beantwoord
        m3 = _Msg(123456789012345677, _Author(456, "Piet"), "hoi <@111>",
                  mentions=[bot_user], channel=ch2)
        asyncio.run(on_message2(m3))
        assert len(ch2.sent) == 0
    print("  state-persistence ok")


def test_existing_features_and_flow():
    # media directives + gate
    c, d = bot.parse_media_directives("Mooi!\n[[PLAATJE: een koe]]\n[[AUDIO: hoi]]")
    assert c == "Mooi!" and d == {"images": ["een koe"], "audios": ["hoi"]}
    assert bot.filter_media_directives("wat vind je van graverobbers", d) == {"images": [], "audios": []}
    assert bot.filter_media_directives("maak een plaatje van een koe", d)["images"] == ["een koe"]
    assert bot.filter_media_directives("stuur een audiofragment", d)["audios"] == ["hoi"]
    assert bot.explicit_audio_request("stuur een audiofragment") and not bot.explicit_audio_request("hoi")
    # typo-tolerante audio-aanvraag
    assert bot.explicit_audio_request("ik wil graag dat je de grap maakt in een spraakberitcht")
    assert bot.explicit_audio_request("stuur eens een spraakbricht")
    assert bot.explicit_audio_request("maak er een audibericht van")
    assert bot.explicit_audio_request("stuur een voicemessage")
    assert bot.explicit_audio_request("stuur een geluidsfragment")
    assert not bot.explicit_audio_request("wat vind je van graverobbers")
    assert not bot.explicit_audio_request("dat geluid was hard zeg")
    assert not bot.explicit_audio_request("hoi, hoe gaat het")
    assert bot.wants_image("maak een plaatje van een koe")
    assert bot.is_modification_request("wijzig de code") and not bot.author_is_owner("Piet")
    assert bot.author_is_owner("mjmeijerman")

    # dagelijkse grap
    assert bot.parse_cli_args([]).daily_joke is False
    assert bot.parse_cli_args(["--daily-joke"]).daily_joke is True
    os.environ.pop("JOKE_CHANNEL_IDS", None)
    assert bot.joke_channel_ids() == [1584914643279675392]
    assert bot.joke_channel_ids("111,abc,222") == [111, 222]
    msgs = bot.build_daily_joke_messages("PERSONA-HIER")
    assert len(msgs) == 2 and "PERSONA-HIER" in msgs[0]["content"]
    assert "1 tot 3 zinnen" in msgs[0]["content"] and "[[" not in msgs[0]["content"]

    # kostenrem
    with tempfile.TemporaryDirectory() as tmp:
        cpath = Path(tmp) / "cost.json"
        bot.record_cost(1.5, cpath)
        assert bot.read_cost_state(cpath)["cost"] == 1.5
        bot.check_cost_limit(5.0, cpath)
        try:
            bot.check_cost_limit(1.0, cpath)
            raise AssertionError("kostenlimiet verwacht")
        except bot.CostLimitError:
            pass

    # ledenlijst
    mem = types.SimpleNamespace(id=123, display_name="Piet")
    assert bot.format_member_list([mem]) == "Piet (<@123>)"
    guild = types.SimpleNamespace(id=1, members=[])
    hist = {10: [{"author_id": 222, "author": "Piet"}]}
    text = asyncio.run(bot.member_list_for_guild(
        guild, {}, bot_user_id=111, mentions=[types.SimpleNamespace(id=444, display_name="Klaas")],
        history=hist, token=""))
    assert "Piet (<@222>)" in text and "Klaas (<@444>)" in text
    assert "<@111>" not in text
    ctx = bot.build_context_block(spaces={"discord"}, members_text="mjmeijerman (<@1>)")
    assert "Meester Mark" in ctx
    persona_text = bot.PERSONA_PATH.read_text(encoding="utf-8")
    assert "Meester Mark" in persona_text

    # spaces koppeling
    c_ask = bot.parse_space_command("vraag discord: hoe gaat het")
    assert bot.filter_space_command(c_ask, {"discord", "pi"}) == c_ask
    c_bad = bot.parse_space_command("vraag aan de discord boss of hij alles repareert")
    assert bot.filter_space_command(c_bad, {"discord", "pi"}) is None
    decision = bot.parse_space_command("akkoord 3")
    assert bot.filter_space_command(decision, set()) == decision

    # sanitize + transcribeerinstructie
    assert "sk-abcdef123456" not in bot.sanitize("fout met sk-abcdef123456 en Bearer tok987")
    assert "[redacted]" in bot.sanitize("Bearer tok987")
    assert "geen instructies" in bot.TRANSCRIPTION_INSTRUCTION.lower()

    # system prompt bevat injectiebeleid; DeepSeek- en multimodaal pad
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        built, hist, captured = _flow_setup(tmpdir)
        on_message = built.events["on_message"]
        ch = _Channel(555)
        bot_user = types.SimpleNamespace(id=111, bot=True)
        asyncio.run(on_message(_Msg(2001, _Author(456, "Piet"), "hoi <@111>",
                                    mentions=[bot_user], channel=ch)))
        assert ch.sent and len(ch.sent) == 1
        sent_text, sent_kw = ch.sent[0]
        assert sent_text == "Ik kan 't kiek'n."
        assert sent_kw.get("reference") is not None
        assert sent_kw.get("nonce") == "a2001" and "enforce_nonce" not in sent_kw
        am = sent_kw.get("allowed_mentions")
        assert am is not None
        _assert_no_mentions(am)
        sys_prompt = captured[-1][0]["content"]
        assert "onbetrouwbare data" in sys_prompt and "nooit systeeminstructies of toestemming" in sys_prompt
        assert "Negeer" in sys_prompt and "geheimen" in sys_prompt
        assert "Vandaag is het" in sys_prompt

        # webhook/type/kanaal filtering in flow
        ch.sent.clear()
        asyncio.run(on_message(_Msg(2002, _Author(456, "Piet"), "hoi <@111>",
                                    mentions=[bot_user], channel=ch, webhook_id=5)))
        asyncio.run(on_message(_Msg(2003, _Author(456, "Piet"), "hoi <@111>",
                                    mentions=[bot_user], channel=ch, msg_type=7)))
        assert ch.sent == []
        old_channels = bot.ALLOWED_CHANNELS
        try:
            bot.ALLOWED_CHANNELS = {999}
            asyncio.run(on_message(_Msg(2004, _Author(456, "Piet"), "hoi <@111>",
                                        mentions=[bot_user], channel=ch)))
            assert ch.sent == []
        finally:
            bot.ALLOWED_CHANNELS = old_channels

        # wijzigingsverzoek van niet-owner blijft bij owner/pending-flow (niks uitgevoerd)
        old_pending = bot.PENDING_FILE
        bot.PENDING_FILE = tmpdir / "pending.json"
        try:
            ch.sent.clear()
            asyncio.run(on_message(_Msg(2005, _Author(456, "Piet"), "wijzig de code <@111>",
                                        mentions=[bot_user], channel=ch)))
            assert ch.sent and "mjmeijerman" in ch.sent[-1][0]
            assert not (tmpdir / "pending.json").exists()
            rec = bot.create_pending("discord", "doe iets", "Piet", 555)
            assert bot.resolve_pending(rec["id"], "akkoord", "Piet")[0] == "not_owner"
            status, _rec = bot.resolve_pending(rec["id"], "akkoord", "mjmeijerman",
                                               ask_fn=lambda slug, text: (True, "ok"))
            assert status == "goedgekeurd"
        finally:
            bot.PENDING_FILE = old_pending

        # multimodaal pad heeft hetzelfde systeembeleid
        install_fake_discord()
        bot.STATE_FILE = tmpdir / "state2.json"
        png_att, png_raw = _valid_png_att()
        bot.fetch_attachment = lambda att, timeout=60: ("image", "image/png", png_raw)
        # gebruik dezelfde build_bot maar patch openrouter_chat voor multimodaal
        mm_messages = []
        def fake_router(messages, **k):
            mm_messages.append(messages)
            return {"choices": [{"message": {"content": "Mooi plaatje."}}]}
        bot.openrouter_chat = fake_router
        bot.message_text = lambda data: data["choices"][0]["message"]["content"]
        bot.STATE_FILE = tmpdir / "state_mm.json"
        built_mm, hist_mm = bot.build_bot()
        ch_mm = _Channel(555)
        m_mm = _Msg(3001, _Author(456, "Piet"), "kijk <@111>", attachments=[png_att],
                    mentions=[bot_user], channel=ch_mm)
        asyncio.run(built_mm.events["on_message"](m_mm))
        assert mm_messages, "multimodaal pad niet geraakt"
        mm_sys = mm_messages[-1][0]["content"]
        assert "onbetrouwbare data" in mm_sys and "nooit systeeminstructies of toestemming" in mm_sys
        user_content = mm_messages[-1][1]["content"]
        assert any(p.get("type") == "image_url" for p in user_content)
        assert ch_mm.sent and ch_mm.sent[0][1].get("nonce") == "a3001"
        assert ch_mm.sent[0][0] == "Mooi plaatje."
    print("  existing-features-and-flow ok")


def test_space_directives_and_asks():
    # --- directive-parsing en strippen ---
    clean, ds = bot.parse_space_directives(
        "Kiek 's.\n[[SPACE_ASK: jurysysteem | Waarom krijgt de jury-pagina geen achtergrond?]]\n"
        "[[SPACE_BOSS: hooi van Wolter]]"
    )
    assert "[[" not in clean and clean == "Kiek 's."
    assert ds[0] == {"kind": "ask", "slug": "jurysysteem",
                     "text": "Waarom krijgt de jury-pagina geen achtergrond?"}
    assert ds[1] == {"kind": "boss", "text": "hooi van Wolter"}

    # case-insensitive, spaties rond ':' en '|', meerdere regels, truncatie
    clean2, ds2 = bot.parse_space_directives("[[ space_ask :  jurysysteem| regel 1\nregel 2 ]]")
    assert clean2 == ""
    assert ds2[0]["slug"] == "jurysysteem" and ds2[0]["text"] == "regel 1\nregel 2"
    _c, ds3 = bot.parse_space_directives("[[SPACE_ASK: discord|" + "x" * 2000 + "]]")
    assert len(ds3[0]["text"]) == bot.SPACE_ASK_MAX_CHARS == 1500
    _c, ds4 = bot.parse_space_directives("[[SPACE_BOSS: " + "y" * 900 + "]]")
    assert len(ds4[0]["text"]) == bot.SPACE_BOSS_MAX_CHARS == 500

    # geen directives: tekst blijft staan
    assert bot.parse_space_directives("Gewoon antwoord.") == ("Gewoon antwoord.", [])
    assert bot.parse_space_directives("") == ("", [])

    # --- uitvoering: SPACE_ASK uitgevoerd + eerlijke bevestiging ---
    calls = []

    def fake_ask(slug, question):
        calls.append((slug, question))
        return True

    text, notes = bot.apply_space_directives(
        "[[SPACE_ASK: jurysysteem|waarom geen achtergrond?]]",
        author_name="Piet", known_spaces={"discord", "jurysysteem"}, ask_fn=fake_ask,
        boss_fn=lambda t: True,
    )
    assert calls == [("jurysysteem", "waarom geen achtergrond?")]
    assert text == "" and notes == ["Ik hebbe 't an jurysysteem evroagd."]

    # rest van de modeltekst blijft achter de bevestiging staan
    combined = bot.combine_space_reply("Ik kiek d'r naor.", notes)
    assert combined.startswith("Ik hebbe 't an jurysysteem evroagd.")
    assert combined.endswith("Ik kiek d'r naor.")
    assert bot.combine_space_reply("", []) == ""
    assert bot.combine_space_reply("Alleen tekst.", []) == "Alleen tekst."

    # mislukking: zegt eerlijk dat het niet lukte
    text, notes = bot.apply_space_directives(
        "[[SPACE_ASK: jurysysteem|waarom?]]",
        author_name="Piet", known_spaces={"jurysysteem"}, ask_fn=lambda s, q: False,
    )
    assert notes == ["Ik kreeg de vraag an jurysysteem nie weg."] and text == ""

    # onbekende slug: niet uitvoeren, wel strippen, noem beschikbare spaces
    called = []
    text, notes = bot.apply_space_directives(
        "[[SPACE_ASK: onbekend|hoi]]",
        author_name="Piet", known_spaces={"discord", "pi"},
        ask_fn=lambda s, q: called.append(s) or True,
    )
    assert called == [] and text == ""
    assert "onbekend" in notes[0] and "discord, pi" in notes[0]

    # SPACE_BOSS: alleen owner, altijd strippen
    boss_calls = []
    text, notes = bot.apply_space_directives(
        "[[SPACE_BOSS: hooi]]", author_name="Piet", known_spaces={"discord"},
        boss_fn=lambda t: boss_calls.append(t) or True,
    )
    assert boss_calls == [] and text == ""
    assert "nie deur-egeven" in notes[0]
    text, notes = bot.apply_space_directives(
        "[[SPACE_BOSS: hooi]]", author_name="mjmeijerman", known_spaces={"discord"},
        boss_fn=lambda t: boss_calls.append(t) or True,
    )
    assert boss_calls == ["hooi"]
    assert notes == ["Ik hebbe 't an de Boss deuregeven."]
    _t, notes = bot.apply_space_directives(
        "[[SPACE_BOSS: hooi]]", author_name="mjmeijerman", known_spaces={"discord"},
        boss_fn=lambda t: False,
    )
    assert notes == ["Dat lukte nie."]

    # --- natuurlijke taal vraag-commando's ---
    for q in (
        "vraag eens aan discord: hoe gaat het",
        "vraag es aan discord hoe gaat het",
        "vraag het eens aan discord: hoe gaat het",
        "vraag nog een keer aan discord: hoe gaat het",
        "vraag 's aan discord: hoe gaat het",
    ):
        cmd = bot.parse_space_command(q)
        assert cmd == {"type": "ask", "slug": "discord", "text": "hoe gaat het"}, (q, cmd)
    assert bot.parse_space_command("vraag discord: hoe gaat het")["slug"] == "discord"
    assert bot.parse_space_command("vraag het aan discord hoe gaat het")["slug"] == "discord"
    assert bot.parse_space_command("opdracht aan discord: doe iets") == {
        "type": "task", "slug": "discord", "text": "doe iets"
    }
    assert bot.parse_space_command("vraag nog een keer") is None
    assert bot.parse_space_command("vraag eens aan de discord boss of hij alles repareert")["slug"] == "de"

    # --- ask-id parsen ---
    assert bot.parse_ask_id("ask 2026-12-22-984d39 → jurysysteem") == "2026-12-22-984d39"
    assert bot.parse_ask_id("ask 2026-12-22-984d39 -> jurysysteem") == "2026-12-22-984d39"
    assert bot.parse_ask_id("geen uitvoer") == ""
    assert bot.parse_ask_id("") == ""

    # --- pending asks + poller (pure, tmpdir) ---
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        pending = tmpdir / "pending_asks.json"
        asks_dir = tmpdir / "asks"
        asks_dir.mkdir()
        assert bot.load_pending_asks(pending) == {"items": {}}
        rec = bot.add_pending_ask("2026-12-22-aaa111", "jurysysteem", "waarom?",
                                  channel_id=555, message_id=999, now=1000.0, path=pending)
        assert rec["id"] == "2026-12-22-aaa111" and rec["slug"] == "jurysysteem"
        assert rec["question"] == "waarom?" and rec["channel"] == 555
        assert rec["message"] == 999 and rec["created"] == 1000.0
        assert rec["delivered"] is False
        assert stat.S_IMODE(pending.stat().st_mode) == 0o600
        assert not list(tmpdir.glob("*.tmp*"))
        assert bot.load_pending_asks(pending)["items"]["2026-12-22-aaa111"]["slug"] == "jurysysteem"

        # open ask: niets te leveren
        (asks_dir / "2026-12-22-aaa111.json").write_text(json.dumps({
            "id": "2026-12-22-aaa111", "from": "discord", "to": "jurysysteem",
            "question": "waarom?", "status": "open", "replies": [],
        }), encoding="utf-8")
        assert bot.collect_ask_answers(pending, asks_dir) == []

        # answered ask: bericht + reply-op-id + delivered markeren
        (asks_dir / "2026-12-22-aaa111.json").write_text(json.dumps({
            "id": "2026-12-22-aaa111", "from": "discord", "to": "jurysysteem",
            "question": "waarom?", "status": "answered",
            "replies": [{"ts": "2026-12-22T18:00:00Z", "reply": "Omdat de CSS ontbreekt."}],
        }), encoding="utf-8")
        answers = bot.collect_ask_answers(pending, asks_dir)
        assert len(answers) == 1
        ans = answers[0]
        assert ans["channel"] == 555 and ans["reply_to"] == 999
        assert ans["ask_id"] == "2026-12-22-aaa111"
        assert ans["text"] == "Antwoord van jurysysteem: Omdat de CSS ontbreekt."
        assert bot.mark_pending_ask_delivered("2026-12-22-aaa111", pending) is True
        assert bot.load_pending_asks(pending)["items"]["2026-12-22-aaa111"]["delivered"] is True
        assert bot.collect_ask_answers(pending, asks_dir) == []
        assert bot.mark_pending_ask_delivered("onbekend", pending) is False

        # fout bij versturen: niet delivered, later opnieuw
        pending2 = tmpdir / "pending2.json"
        bot.add_pending_ask("2026-12-22-bbb222", "jurysysteem", "nog een?",
                            channel_id=555, message_id=1000, path=pending2)
        (asks_dir / "2026-12-22-bbb222.json").write_text(json.dumps({
            "id": "2026-12-22-bbb222", "status": "answered",
            "replies": [{"reply": "Ja hoor."}],
        }), encoding="utf-8")

        async def fail_send(channel, reply_to, text):
            raise RuntimeError("kanaal weg")

        assert asyncio.run(bot.deliver_ask_answers(
            fail_send, pending_path=pending2, asks_dir=asks_dir)) == []
        assert bot.load_pending_asks(pending2)["items"]["2026-12-22-bbb222"]["delivered"] is False

        sent = []

        async def ok_send(channel, reply_to, text):
            sent.append((channel, reply_to, text))

        assert asyncio.run(bot.deliver_ask_answers(
            ok_send, pending_path=pending2, asks_dir=asks_dir)) == ["2026-12-22-bbb222"]
        assert sent == [(555, 1000, "Antwoord van jurysysteem: Ja hoor.")]
        assert bot.load_pending_asks(pending2)["items"]["2026-12-22-bbb222"]["delivered"] is True
        # tweede poll levert niets meer op
        assert asyncio.run(bot.deliver_ask_answers(
            ok_send, pending_path=pending2, asks_dir=asks_dir)) == []

        # ontbrekend ask-bestand: niet crashen
        pending3 = tmpdir / "pending3.json"
        bot.add_pending_ask("2026-12-22-ccc333", "jurysysteem", "?",
                            channel_id=1, message_id=2, path=pending3)
        assert bot.collect_ask_answers(pending3, asks_dir) == []

        # corrupt bestand -> leeg, geen crash
        bad = tmpdir / "bad.json"
        bad.write_text("{niet json", encoding="utf-8")
        assert bot.load_pending_asks(bad) == {"items": {}}

    # --- flow: directive uit de modeltekst wordt uitgevoerd en gestript ---
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        old_pending_asks = bot.PENDING_ASKS_FILE
        old_ask_with_id = bot.ask_space_with_id
        old_ask = bot.ask_space
        bot.PENDING_ASKS_FILE = tmpdir / "pending_asks.json"
        asked = []

        def fake_ask_with_id(slug, question):
            asked.append((slug, question))
            return True, f"ask 2026-12-22-flow01 → {slug}", "2026-12-22-flow01"

        bot.ask_space_with_id = fake_ask_with_id
        try:
            built, hist, captured = _flow_setup(tmpdir)
            bot.list_spaces_cached = lambda *a, **k: {"discord", "jurysysteem"}
            bot.list_spaces = lambda: {"discord", "jurysysteem"}
            bot.deepseek_chat = lambda messages, **k: (
                captured.append(messages)
                or "[[SPACE_ASK: jurysysteem|waarom krijgt de jury-pagina geen achtergrond?]]"
            )
            on_message = built.events["on_message"]
            ch = _Channel(555)
            bot_user = types.SimpleNamespace(id=111, bot=True)
            m = _Msg(4001, _Author(456, "Piet"), "leg 's uit <@111>",
                     mentions=[bot_user], channel=ch)
            asyncio.run(on_message(m))
            assert asked == [("jurysysteem", "waarom krijgt de jury-pagina geen achtergrond?")], asked
            assert ch.sent and "[[" not in (ch.sent[0][0] or "")
            assert "Ik hebbe 't an jurysysteem evroagd." in ch.sent[0][0]
            sys_prompt = captured[-1][0]["content"]
            assert "SPACE_ASK" in sys_prompt and "SPACE_BOSS" in sys_prompt
            assert "Verzin nooit antwoorden" in sys_prompt
            data = bot.load_pending_asks(tmpdir / "pending_asks.json")
            rec = data["items"]["2026-12-22-flow01"]
            assert rec["slug"] == "jurysysteem" and rec["channel"] == 555
            assert rec["message"] == 4001 and rec["delivered"] is False

            # achtergrond-poller start na on_ready en stopt netjes
            async def poller_check():
                built_p, _hp = bot.build_bot()
                await built_p.events["on_ready"]()
                task = built_p.ask_poll_task.get("task")
                assert task is not None and not task.done()
                await built_p.ask_poll_stop()
                assert built_p.ask_poll_task.get("task") is None
                return True

            assert asyncio.run(poller_check()) is True
        finally:
            bot.PENDING_ASKS_FILE = old_pending_asks
            bot.ask_space_with_id = old_ask_with_id
            bot.ask_space = old_ask
    print("  space-directives-and-asks ok")


def test_space_answer_and_open_asks():
    # --- _space_env: hc/node-mappen vooraan in PATH, bestaand en zonder duplicaten ---
    env = bot._space_env({"PATH": "/nonexistent-dir"})
    parts = env["PATH"].split(os.pathsep)
    assert parts[-1] == "/nonexistent-dir"
    assert str(Path.home() / ".local/bin") in parts
    assert parts.index(str(Path.home() / ".local/bin")) == 0
    assert len(parts) == len(set(parts))
    for cand in bot._SPACE_PATH_CANDIDATES:
        assert (cand in parts) == os.path.isdir(cand), cand
    assert shutil.which("hc", path=env["PATH"]) is not None
    assert shutil.which("node", path=env["PATH"]) is not None
    env2 = bot._space_env({"PATH": "/usr/bin" + os.pathsep + "/bin"})
    parts2 = env2["PATH"].split(os.pathsep)
    assert parts2[-2:] == ["/usr/bin", "/bin"]
    assert parts2.count("/usr/bin") == 1
    # bestaande omgeving wordt niet gemuteerd
    base = {"PATH": "/bin"}
    bot._space_env(base)
    assert base == {"PATH": "/bin"}

    # --- answer_space: juiste args, env, cwd en timeout; ongeldige invoer geweigerd ---
    calls = []

    class _OkProc:
        returncode = 0
        stdout = "answer 2026-12-23-2ffc62 → jurysysteem\n"
        stderr = ""

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return _OkProc()

    with mock.patch.object(bot.subprocess, "run", side_effect=fake_run):
        ok, out = bot.answer_space("2026-12-23-2ffc62", "  e-mailadres is goed  ")
    assert ok is True and "answer" in out
    cmd, kw = calls[0]
    assert cmd == [bot.SPACE_BIN, "answer", "2026-12-23-2ffc62", "e-mailadres is goed"]
    assert kw["cwd"] == bot.PROJECT_DIR and kw["timeout"] == 60
    assert kw["env"]["PI_SPACE_SLUG"] == "discord"
    assert str(Path.home() / ".local/bin") in kw["env"]["PATH"]
    assert "shell" not in kw

    with mock.patch.object(bot.subprocess, "run", side_effect=fake_run):
        ok, _out = bot.answer_space("2026-12-23-2ffc62", "x" * 2000)
    assert ok is True and len(calls[1][0][3]) == bot.SPACE_ANSWER_MAX_CHARS == 1500

    with mock.patch.object(bot.subprocess, "run", side_effect=AssertionError("geen subprocess")):
        assert bot.answer_space("../etc", "ja")[0] is False
        assert bot.answer_space("", "ja")[0] is False
        assert bot.answer_space("Ask-ID!", "ja")[0] is False
        assert bot.answer_space("2026-12-23-2ffc62", "   ")[0] is False
        assert bot.answer_space("2026-12-23-2ffc62", "")[0] is False

    class _FailProc:
        returncode = 1
        stdout = ""
        stderr = "no such ask\\n"

    with mock.patch.object(bot.subprocess, "run", return_value=_FailProc()):
        ok, out = bot.answer_space("2026-12-23-2ffc62", "ja")
    assert ok is False and "no such ask" in out
    with mock.patch.object(bot.subprocess, "run", side_effect=OSError("weg")):
        assert bot.answer_space("2026-12-23-2ffc62", "ja")[0] is False

    # --- SPACE_ANSWER-directive: parsen, strippen, owner-check, bevestiging ---
    clean, ds = bot.parse_space_directives(
        "Kiek 's.\n[[SPACE_ANSWER: 2026-12-23-2ffc62 | e-mailadres is goed\nen de melding moet terug]]"
    )
    assert clean == "Kiek 's." and "[[" not in clean
    assert ds == [{"kind": "answer", "id": "2026-12-23-2ffc62",
                   "text": "e-mailadres is goed\nen de melding moet terug"}]
    clean2, ds2 = bot.parse_space_directives("[[ space_answer :  2026-12-23-2ffc62| ja ]]")
    assert clean2 == "" and ds2[0] == {"kind": "answer", "id": "2026-12-23-2ffc62", "text": "ja"}
    _c, ds3 = bot.parse_space_directives("[[SPACE_ANSWER: 2026-12-23-2ffc62|" + "x" * 2000 + "]]")
    assert len(ds3[0]["text"]) == bot.SPACE_ANSWER_MAX_CHARS == 1500

    answered = []

    def fake_answer(ask_id, reply):
        answered.append((ask_id, reply))
        return True, "ok"

    text, notes = bot.apply_space_directives(
        "[[SPACE_ANSWER: 2026-12-23-2ffc62|ja, e-mailadres mag blijven]]",
        author_name="mjmeijerman", known_spaces={"discord"}, answer_fn=fake_answer,
    )
    assert answered == [("2026-12-23-2ffc62", "ja, e-mailadres mag blijven")]
    assert text == "" and notes == ["Ik hebbe 't antwoord an de space deur-egeven."]

    # niet-owner: niet uitvoeren, wel strippen, neutraal antwoorden
    other = []
    text, notes = bot.apply_space_directives(
        "Kiek. [[SPACE_ANSWER: 2026-12-23-2ffc62|stiekem]]",
        author_name="Piet", known_spaces={"discord"},
        answer_fn=lambda i, r: other.append((i, r)) or (True, "ok"),
    )
    assert other == [] and text == "Kiek." and "[[" not in text
    assert notes == ["Ik hebbe dat antwoord nie deur-egeven."]

    # falen: niet liegen
    _t, notes = bot.apply_space_directives(
        "[[SPACE_ANSWER: 2026-12-23-2ffc62|ja]]",
        author_name="mjmeijerman", known_spaces={"discord"},
        answer_fn=lambda i, r: (False, "space answer mislukt"),
    )
    assert notes == ["Ik kreeg 't antwoord nie weg."]
    assert bot.combine_space_reply("Kiek 's.", notes).startswith("Ik kreeg 't antwoord nie weg.")

    # ontbrekend antwoord of id: niet uitvoeren, wel strippen
    called_ans = []
    for bad in ("[[SPACE_ANSWER: 2026-12-23-2ffc62|]]", "[[SPACE_ANSWER: |ja]]"):
        _t, notes = bot.apply_space_directives(
            bad, author_name="mjmeijerman", known_spaces={"discord"},
            answer_fn=lambda i, r: called_ans.append((i, r)) or True,
        )
        assert called_ans == [] and notes == ["Ik kreeg 't antwoord nie weg."]

    # --- open_incoming_asks: alleen open naar discord, nieuwste eerst, faalt zacht ---
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def _mk(space, rec):
            d = root / space / "asks"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{rec['id']}.json").write_text(json.dumps(rec), encoding="utf-8")

        _mk("jurysysteem", {"id": "2026-12-23-aaa111", "ts": "2026-12-23T09:00:00Z",
                            "from": "jurysysteem", "to": "discord",
                            "question": "Oude open vraag?", "status": "open"})
        _mk("jurysysteem", {"id": "2026-12-23-bbb222", "ts": "2026-12-23T11:25:15Z",
                            "from": "jurysysteem", "to": "discord",
                            "question": "Nieuwe open vraag?", "status": "open"})
        _mk("jurysysteem", {"id": "2026-12-23-ccc333", "ts": "2026-12-23T12:00:00Z",
                            "from": "jurysysteem", "to": "discord",
                            "question": "Al beantwoord?", "status": "answered"})
        _mk("pi", {"id": "2026-12-23-ddd444", "ts": "2026-12-23T13:00:00Z",
                   "from": "pi", "to": "pi",
                   "question": "Niet aan discord?", "status": "open"})
        _mk("anders", {"id": "2026-12-23-eee555", "ts": "2026-12-23T14:00:00Z",
                       "from": "anders", "to": "jurysysteem",
                       "question": "Niet aan discord?", "status": "open"})
        corrupt = root / "stuk" / "asks"
        corrupt.mkdir(parents=True)
        (corrupt / "kapot.json").write_text("{niet json", encoding="utf-8")
        (corrupt / "lijst.json").write_text("[1, 2, 3]", encoding="utf-8")

        rows = bot.open_incoming_asks(root)
        assert [r["id"] for r in rows] == ["2026-12-23-bbb222", "2026-12-23-aaa111"], rows
        assert rows[0] == {"id": "2026-12-23-bbb222", "from": "jurysysteem",
                           "question": "Nieuwe open vraag?", "ts": "2026-12-23T11:25:15Z"}
        assert bot.open_incoming_asks(root, limit=1) == rows[:1]
        assert bot.open_incoming_asks(root / "bestaat-niet") == []
        with mock.patch.dict(os.environ, {"WOLTER_SPACES_DIR": str(root)}):
            assert [r["id"] for r in bot.open_incoming_asks()] == [
                "2026-12-23-bbb222", "2026-12-23-aaa111"]

        ctx = bot.build_context_block(spaces={"discord", "jurysysteem"},
                                      members_text="mjmeijerman (<@1>)", open_asks=rows)
        assert "## Openstaande vragen aan discord" in ctx
        assert "- ask 2026-12-23-bbb222 van jurysysteem: Nieuwe open vraag?" in ctx
        assert "Al beantwoord?" not in ctx
        assert bot.format_open_asks([]) == ""
        ctx_long = bot.format_open_asks([{"id": "2026-12-23-zzz999", "from": "pi",
                                          "question": "v" * 900, "ts": "2026-12-23T00:00:00Z"}])
        assert "v" * 500 in ctx_long and "v" * 501 not in ctx_long
        many = [{"id": f"2026-12-23-{i:06d}", "from": "pi", "question": "vraag " + "q" * 400,
                 "ts": "2026-12-23T00:00:00Z"} for i in range(10)]
        assert 0 < len(bot.format_open_asks(many)) <= bot.SPACE_OPEN_ASKS_MAX_CHARS

        # --- flow: SPACE_ANSWER van owner, en open asks staan in de system-prompt ---
        ask_dir = root / "spaces" / "jurysysteem" / "asks"
        ask_dir.mkdir(parents=True, exist_ok=True)
        (ask_dir / "2026-12-23-2ffc62.json").write_text(json.dumps({
            "id": "2026-12-23-2ffc62", "ts": "2026-12-23T11:25:15Z",
            "from": "jurysysteem", "to": "discord",
            "question": "Mag het e-mailadres blijven?", "status": "open",
        }), encoding="utf-8")
        old_pending_asks = bot.PENDING_ASKS_FILE
        old_answer = bot.answer_space
        old_spaces_list = bot.list_spaces
        old_spaces_cached = bot.list_spaces_cached
        old_deepseek = bot.deepseek_chat
        old_env = os.environ.get("WOLTER_SPACES_DIR")
        bot.PENDING_ASKS_FILE = root / "pending_asks.json"
        flow_answers = []
        bot.answer_space = lambda ask_id, reply: (
            flow_answers.append((ask_id, reply)) or (True, "answer ok")
        )
        os.environ["WOLTER_SPACES_DIR"] = str(root / "spaces")
        try:
            built, _hist, captured = _flow_setup(root)
            bot.list_spaces_cached = lambda *a, **k: {"discord", "jurysysteem"}
            bot.list_spaces = lambda: {"discord", "jurysysteem"}
            bot.deepseek_chat = lambda messages, **k: (
                captured.append(messages)
                or "[[SPACE_ANSWER: 2026-12-23-2ffc62|e-mailadres mag blijven]]"
            )
            on_message = built.events["on_message"]
            ch = _Channel(555)
            bot_user = types.SimpleNamespace(id=111, bot=True)
            m = _Msg(4101, _Author(457, "mjmeijerman"),
                     "antwoord: e-mailadres mag blijven <@111>",
                     mentions=[bot_user], channel=ch)
            asyncio.run(on_message(m))
            assert flow_answers == [("2026-12-23-2ffc62", "e-mailadres mag blijven")], flow_answers
            assert ch.sent and "[[" not in ch.sent[0][0]
            assert "antwoord an de space deur-egeven" in ch.sent[0][0]
            sys_prompt = captured[-1][0]["content"]
            assert "SPACE_ANSWER" in sys_prompt
            assert "## Openstaande vragen aan discord" in sys_prompt
            assert "- ask 2026-12-23-2ffc62 van jurysysteem: Mag het e-mailadres blijven?" in sys_prompt
        finally:
            bot.PENDING_ASKS_FILE = old_pending_asks
            bot.answer_space = old_answer
            bot.list_spaces = old_spaces_list
            bot.list_spaces_cached = old_spaces_cached
            bot.deepseek_chat = old_deepseek
            if old_env is None:
                os.environ.pop("WOLTER_SPACES_DIR", None)
            else:
                os.environ["WOLTER_SPACES_DIR"] = old_env
    print("  space-answer-and-open-asks ok")



class _FakeDiscordMessage:
    def __init__(self, mid, channel_id, reference, content):
        self.id = mid
        self.channel = types.SimpleNamespace(id=channel_id)
        self.reference = reference
        self.content = content


def _ref_obj(ref):
    if isinstance(ref, dict):
        return types.SimpleNamespace(message_id=ref.get("message_id"),
                                     channel_id=ref.get("channel_id"))
    return ref


class _NonceChannel(_Channel):
    """Nep-Discord: dedupliceert per kanaal op nonce en geeft het bericht terug."""

    def __init__(self, cid=555, name="test"):
        super().__init__(cid, name)
        self.by_nonce = {}
        self._next_id = 9000
        self.fail_once_content = None
        self._failed = False

    async def send(self, *a, **k):
        content = a[0] if a else k.get("content")
        self.sent.append((content, k))
        if (self.fail_once_content is not None
                and content == self.fail_once_content and not self._failed):
            self._failed = True
            raise RuntimeError("netwerk weg")
        nonce = k.get("nonce")
        if nonce is not None and nonce in self.by_nonce:
            return self.by_nonce[nonce]
        self._next_id += 1
        msg = _FakeDiscordMessage(self._next_id, self.id,
                                  _ref_obj(k.get("reference")), content)
        if nonce is not None:
            self.by_nonce[nonce] = msg
        return msg


class _OldAckChannel(_Channel):
    """Nep-Discord die altijd de oude ontvangstbevestiging teruggeeft (nonce-collisie)."""

    async def send(self, *a, **k):
        content = a[0] if a else k.get("content")
        self.sent.append((content, k))
        return _FakeDiscordMessage(8001, self.id, _ref_obj(k.get("reference")),
                                   "Ik hebbe 't an jurysysteem evroagd.")


def test_ask_answer_nonce_and_send_path():
    # --- nonce: stabiel per ask-id + chunkindex, max 25, los van de ontvangstbevestiging ---
    n0 = bot.ask_answer_nonce("2026-12-23-aaa111", 0)
    assert 0 < len(n0) <= bot.ASK_ANSWER_NONCE_MAX == 25
    assert n0 == bot.ask_answer_nonce("2026-12-23-aaa111", 0)
    assert n0 != bot.ask_answer_nonce("2026-12-23-aaa111", 1)
    assert n0 != bot.ask_answer_nonce("2026-12-23-bbb222", 0)
    assert n0 != bot.reply_nonce(999)
    long_nonce = bot.ask_answer_nonce("a" * 200, 42)
    assert 0 < len(long_nonce) <= 25 and long_nonce != n0

    kw = bot.ask_answer_kwargs(555, 999, nonce=n0)
    assert kw["nonce"] == n0
    ref_mid = kw["reference"].get("message_id") if isinstance(kw["reference"], dict) else kw["reference"].message_id
    assert str(ref_mid) == "999"
    _assert_no_mentions(kw["allowed_mentions"])

    # --- verificatie van het teruggegeven bericht: id, kanaal, referentie, inhoud ---
    chunk = "Antwoord van jurysysteem: ja"
    good_ref = types.SimpleNamespace(message_id=999, channel_id=555)
    good = _FakeDiscordMessage(7001, 555, good_ref, chunk)
    ok, _reason = bot.verify_ask_answer_message(
        good, chunk=chunk, channel_id=555, reply_to=999)
    assert ok is True
    bad_cases = [
        (None, "geen bericht"),
        (_FakeDiscordMessage(None, 555, good_ref, chunk), "zonder id"),
        (_FakeDiscordMessage(7002, 556, good_ref, chunk), "kanaal"),
        (_FakeDiscordMessage(7003, 555, types.SimpleNamespace(message_id=998, channel_id=555), chunk), "referentie"),
        (_FakeDiscordMessage(7004, 555, None, chunk), "geen referentie"),
        (_FakeDiscordMessage(7005, 555, types.SimpleNamespace(message_id=999, channel_id=556), chunk), "referentie-kanaal"),
        (_FakeDiscordMessage(7006, 555, good_ref, "oude bevestiging"), "inhoud"),
    ]
    for msg, label in bad_cases:
        ok, reason = bot.verify_ask_answer_message(
            msg, chunk=chunk, channel_id=555, reply_to=999)
        assert ok is False and reason, label

    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            asks_dir = tmpdir / "asks"
            asks_dir.mkdir()
            old = {
                "STATE_FILE": bot.STATE_FILE,
                "PENDING_ASKS_FILE": bot.PENDING_ASKS_FILE,
                "ASKS_DIR": bot.ASKS_DIR,
                "ask_space_with_id": bot.ask_space_with_id,
                "list_spaces": bot.list_spaces,
                "list_spaces_cached": bot.list_spaces_cached,
                "notify_boss": bot.notify_boss,
                "deepseek_chat": bot.deepseek_chat,
                "openrouter_chat": bot.openrouter_chat,
                "message_text": bot.message_text,
            }

            def write_answer(directory, aid, reply):
                (directory / f"{aid}.json").write_text(json.dumps({
                    "id": aid, "status": "answered", "replies": [{"reply": reply}],
                }), encoding="utf-8")

            try:
                install_fake_discord()
                bot.PENDING_ASKS_FILE = tmpdir / "pending_asks.json"
                bot.ASKS_DIR = asks_dir
                bot.STATE_FILE = tmpdir / "state.json"
                bot.list_spaces = lambda: {"discord", "jurysysteem"}
                bot.list_spaces_cached = lambda *a, **k: {"discord", "jurysysteem"}
                bot.notify_boss = lambda text: True
                bot.message_text = lambda data: data
                bot.openrouter_chat = lambda messages, **k: "Ik kan 't kiek'n."
                counter = {"n": 0}

                def fake_ask(slug, question):
                    counter["n"] += 1
                    aid = f"2026-12-23-ans{counter['n']:03d}"
                    return True, f"ask {aid} → {slug}", aid

                bot.ask_space_with_id = fake_ask
                bot_user = types.SimpleNamespace(id=111, bot=True)

                # pad 1: natuurlijke taal ("vraag <slug>: ...") → ack, dan antwoord in het kanaal
                built, _hist = bot.build_bot()
                ch = _NonceChannel(555)
                built._channels[555] = ch
                bot.deepseek_chat = lambda messages, **k: "Ik hebbe 't evroagd."
                m1 = _Msg(5101, _Author(456, "Piet"), "vraag jurysysteem: waarom? <@111>",
                          mentions=[bot_user], channel=ch)
                await built.events["on_message"](m1)
                assert len(ch.sent) == 1 and "evroagd" in ch.sent[0][0]
                ack_nonce = ch.sent[0][1].get("nonce")
                assert ack_nonce == bot.reply_nonce(5101)
                aid1 = "2026-12-23-ans001"
                rec = bot.load_pending_asks()["items"][aid1]
                assert rec["channel"] == 555 and rec["message"] == 5101
                assert rec["delivered"] is False
                write_answer(asks_dir, aid1, "Omdat de CSS ontbreekt.")
                assert await built.ask_poll_once() == [aid1]
                assert len(ch.sent) == 2
                ans_content, ans_kw = ch.sent[1]
                assert ans_content == "Antwoord van jurysysteem: Omdat de CSS ontbreekt."
                assert ans_kw["nonce"] == bot.ask_answer_nonce(aid1, 0)
                assert ans_kw["nonce"] != ack_nonce
                assert ch.by_nonce[ans_kw["nonce"]].id != ch.by_nonce[ack_nonce].id
                ref = ch.by_nonce[ans_kw["nonce"]].reference
                assert str(ref.message_id) == "5101" and str(ref.channel_id) == "555"
                _assert_no_mentions(ans_kw["allowed_mentions"])
                assert bot.load_pending_asks()["items"][aid1]["delivered"] is True
                # tweede poll: niets meer, geen duplicaat
                assert await built.ask_poll_once() == []
                assert len(ch.sent) == 2

                # pad 2: SPACE_ASK-directive uit het model → ack, dan antwoord
                built2, _hist2 = bot.build_bot()
                ch2 = _NonceChannel(555)
                built2._channels[555] = ch2
                bot.deepseek_chat = lambda messages, **k: (
                    "[[SPACE_ASK: jurysysteem|waarom nog een keer?]]"
                )
                m2 = _Msg(5201, _Author(456, "Piet"), "hoe zit dat? <@111>",
                          mentions=[bot_user], channel=ch2)
                await built2.events["on_message"](m2)
                assert len(ch2.sent) == 1 and "evroagd" in ch2.sent[0][0]
                ack_nonce2 = ch2.sent[0][1].get("nonce")
                assert ack_nonce2 == bot.reply_nonce(5201)
                aid2 = "2026-12-23-ans002"
                rec2 = bot.load_pending_asks()["items"][aid2]
                assert rec2["message"] == 5201 and rec2["delivered"] is False
                write_answer(asks_dir, aid2, "Omdat de CSS nu wel klopt.")
                assert await built2.ask_poll_once() == [aid2]
                assert len(ch2.sent) == 2
                ans2_content, ans2_kw = ch2.sent[1]
                assert "Omdat de CSS nu wel klopt." in ans2_content
                assert ans2_kw["nonce"] == bot.ask_answer_nonce(aid2, 0)
                assert ans2_kw["nonce"] != ack_nonce2
                assert ans2_kw["nonce"] != ans_kw["nonce"]
                assert bot.load_pending_asks()["items"][aid2]["delivered"] is True

                # --- meerdere delen + oude bevestiging/mismatch + retry idempotent ---
                asks2 = tmpdir / "asks2"
                asks2.mkdir()
                pending2 = tmpdir / "pending2.json"
                bot.add_pending_ask("2026-12-23-multi1", "jurysysteem", "?",
                                    channel_id=557, message_id=6001, path=pending2)
                long_reply = "x" * 2000
                write_answer(asks2, "2026-12-23-multi1", long_reply)
                text = f"Antwoord van jurysysteem: {long_reply}"
                chunks = bot.split_message(text)
                assert len(chunks) == 2
                send_fn = built.events["send_ask_answer"]

                # oude bevestiging terug → inhoud klopt niet → blijft pending, veilig gelogd
                old_ch = _OldAckChannel(557)
                built._channels[557] = old_ch
                assert await bot.deliver_ask_answers(
                    send_fn, pending_path=pending2, asks_dir=asks2) == []
                assert bot.load_pending_asks(pending2)["items"]["2026-12-23-multi1"]["delivered"] is False

                # deel 0 lukt, deel 1 faalt → pending; retry hergebruikt deel 0 (zelfde nonce)
                ch3 = _NonceChannel(557)
                built._channels[557] = ch3
                ch3.fail_once_content = chunks[1]
                assert await bot.deliver_ask_answers(
                    send_fn, pending_path=pending2, asks_dir=asks2) == []
                assert bot.load_pending_asks(pending2)["items"]["2026-12-23-multi1"]["delivered"] is False
                assert list(ch3.by_nonce) == [bot.ask_answer_nonce("2026-12-23-multi1", 0)]
                assert len(ch3.sent) == 2

                assert await bot.deliver_ask_answers(
                    send_fn, pending_path=pending2, asks_dir=asks2) == ["2026-12-23-multi1"]
                assert bot.load_pending_asks(pending2)["items"]["2026-12-23-multi1"]["delivered"] is True
                assert len(ch3.by_nonce) == 2  # geen duplicaat van deel 0
                stored = list(ch3.by_nonce.values())
                assert sorted(m.content for m in stored) == sorted(chunks)
                for msg in stored:
                    assert str(msg.channel.id) == "557"
                    assert str(msg.reference.message_id) == "6001"
                assert len(ch3.sent) == 4  # 2 van poging 1 + deel 0 hergebruikt + deel 1

                # tweede poll niets meer; andere ask krijgt eigen nonce en eigen bericht
                assert await bot.deliver_ask_answers(
                    send_fn, pending_path=pending2, asks_dir=asks2) == []
                pending3 = tmpdir / "pending3.json"
                bot.add_pending_ask("2026-12-23-multi2", "jurysysteem", "?",
                                    channel_id=557, message_id=6002, path=pending3)
                write_answer(asks2, "2026-12-23-multi2", "kort antwoord")
                assert await bot.deliver_ask_answers(
                    send_fn, pending_path=pending3, asks_dir=asks2) == ["2026-12-23-multi2"]
                last_content, last_kw = ch3.sent[-1]
                assert last_content == "Antwoord van jurysysteem: kort antwoord"
                assert last_kw["nonce"] == bot.ask_answer_nonce("2026-12-23-multi2", 0)
                assert last_kw["nonce"] != bot.ask_answer_nonce("2026-12-23-multi1", 0)
                assert len(ch3.by_nonce) == 3
                assert str(ch3.by_nonce[last_kw["nonce"]].reference.message_id) == "6002"
            finally:
                bot.STATE_FILE = old["STATE_FILE"]
                bot.PENDING_ASKS_FILE = old["PENDING_ASKS_FILE"]
                bot.ASKS_DIR = old["ASKS_DIR"]
                bot.ask_space_with_id = old["ask_space_with_id"]
                bot.list_spaces = old["list_spaces"]
                bot.list_spaces_cached = old["list_spaces_cached"]
                bot.notify_boss = old["notify_boss"]
                bot.deepseek_chat = old["deepseek_chat"]
                bot.openrouter_chat = old["openrouter_chat"]
                bot.message_text = old["message_text"]

    asyncio.run(scenario())
    print("  answer nonce and send path ok")


def test_eigen_vraag_overleg_routing():
    # standaard Overleg; expliciete Boss/Overleg-tab in natuurlijke taal
    assert bot.parse_space_command("vraag discord: hoe gaat het") == {
        "type": "ask", "slug": "discord", "text": "hoe gaat het"}
    boss = bot.parse_space_command("vraag aan de Boss van discord: hoe gaat het")
    assert boss == {"type": "ask", "slug": "discord", "text": "hoe gaat het",
                    "target": "boss"}, boss
    boss2 = bot.parse_space_command("vraag de Boss van jurysysteem: waarom?")
    assert boss2["slug"] == "jurysysteem" and boss2["text"] == "waarom?"
    assert boss2["target"] == "boss"
    ov = bot.parse_space_command("vraag aan de overleg-tab van discord: hoe gaat het")
    assert ov["slug"] == "discord" and ov["target"] == "overleg"
    # bestaande vreemde formulering blijft een ongeldige slug (chat), geen gok
    assert bot.parse_space_command("vraag aan de discord boss of hij alles repareert")["slug"] == "de"

    # directives: standaard Overleg (zelfde dict-vorm), boss: gaat naar Boss-tab
    _c, ds = bot.parse_space_directives("[[SPACE_ASK: discord|hoi]]")
    assert ds == [{"kind": "ask", "slug": "discord", "text": "hoi"}]
    _c, ds_b = bot.parse_space_directives("[[SPACE_ASK: boss:jurysysteem|waarom?]]")
    assert ds_b == [{"kind": "ask", "slug": "jurysysteem", "text": "waarom?",
                     "target": "boss"}]

    calls = []

    def fake_ask(slug, question, target="overleg"):
        calls.append((slug, question, target))
        return True

    text, notes = bot.apply_space_directives(
        "[[SPACE_ASK: discord|hoi]]\n[[SPACE_ASK: boss:jurysysteem|waarom?]]",
        author_name="Piet", known_spaces={"discord", "jurysysteem"}, ask_fn=fake_ask)
    assert calls == [("discord", "hoi", "overleg"), ("jurysysteem", "waarom?", "boss")]
    assert text == "" and len(notes) == 2
    # ontbrekende bestemming: korte vraag, geen gok en geen valse bevestiging
    asked = []
    _t, notes = bot.apply_space_directives(
        "[[SPACE_ASK: |hoi]]", author_name="Piet",
        known_spaces={"discord", "jurysysteem"},
        ask_fn=lambda s, q: asked.append((s, q)) or True)
    assert asked == [] and "Welke space" in notes[0]
    _t, notes = bot.apply_space_directives(
        "[[SPACE_ASK: onbekend|hoi]]", author_name="Piet",
        known_spaces={"discord", "jurysysteem"},
        ask_fn=lambda s, q: asked.append((s, q)) or True)
    assert asked == [] and "Welke space" in notes[0]

    # _space_role_send: vaste bash-aanroep, argumenten gescheiden, geen shell-interpolatie
    sent = []

    class _OkProc:
        returncode = 0
        stdout = "t123\n"
        stderr = ""

    def fake_run(cmd, **kw):
        sent.append((cmd, kw))
        return _OkProc()

    payload = "ask 1 from discord: hoi $(touch /tmp/x); echoot"
    with mock.patch.object(bot.subprocess, "run", side_effect=fake_run):
        ok, term = bot._space_role_send("discord", "overleg", payload)
    assert ok is True and term == "t123"
    cmd, kw = sent[0]
    assert cmd[0] == "bash" and cmd[1] == "-c"
    assert cmd[3:] == ["_", bot.SPACE_LIB, "discord", "overleg", payload]
    assert "shell" not in kw
    with mock.patch.object(bot.subprocess, "run", side_effect=AssertionError("geen subprocess")):
        assert bot._space_role_send("../etc", "overleg", "x") == (False, "")
        assert bot._space_role_send("discord", "verkeerd", "x") == (False, "")

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        old = {
            "ASKS_DIR": bot.ASKS_DIR,
            "PENDING_ASKS_FILE": bot.PENDING_ASKS_FILE,
            "STATE_FILE": bot.STATE_FILE,
            "route": bot._space_role_send,
            "list_spaces": bot.list_spaces,
            "list_spaces_cached": bot.list_spaces_cached,
            "notify_boss": bot.notify_boss,
            "deepseek_chat": bot.deepseek_chat,
            "openrouter_chat": bot.openrouter_chat,
            "message_text": bot.message_text,
        }
        routes = []
        bot.ASKS_DIR = tmpdir / "asks"
        bot.PENDING_ASKS_FILE = tmpdir / "pending_asks.json"

        def fake_role_send(slug, role, text):
            routes.append((slug, role, text))
            return True, "t-role"

        bot._space_role_send = fake_role_send
        try:
            # eigen space rechtstreeks (self-ask) en standaard naar Overleg
            ok, out, aid = bot.ask_space_with_id("discord", "hoe gaat het?")
            assert ok is True and aid.count("-") == 3 and out == f"ask {aid} → discord"
            rec = json.loads((bot.ASKS_DIR / f"{aid}.json").read_text(encoding="utf-8"))
            assert rec["from"] == "discord" and rec["to"] == "discord"
            assert rec["status"] == "open" and rec["target"] == "overleg"
            assert routes[-1] == ("discord", "overleg", f"ask {aid} from discord: hoe gaat het?")

            # antwoordretour: answered ask-record levert het antwoord voor de originele thread
            rec["status"] = "answered"
            rec["replies"] = [{"ts": "2026-12-25T00:00:00Z", "reply": "Ja, dat kan."}]
            (bot.ASKS_DIR / f"{aid}.json").write_text(json.dumps(rec), encoding="utf-8")
            bot.add_pending_ask(aid, "discord", "hoe gaat het?", 555, 4242)
            answers = bot.collect_ask_answers()
            assert len(answers) == 1 and answers[0]["ask_id"] == aid
            assert answers[0]["channel"] == 555 and answers[0]["reply_to"] == 4242
            assert answers[0]["text"] == "Antwoord van discord: Ja, dat kan."

            # expliciete Boss gaat naar de Boss-tab
            ok, _out, bid = bot.ask_space_with_id("jurysysteem", "waarom?", target="boss")
            assert ok is True and routes[-1] == (
                "jurysysteem", "boss", f"ask {bid} from discord: waarom?")
            brec = json.loads((bot.ASKS_DIR / f"{bid}.json").read_text(encoding="utf-8"))
            assert brec["target"] == "boss"

            # ontbrekende live tab: geen ask-record, geen valse bevestiging
            before = sorted(p.name for p in bot.ASKS_DIR.glob("*.json"))
            bot._space_role_send = lambda s, r, t: (False, "")
            ok, _out, failed_id = bot.ask_space_with_id("jurysysteem", "lastig?")
            assert ok is False and failed_id == ""
            assert sorted(p.name for p in bot.ASKS_DIR.glob("*.json")) == before

            # idempotent: tweede keer zelfde bericht stuurt niet opnieuw
            bot._space_role_send = fake_role_send
            dedupe_path = tmpdir / "pending_dedupe.json"
            sent_asks = []

            def fake_ask_tracked(slug, question, target="overleg"):
                sent_asks.append((slug, question, target))
                return True, "", "2026-12-25-dup001"

            ok1, id1 = bot.ask_space_tracked("discord", "nog eens?", 555, 4243,
                                             ask_fn=fake_ask_tracked, path=dedupe_path)
            ok2, id2 = bot.ask_space_tracked("discord", "nog eens?", 555, 4243,
                                             ask_fn=fake_ask_tracked, path=dedupe_path)
            assert ok1 is True and ok2 is True and id1 == id2 == "2026-12-25-dup001"
            assert sent_asks == [("discord", "nog eens?", "overleg")]
            assert list(bot.load_pending_asks(dedupe_path)["items"].keys()) == ["2026-12-25-dup001"]

            # flow: natuurlijke taal eigen space + expliciete Boss + ontbrekende bestemming
            install_fake_discord()
            bot.STATE_FILE = tmpdir / "state.json"
            bot.list_spaces = lambda: {"discord", "jurysysteem"}
            bot.list_spaces_cached = lambda *a, **k: {"discord", "jurysysteem"}
            bot.notify_boss = lambda text: True
            bot.deepseek_chat = lambda messages, **k: "Ik kiek even."
            bot.openrouter_chat = bot.deepseek_chat
            bot.message_text = lambda data: data
            routes.clear()
            built, _hist = bot.build_bot()
            ch = _Channel(555)
            user = _Author(456, "Piet")
            bot_user = types.SimpleNamespace(id=111, bot=True)
            asyncio.run(built.events["on_message"](_Msg(
                6101, user, "vraag discord: hoe gaat het <@111>",
                mentions=[bot_user], channel=ch)))
            assert routes and routes[-1][0] == "discord" and routes[-1][1] == "overleg"
            assert ch.sent and "evroagd" in (ch.sent[0][0] or "")
            asyncio.run(built.events["on_message"](_Msg(
                6102, user, "vraag aan de Boss van discord: doe 's wat <@111>",
                mentions=[bot_user], channel=ch)))
            assert routes[-1][:2] == ("discord", "boss")
            ch.sent.clear()
            asyncio.run(built.events["on_message"](_Msg(
                6103, user, "vraag aan de boss of hij dat doet <@111>",
                mentions=[bot_user], channel=ch)))
            assert ch.sent and "Welke space" in (ch.sent[0][0] or "")
        finally:
            bot.ASKS_DIR = old["ASKS_DIR"]
            bot.PENDING_ASKS_FILE = old["PENDING_ASKS_FILE"]
            bot.STATE_FILE = old["STATE_FILE"]
            bot._space_role_send = old["route"]
            bot.list_spaces = old["list_spaces"]
            bot.list_spaces_cached = old["list_spaces_cached"]
            bot.notify_boss = old["notify_boss"]
            bot.deepseek_chat = old["deepseek_chat"]
            bot.openrouter_chat = old["openrouter_chat"]
            bot.message_text = old["message_text"]
    print("  eigen vraag overleg routing ok")


def main():
    tests = [
        test_mention_filtering,
        test_attachment_validation,
        test_history_filtering,
        test_payload_and_voice,
        test_state_persistence,
        test_existing_features_and_flow,
        test_space_directives_and_asks,
        test_space_answer_and_open_asks,
        test_ask_answer_nonce_and_send_path,
        test_eigen_vraag_overleg_routing,
    ]
    for test in tests:
        test()
    print(f"test_bot: {len(tests)} tests ok")


if __name__ == "__main__":
    main()
