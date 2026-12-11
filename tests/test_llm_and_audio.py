import numpy as np
import pytest

from earmark.audio.voice import MAX_CHUNK_CHARS, chunks, level
from earmark.llm import prompts, relevance, writer
from earmark.llm.claude import ClaudeError
from earmark.llm.script import check, parse


def test_script_parsing_keeps_untagged_text_as_narration():
    script = parse("T: A title\nN: Hello there.\n\nQ: I tried it and it worked.\nstray line\nN:   ")
    assert script.title == "A title"
    assert [(l.voice, l.text) for l in script.lines] == [("N", "Hello there."), ("Q", "I tried it and it worked."), ("N", "stray line")]


def test_check_flags_quotes_not_in_sources_and_untagged_lines():
    sources = "[comment 1] I tried it, and it WORKED!\n[comment 2] Something else."
    findings = check("N: Intro.\nQ: I tried it and it worked\nQ: Words nobody said.\nloose", sources)
    kinds = [f["kind"] for f in findings]
    assert kinds.count("misquoted") == 1 and "Words nobody said." in findings[-1]["script_text"]
    assert kinds.count("format") == 1


@pytest.mark.parametrize("reply,include,said", [
    ('{"decision": "skip", "confidence": "high", "reason": "a deal"}', False, "skip"),
    ('Sure: {"decision": "skip", "confidence": "low", "reason": "maybe"}', True, "skip"),
    ('{"decision": "include", "confidence": "high", "reason": "ideas"}', True, "include"),
])
def test_low_confidence_skip_becomes_include(reply, include, said):
    decision = relevance.parse(reply)
    assert decision.include is include and decision.model_said == said


def test_relevance_reply_must_be_json():
    with pytest.raises(ClaudeError):
        relevance.parse("I think you should include it")


def test_writer_prompt_has_no_unfilled_placeholders():
    plain = writer.system_prompt("Reddit", None)
    with_media = writer.system_prompt("X", {"title": "A talk", "seconds": 600})
    for text in (plain, with_media):
        assert "{" not in text and "}" not in text
    assert "A talk" in with_media and "10 minutes" in with_media
    assert "Fix every issue" in prompts.FIX


def test_images_are_shrunk_before_the_writer_sees_them():
    from pathlib import Path

    from earmark.llm.tools import MAX_IMAGE_SIDE, shrink

    cover = (Path(__file__).parents[1] / "src/earmark/delivery/assets/cover.png").read_bytes()
    data, kind = shrink(cover, "image/png")
    assert kind == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n"
    width = int.from_bytes(data[16:20], "big")  # PNG header holds the width
    assert width <= MAX_IMAGE_SIDE


def test_long_items_are_saved_as_a_file_for_reading_in_parts(tmp_path):
    from earmark.llm.tools import INLINE_CHARS, WRAP_CHARS, inline_or_file

    assert inline_or_file("short thread", tmp_path, "saved_item.txt", "The saved item") == "short thread"
    assert not (tmp_path / "saved_item.txt").exists()

    long_comment = "    [comment 7 by ann] " + "word " * 600
    thread = "Hacker News story: Big one\n" + "\n".join(f"[comment {i} by u{i}] point {i}" for i in range(5000))
    thread += "\n" + long_comment
    reply = inline_or_file(thread, tmp_path, "saved_item.txt", "The saved item")
    saved = (tmp_path / "saved_item.txt").read_text()
    assert len(reply) < INLINE_CHARS and str(tmp_path / "saved_item.txt") in reply
    assert reply.startswith("Hacker News story: Big one\n")
    assert all(len(line) <= WRAP_CHARS for line in saved.splitlines())
    assert saved.split() == thread.split()  # wrapping keeps every word
    assert "      word" in saved  # wrapped lines keep the comment's indent


def test_file_access_is_limited_to_the_session_folder(tmp_path):
    from earmark.llm.claude import options

    plain = options("system", str(tmp_path))
    assert plain.tools == [] and plain.allowed_tools == []
    reading = options("system", str(tmp_path), read_files=True, allowed_tools=["mcp__earmark__fetch_page"])
    real = str(tmp_path.resolve())
    assert reading.tools == ["Read", "Grep"]
    assert reading.allowed_tools == ["mcp__earmark__fetch_page", f"Read(/{real}/**)", f"Grep(/{real}/**)"]
    assert reading.permission_mode == "dontAsk"


