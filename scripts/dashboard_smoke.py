"""Run against a disposable local server and saved findings. No provider requests."""
import json
import os
import socket
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright, expect

from reviewer import api


def main():
    for name in ("URL", "PUBLISHABLE_KEY", "OWNER_ID"):
        os.environ.pop("SUPABASE_" + name, None)
    token = "offline-test-token" * 3
    os.environ.update(REVIEW_API_TOKEN=token, GEMINI_API_KEY="test")
    data = json.loads(Path("evals/gemini-milestone1-reports.json").read_text(encoding="utf8"))
    report = api.ReviewReport.model_validate_json(json.dumps(next(iter(data.values()))))
    def simulate(target, key, pace, progress):
        progress("Checking logic and errors")
        progress(None)
        time.sleep(.5)
        return report

    api.run_review = simulate
    server = uvicorn.Server(uvicorn.Config(api.create_app(), log_level="warning"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}")
                page.set_viewport_size({"width": 375, "height": 800})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.set_viewport_size({"width": 1440, "height": 900})
                page.locator("#motion").click()
                expect(page.locator(".visual")).to_have_class("visual still")
                page.wait_for_timeout(800)
                page.screenshot(path=".pytest_cache/desk.png")
                page.click("#sample")
                expect(page.locator("#submit")).to_be_disabled()
                page.click("#theme")
                page.wait_for_timeout(800)
                page.screenshot(path=".pytest_cache/report.png")
                page.click("#logout")
                page.fill("#secret", token)
                page.click("#auth button")
                page.fill("#repo", "pytest-dev/pytest")
                page.fill("#ref", "1")
                page.click("#submit")
                expect(page.locator("#details")).to_contain_text("elapsed")
                expect(page.locator("article")).to_have_count(len(report.findings), timeout=12000)
                page.select_option("#kind", "commit")
                page.fill("#ref", "a" * 40)
                page.click("#submit")
                expect(page.locator("#history button")).to_have_count(2)
                page.locator("#history button").last.click()
                expect(page.locator("#details h2")).to_contain_text("#1")
                for width in (1366, 375):
                    page.set_viewport_size({"width": width, "height": 800})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.click("#logout")
                expect(page.locator("#login")).to_be_visible()
                assert not errors, errors
                browser.close()
                print("Dashboard smoke passed")
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main()
