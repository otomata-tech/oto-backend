"""The generations of audio running at once (`oto_mcp/places_audio.py`), and what
`elevenlabs_act` does with them. No call leaves."""
from __future__ import annotations

import asyncio
import contextlib
import threading
from unittest.mock import MagicMock

import pytest

from oto_mcp import error_taxonomy, places_audio as P
from oto_mcp.mcp_errors import McpError

AUDIO = {"content": b"ID3", "content_type": "audio/mpeg", "extension": "mp3"}
OPS = {"create_speech": {"voice_id": "v1", "text": "Hi"}, "create_music": {"prompt": "calm"},
       "create_sound": {"text": "a click"},
       "create_voice_design": {"voice_description": "calm", "text": "Hi"}}


@pytest.fixture(autouse=True)
def no_place_left_taken():
    assert P.en_cours() == 0
    yield
    assert P.en_cours() == 0


@pytest.fixture
def env(monkeypatch):
    """The tool on a fake client; `env.org` is the caller's, `env.noted` what is metered."""
    from fastmcp import FastMCP
    from oto_mcp.tools import elevenlabs as E

    client = MagicMock(org=1, noted=[], resolved=[])
    for op in OPS:
        getattr(client, op).return_value = {**AUDIO, "previews": []}

    def resolve(provider, account=None, units=1):
        client.resolved.append(units)
        return "k", False
    monkeypatch.setattr("oto.tools.elevenlabs.ElevenLabsClient", lambda **k: client)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key", resolve)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "s")
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: client.org)
    monkeypatch.setattr("oto_mcp.session_org.note_call_trace",
                        lambda **k: client.noted.append(k))
    monkeypatch.setattr("oto_mcp.media_store.upload_private", lambda *a, **k: "https://m.test/a")
    m = FastMCP("t")
    E.register(m)
    client.act = asyncio.run(m.get_tool("elevenlabs_act")).fn
    return client


@contextlib.contextmanager
def taken(*keys):
    with contextlib.ExitStack() as held:
        for key in keys:
            held.enter_context(P.place(key))
        yield


@pytest.mark.parametrize("op", OPS)
def test_one_generation_too_many_of_an_organization_is_refused_before_anything(env, op):
    org = P.compte("anyone", 1)
    with taken(*[org] * P.PAR_ORG):
        with pytest.raises(McpError) as e:
            env.act(op=op, **OPS[op])
        for said in ("generation_busy", "Nothing was generated or billed", "Retry in a moment"):
            assert said in str(e.value)
        assert not env.method_calls and env.noted == [] and env.resolved == []
        env.org = 2                                          # another organization passes
        env.act(op=op, **OPS[op])
    assert getattr(env, op).call_count == 1


def test_the_refusal_reads_as_retryable(env):
    with taken(*[P.compte("s", 1)] * P.PAR_ORG), pytest.raises(McpError) as e:
        env.act(op="create_sound", text="a click")
    info = error_taxonomy.classify(e.value)
    assert (info.code, info.retryable) == ("rate_limited", True)


def test_the_process_has_its_own_limit(env):
    with taken(*[P.compte("s", 100 + n) for n in range(P.PAR_PROCESSUS)]):
        assert P.en_cours() == P.PAR_PROCESSUS
        with pytest.raises(McpError, match="generation_busy"):
            env.act(op="create_sound", text="a click")


def test_a_transcription_takes_no_place(env):
    with taken(*[P.compte("s", 1)] * P.PAR_ORG), pytest.raises(McpError) as e:
        env.act(op="create_transcript", source={"kind": "none"})
    assert "generation_busy" not in str(e.value)


def test_without_an_organization_the_account_counts_alone(env):
    env.org = None
    with taken(*[P.compte("s", None)] * P.PAR_ORG):
        with pytest.raises(McpError, match="generation_busy"):
            env.act(op="create_sound", text="a click")
    with taken(*[P.compte("other", None)] * P.PAR_ORG):
        env.act(op="create_sound", text="a click")


def test_the_kinds_of_accounts_never_mix():
    assert len({P.compte("7", None), P.compte("7", 7), P.compte("8", 7)}) == 2


def test_the_place_comes_back_after_an_error_or_a_size_refusal(env):
    from oto.tools.common import FileTooLarge
    from oto.tools.common.errors import UpstreamHTTPError

    for error in (UpstreamHTTPError(500, {}, service="elevenlabs"), FileTooLarge("audio", 1),
                  RuntimeError("cut")):
        env.create_sound.side_effect = error
        with pytest.raises((McpError, RuntimeError)):
            env.act(op="create_sound", text="a click")
        assert P.en_cours() == 0


def test_an_abandoned_call_keeps_its_place_until_its_thread_ends(env):
    started, release, ended = threading.Event(), threading.Event(), threading.Event()

    def generate(*a, **k):
        started.set()
        release.wait(10)
        return AUDIO
    env.create_sound.side_effect = generate

    def run():
        try:
            env.act(op="create_sound", text="a click")
        finally:
            ended.set()

    async def abandoned():
        call = asyncio.ensure_future(asyncio.to_thread(run))
        await asyncio.to_thread(started.wait, 10)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(call, 0.01)
        assert P.en_cours() == 1                             # the thread still generates
        release.set()
        await asyncio.to_thread(ended.wait, 10)
        assert P.en_cours() == 0
    try:
        asyncio.run(abandoned())
    finally:
        release.set()