def test_chunks_respect_the_model_limit_and_keep_every_word():
    text = ("This is a sentence that goes on. " * 40) + ("word " * 200).strip() + "."
    pieces = chunks(text)
    assert all(len(p) <= MAX_CHUNK_CHARS for p in pieces)
    assert " ".join(pieces).split() == text.split()


def test_level_matches_loudness_and_leaves_silence_alone():
    loud = np.sin(np.linspace(0, 100, 24000)).astype(np.float32)
    assert abs(float(np.sqrt(np.mean(level(loud) ** 2))) - 0.06) < 1e-3
    quiet = np.zeros(100, dtype=np.float32)
    assert np.array_equal(level(quiet), quiet)


def test_transcripts_are_paragraphs_with_minute_marks_and_steer_the_writer():
    from earmark.audio.transcribe import paragraphs
    from earmark.llm import writer
    segments = [{"start": 0.0, "text": " Hello."}, {"start": 30.0, "text": "Today, skills."}, {"start": 61.5, "text": "Next part."},
                {"start": 70.0, "text": " "}, {"start": 125.0, "text": "Wrap up."}]
    assert paragraphs(segments) == "[0:00] Hello. Today, skills.\n\n[1:01] Next part.\n\n[2:05] Wrap up."
    with_text = writer.system_prompt("X", {"title": "Deep dive", "seconds": 4170, "transcript": "[0:00] Hello."})
    assert "about 70 minutes" in with_text and "<recording_transcript>" in with_text and "never quote" in with_text
    assert "could not be transcribed" in writer.system_prompt("X", {"title": "Deep dive", "seconds": 60})


def test_setup_token_from_env_file_reaches_the_claude_cli_unless_an_api_key_is_used(tmp_path, monkeypatch):
    import os
    from earmark import config
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("EARMARK_USE_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text(f"EARMARK_DATA={tmp_path}\nCLAUDE_CODE_OAUTH_TOKEN=test-token\n")
    config.load(env)
    assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "test-token"
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    env.write_text(f"EARMARK_DATA={tmp_path}\nCLAUDE_CODE_OAUTH_TOKEN=test-token\nEARMARK_USE_API_KEY=1\n")
    config.load(env)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ


def test_an_expired_claude_login_is_recognised_and_stops_the_run_without_using_attempts(ctx, settings, monkeypatch):
    from earmark import pipeline
    from earmark.common.web import LoginExpired
    from earmark.llm.claude import AUTH_FAILURE
    from earmark.storage import db as store
    from earmark.storage.db import Item
    assert AUTH_FAILURE.search("Failed to authenticate: this login reached its time limit and cannot be renewed.")
    assert not AUTH_FAILURE.search("The model returned an empty answer.")

    for i in (1, 2):
        store.insert(ctx.db, Item(f"a:{i}", "a", "post", "t", "u", 0.0), "new")
    tried, alerts = [], []

    def expired(_ctx, _settings, _narrator, row, _report):
        tried.append(row["id"])
        raise LoginExpired("Claude")

    monkeypatch.setattr(pipeline, "process", expired)
    monkeypatch.setattr(pipeline.notify, "send", lambda _s, title, *a, **k: alerts.append(title))
    report = pipeline.run(settings, skip_sync=True)
    assert len(tried) == 1 and report.failures == ["Claude login is no longer accepted"]
    assert alerts == ["Earmark: Claude login expired"]  # no second, generic "run had problems" alert
    assert {r["attempts"] for r in ctx.db.execute("SELECT attempts FROM items")} == {0}


def test_the_reviewer_sees_the_image_descriptions_the_writer_sees(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace
    from earmark.llm import tools
    page = SimpleNamespace(url="https://example.com/post", title="Post", text="Body text (Figure 1).",
                           images=[("https://example.com/logo.png", ""), ("https://example.com/f1.png", "A plot of cost")])
    monkeypatch.setattr(tools, "read_page", lambda url: page)
    built = {}
    monkeypatch.setattr(tools, "create_sdk_mcp_server", lambda name, tools: built.update(tools={t.name: t for t in tools}))
    sources = tools.Sources()
    tools.build("material", tools.Budget(pages=3), sources, tmp_path)
    reply = asyncio.run(built["tools"]["fetch_page"].handler({"url": page.url}))["content"][0]["text"]
    assert "(alt: A plot of cost)" in reply
    assert "1. https://example.com/f1.png: A plot of cost" in sources.text()
    assert "logo.png" not in sources.text()  # images without a description add nothing
    assert "<image_descriptions>" in prompts.REVIEWER
