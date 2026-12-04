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

            with patch.object(main_module, "sync_users_from_web", return_value=0), \
                 patch.object(main_module.telegram_sender, "poll_new_starts", return_value=fake_updates), \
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
                with patch.object(main_module, "sync_users_from_web", return_value=0), \
                     patch.object(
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
             patch.object(main_module, "sync_users_from_web", return_value=0), \
             patch.object(main_module, "run_process_registrations") as mock_reg, \
             patch.object(main_module, "run_ingestion") as mock_ingest:
            asyncio.run(main_module.run_daily_brief(skip_if_sent=True))
            assert mock_reg.call_count == 1
            assert mock_ingest.call_count == 0


def test_instant_webhook_and_user_sync():
    with tempfile.TemporaryDirectory() as tmpdir:
        render_db = Database(db_path=str(Path(tmpdir) / "render.db"))
        gh_db = Database(db_path=str(Path(tmpdir) / "gh.db"))

        render_db.save_daily_digest(
            date_str="2026-12-05",
            digest_text="🤖 *DAILY AI INTELLIGENCE BRIEF*\nLatest item",
            deep_dive_link="https://ai-news-copilot.onrender.com/chat?date=2026-12-05",
            top_article_ids=["a1"],
        )

        with patch.object(web_app, "db", render_db), \
             patch.object(web_app.telegram_sender, "get_webhook_secret", return_value="hook-secret-123"), \
             patch.object(web_app.telegram_sender, "get_sync_token", return_value="sync-token-123"), \
             patch.object(web_app.telegram_sender, "set_webhook", return_value=True), \
             patch("src.core.registration.telegram_sender.send_welcome_message", return_value=True) as mock_welcome, \
             patch("src.core.registration.telegram_sender.send_chat_link_message", return_value=True) as mock_chat_link, \
             patch("src.core.registration.telegram_sender.send_stop_confirmation", return_value=True) as mock_stop, \
             patch("src.core.registration.telegram_sender.send_digest", return_value={"success": True, "message_id": "99"}) as mock_latest:

            client = TestClient(web_app.app)

            # Invalid secret is rejected
            bad_resp = client.post(
                "/api/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
                json={"update_id": 1, "message": {"text": "/start", "chat": {"id": 5001, "username": "eve", "first_name": "Eve"}}},
            )
            assert bad_resp.status_code == 403

            # Valid /start registers and sends instant welcome with chat link
            start_resp = client.post(
                "/api/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret-123"},
                json={"update_id": 100, "message": {"text": "/start", "chat": {"id": 5001, "username": "eve", "first_name": "Eve"}}},
            )
            assert start_resp.status_code == 200
            assert start_resp.json()["action"] == "registered"
            assert mock_welcome.call_count == 1
            assert "/chat" in mock_welcome.call_args.kwargs["chat_url"]

            # Duplicate update_id is ignored cleanly
            dup_resp = client.post(
                "/api/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret-123"},
                json={"update_id": 100, "message": {"text": "/start", "chat": {"id": 5001, "username": "eve", "first_name": "Eve"}}},
            )
            assert dup_resp.status_code == 200
            assert dup_resp.json().get("deduped") is True
            assert mock_welcome.call_count == 1

            # /chat sends chat link
            chat_resp = client.post(
                "/api/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret-123"},
                json={"update_id": 101, "message": {"text": "/chat", "chat": {"id": 5001, "username": "eve", "first_name": "Eve"}}},
            )
            assert chat_resp.status_code == 200
            assert mock_chat_link.call_count == 1

            # /latest sends latest digest
            latest_resp = client.post(
                "/api/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret-123"},
                json={"update_id": 102, "message": {"text": "/latest", "chat": {"id": 5001, "username": "eve", "first_name": "Eve"}}},
            )
            assert latest_resp.status_code == 200
            assert mock_latest.call_count == 1

            # Sync endpoint requires auth
            unauth_sync = client.get("/api/users/sync")
            assert unauth_sync.status_code == 401

            # Sync returns Render users and merges into GitHub DB
            sync_resp = client.get("/api/users/sync", headers={"X-Sync-Token": "sync-token-123"})
            assert sync_resp.status_code == 200
            remote_users = sync_resp.json()["users"]
            assert len(remote_users) == 1
            assert gh_db.merge_users(remote_users) == 1
            assert gh_db.get_user_by_chat_id("5001")["is_active"] == 1

            # /stop on Render propagates via merge_users even if user was active in gh_db
            stop_resp = client.post(
                "/api/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret-123"},
                json={"update_id": 103, "message": {"text": "/stop", "chat": {"id": 5001, "username": "eve", "first_name": "Eve"}}},
            )
            assert stop_resp.status_code == 200
            assert mock_stop.call_count == 1

            sync_resp2 = client.get("/api/users/sync", headers={"X-Sync-Token": "sync-token-123"})
            gh_db.merge_users(sync_resp2.json()["users"])
            assert gh_db.get_user_by_chat_id("5001")["is_active"] == 0


