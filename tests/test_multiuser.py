import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

from src.core.database import Database
from src.core.summarizer import DigestSummarizer, _ensure_clickable_sources
from src.delivery.telegram_sender import markdown_to_telegram_html
import main as main_module
import src.web.app as web_app


def test_user_crud_and_linking():
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = Database(db_path=str(Path(tmpdir) / "test.db"))

        # Multiple web signups without chat_id must not collide on UNIQUE constraint
        assert test_db.add_user("u1", "Alice", telegram_username="@alice_ai")
        assert test_db.add_user("u2", "Bob", telegram_username="bob_dev")

        stats = test_db.get_user_count()
        assert stats == {"total": 2, "active": 2, "connected": 0}

        # Case-insensitive username lookup and chat_id linking
        found = test_db.get_user_by_username("ALICE_AI")
        assert found is not None and found["name"] == "Alice"
        assert test_db.update_user_chat_id("Alice_AI", "1001")
        assert test_db.get_user_by_chat_id("1001")["name"] == "Alice"

        # Deactivate & reactivate
        assert test_db.deactivate_user("1001")
        assert len(test_db.get_active_users()) == 1
        assert test_db.reactivate_user("1001")
        assert len(test_db.get_active_users()) == 2

        test_db.update_user_delivery("1001")
        assert test_db.get_user_by_chat_id("1001")["last_delivered_at"] is not None


def test_signup_api_and_pipeline():
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = Database(db_path=str(Path(tmpdir) / "test.db"))
        test_db.save_daily_digest(
            date_str="2026-12-03",
            digest_text="🤖 *DAILY AI INTELLIGENCE BRIEF*\nTest item",
            deep_dive_link="https://example.com/chat?date=2026-12-03",
            top_article_ids=["a1"],
        )

        with patch.object(web_app, "db", test_db), \
             patch.object(main_module, "db", test_db):

            client = TestClient(web_app.app)

            # GET /signup renders form
            resp = client.get("/signup")
            assert resp.status_code == 200
            assert "AI News Bot" in resp.text

            # POST /api/signup creates pending user
            resp = client.post("/api/signup", json={"name": "Charlie", "telegram_username": "@charlie_t"})
            assert resp.status_code == 200
            assert resp.json()["status"] == "success"

            # Duplicate signup returns already_registered
            resp = client.post("/api/signup", json={"name": "Charlie", "telegram_username": "Charlie_T"})
            assert resp.status_code == 200
            assert resp.json()["status"] == "already_registered"

            # Simulate Telegram /start linking web user + direct /start user
            fake_updates = [
                {"chat_id": "2001", "username": "charlie_t", "first_name": "Charlie", "action": "start"},
                {"chat_id": "2002", "username": "dana_k", "first_name": "Dana", "action": "start"},
            ]
            sent_messages = []

            def fake_send_digest(message_body, deep_dive_link=None, chat_id=None):
                sent_messages.append(chat_id or main_module.config.TELEGRAM_CHAT_ID)
                return {"success": True, "message_id": f"msg-{chat_id}"}

            with patch.object(main_module.telegram_sender, "poll_new_starts", return_value=fake_updates), \
                 patch.object(main_module.telegram_sender, "send_welcome_message", return_value=True) as mock_welcome, \
                 patch.object(main_module.telegram_sender, "send_stop_confirmation", return_value=True), \
                 patch.object(main_module.telegram_sender, "send_digest", side_effect=fake_send_digest):

                main_module.run_process_registrations()
                assert mock_welcome.call_count == 2
                # Charlie was linked (not duplicated) and Dana was added -> total 2 users
                assert test_db.get_user_count() == {"total": 2, "active": 2, "connected": 2}

                # Run send -> both connected users receive digest
                ok = main_module.run_send_telegram("2026-12-03")
                assert ok is True
                assert "2001" in sent_messages
                assert "2002" in sent_messages

                # Dana sends /stop -> only Charlie remains active
                with patch.object(
                    main_module.telegram_sender,
                    "poll_new_starts",
                    return_value=[{"chat_id": "2002", "username": "dana_k", "first_name": "Dana", "action": "stop"}],
                ):
                    main_module.run_process_registrations()

                sent_messages.clear()
                main_module.run_send_telegram("2026-12-03")
                assert "2001" in sent_messages
                assert "2002" not in sent_messages

            stats_resp = client.get("/api/users/stats")
            assert stats_resp.status_code == 200
            assert stats_resp.json() == {"total": 2, "active": 1, "connected": 2}


def test_clickable_source_links_and_skip_if_sent():
    # 1. Markdown links with underscores inside URL must convert cleanly to Telegram HTML <a>
    raw_msg = "*Headline*\n_Source:_ [TechCrunch AI](https://techcrunch.com/2026/12/05/ai_news_test/)"
    html_out = markdown_to_telegram_html(raw_msg)
    assert '<a href="https://techcrunch.com/2026/12/05/ai_news_test/">TechCrunch AI</a>' in html_out
    assert "<b>Headline</b>" in html_out
    assert "<i>Source:</i>" in html_out

    # 2. _ensure_clickable_sources injects verified URLs even if LLM omits links
    stories = [
        {
            "id": "s1",
            "title": "Story One",
            "source": "TechCrunch AI",
            "url": "https://techcrunch.com/story-1",
            "summary_short": "Summary 1",
        },
        {
            "id": "s2",
            "title": "Story Two",
            "source": "OpenAI News",
            "url": "https://openai.com/news/story-2",
            "summary_short": "Summary 2",
        },
    ]
    llm_draft = (
        "1️⃣ 🤖 *Story One*\nSummary 1.\n_Source: TechCrunch AI_\n\n"
        "2️⃣ ⚡ *Story Two*\nSummary 2.\n*Source:* OpenAI News"
    )
    enforced = _ensure_clickable_sources(llm_draft, stories)
    assert "_Source:_ [TechCrunch AI](https://techcrunch.com/story-1)" in enforced
    assert "_Source:_ [OpenAI News](https://openai.com/news/story-2)" in enforced

    # 3. fallback_format also produces clickable source links
    fb = DigestSummarizer().fallback_format(stories, "2026-12-05", "https://example.com/chat?date=2026-12-05")
    assert "_Source:_ [TechCrunch AI](https://techcrunch.com/story-1)" in fb
    assert "_Source:_ [OpenAI News](https://openai.com/news/story-2)" in fb

    # 4. skip_if_sent prevents duplicate daily_brief runs when today's digest was already sent
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = Database(db_path=str(Path(tmpdir) / "test.db"))
        from datetime import datetime, timezone
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        test_db.save_daily_digest(
            date_str=today_str,
            digest_text="Already sent",
            deep_dive_link="https://example.com/chat",
            top_article_ids=["s1"],
            sent=True,
            sid="multi:1",
        )
        with patch.object(main_module, "db", test_db), \
             patch.object(main_module, "run_process_registrations") as mock_reg, \
             patch.object(main_module, "run_ingestion") as mock_ingest:
            asyncio.run(main_module.run_daily_brief(skip_if_sent=True))
            assert mock_reg.call_count == 1
            assert mock_ingest.call_count == 0


if __name__ == "__main__":
    test_user_crud_and_linking()
    test_signup_api_and_pipeline()
    test_clickable_source_links_and_skip_if_sent()
    print("ALL MULTI-USER TESTS PASSED!")