def test_quota_tracking_and_auto_fallback():
    from src.core import llm as llm_module
    from src.core import rag as rag_module

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = Database(db_path=str(Path(tmpdir) / "quota.db"))
        test_db.save_daily_digest(
            date_str="2026-12-05",
            digest_text="Brief text",
            deep_dive_link="https://example.com/chat",
            top_article_ids=["a1"],
        )

        class FakeFailGemini:
            last_rate_limit = None
            def generate(self, prompt, system_prompt=None, temperature=0.3):
                raise RuntimeError("All Gemini models failed. Last error: HTTP 429: RESOURCE_EXHAUSTED quota exceeded")

        class FakeOkGroq:
            last_rate_limit = {"api_remaining": 42, "api_limit": 100}
            def generate(self, prompt, system_prompt=None, temperature=0.3):
                return "Here is the Groq fallback answer."

        def fake_get_client(provider=None):
            if provider == "gemini":
                return FakeFailGemini()
            return FakeOkGroq()

        with patch.object(web_app, "db", test_db), \
             patch.object(rag_module, "db", test_db), \
             patch.object(llm_module, "get_llm_client", side_effect=fake_get_client), \
             patch.object(llm_module.config, "GEMINI_API_KEY", "g-test-key"), \
             patch.object(llm_module.config, "GROQ_API_KEY", "q-test-key"), \
             patch.object(llm_module.config, "OPENROUTER_API_KEY", ""), \
             patch.object(llm_module.config, "GEMINI_DAILY_LIMIT", 10), \
             patch.object(llm_module.config, "GROQ_DAILY_LIMIT", 100), \
             patch.object(web_app.telegram_sender, "set_webhook", return_value=True):

            client = TestClient(web_app.app)

            # 1. Mid-request Gemini 429 automatically fails over to Groq and reports reason + detail
            resp = client.post(
                "/api/chat",
                json={"message": "Explain today's news", "date": "2026-12-05", "provider": "gemini", "history": []},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["reply"] == "Here is the Groq fallback answer."
            assert data["provider"] == "groq"
            assert data["requested_provider"] == "gemini"
            assert data["fallback_used"] is True
            assert "quota" in data["fallback_reason_brief"].lower()
            assert "RESOURCE_EXHAUSTED" in data["fallback_error_detail"]

            # Gemini is now marked exhausted; Groq shows 42 remaining (tightest bound from API header)
            models_by_id = {m["id"]: m for m in data["models"]}
            assert models_by_id["gemini"]["quota"]["exhausted"] is True
            assert models_by_id["gemini"]["quota"]["remaining"] == 0
            assert models_by_id["groq"]["quota"]["remaining"] == 42

            # 2. Subsequent request explicitly selecting exhausted Gemini prompts user to switch to Groq
            resp2 = client.post(
                "/api/chat",
                json={"message": "Follow-up question", "date": "2026-12-05", "provider": "gemini", "history": []},
            )
            assert resp2.status_code == 429
            d2 = resp2.json()
            assert d2["error_code"] == "MODEL_EXHAUSTED"
            assert len(d2["available_alternatives"]) == 1
            assert d2["available_alternatives"][0]["id"] == "groq"

            # 3. Chat HTML page renders quota badge and switch banner
            page = client.get("/chat")
            assert page.status_code == 200
            assert "quotaBadge" in page.text
            assert "switchModelBanner" in page.text


if __name__ == "__main__":
    test_user_crud_and_linking()
    test_signup_api_and_pipeline()
    test_clickable_source_links_and_skip_if_sent()
    test_instant_webhook_and_user_sync()
    test_quota_tracking_and_auto_fallback()
    print("ALL MULTI-USER TESTS PASSED!")
