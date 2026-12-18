"""Browser end-to-end test of the GuildDesk MVP journey, against the real API, PostgreSQL, Redis
and RabbitMQ, through the web app in Chrome.

Started by e2e/run.sh, which provides the API (E2E_API), the web app (E2E_WEB), the bot service
secret (E2E_BOT_SECRET) and the directory where the local SMTP receiver stores emails
(E2E_MAIL_DIR). The Discord side is driven through the bot's own HTTP API with its service secret,
exactly the calls the bot makes; a live Discord server is validated separately (test matrix
D1-D13 in the delivery plan).

Journey: sign up -> verify email -> sign in -> create a Discord setup code -> (bot) link the server,
create a category, open a ticket, post messages and an attachment, claim and close -> read the
conversation and attachment in the web app -> rename and deactivate the category -> invite a
teammate -> accept the invitation from the email -> the teammate signs in -> sign out.
Isolation: a second organization's member cannot open the first organization's ticket.
"""

from __future__ import annotations

import email
import os
import re
import string
import time
import uuid
from email import policy
from pathlib import Path

import json
import urllib.error
import urllib.request

import pytest
from playwright.sync_api import Page, expect, sync_playwright

API = os.environ.get("E2E_API", "http://127.0.0.1:8000")
WEB = os.environ.get("E2E_WEB", "http://localhost:5173")
BOT = {"X-GuildDesk-Bot-Secret": os.environ.get("E2E_BOT_SECRET", "dev-only-change-me")}
MAIL = Path(os.environ.get("E2E_MAIL_DIR", "/tmp/guilddesk-e2e-mail"))
def _per_run_passphrase() -> str:
    """A fresh value each run that meets the password rules (upper, lower, digit, symbol, 12+)."""
    token = uuid.uuid4().hex
    return string.ascii_uppercase[int(token[0], 16)] + token + string.punctuation[0]


PASSWORD = _per_run_passphrase()
RUN = uuid.uuid4().hex[:8]
# Discord snowflakes are unique across the whole database: derive this run's IDs from RUN.
SNOWFLAKE = 1_300_000_000_000_000_000 + (int(RUN, 16) % 10**12) * 1000


def sf(n: int) -> str:
    return str(SNOWFLAKE + n)


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status_code = status
        self.text = body.decode(errors="replace")

    def json(self) -> dict:
        return json.loads(self.text)


class BotClient:
    """The bot's HTTP calls, with its service secret (standard library only)."""

    def __init__(self, base_url: str, headers: dict) -> None:
        self.base_url, self.headers = base_url, headers

    def _send(self, path: str, body: bytes | None, content_type: str | None, method: str = "POST") -> _Response:
        headers = {**self.headers, **({"Content-Type": content_type} if content_type else {})}
        request = urllib.request.Request(self.base_url + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return _Response(response.status, response.read())
        except urllib.error.HTTPError as error:
            return _Response(error.code, error.read())

    def get(self, path: str) -> _Response:
        return self._send(path, None, None, method="GET")

    def post(self, path: str, json: dict | None = None, data: dict | None = None, files: dict | None = None):
        if files is None:
            return self._send(path, _json_dumps(json or {}), "application/json")
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in (data or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        for name, (filename, content, mime) in files.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {mime}\r\n\r\n".encode() + content + b"\r\n"
            )
        parts.append(f"--{boundary}--\r\n".encode())
        return self._send(path, b"".join(parts), f"multipart/form-data; boundary={boundary}")


def _json_dumps(value: dict) -> bytes:
    return json.dumps(value).encode()


def _between(first: str, second: str) -> str:
    from datetime import datetime

    a, b = datetime.fromisoformat(first), datetime.fromisoformat(second)
    return (a + (b - a) / 2).isoformat()


def wait_for_link(recipient: str, path: str, timeout: float = 20.0) -> str:
    """The first link to `path` in an email to `recipient` from the local SMTP receiver."""
    deadline = time.monotonic() + timeout
    pattern = re.compile(rf"https?://[^\s\"'<>]+{re.escape(path)}\?[^\s\"'<>]+")
    while time.monotonic() < deadline:
        for file in sorted(MAIL.glob("*.eml")):
            message = email.message_from_string(file.read_text(), policy=policy.default)
            if recipient.lower() not in str(message.get("To", "")).lower():
                continue
            for part in message.walk():
                if part.get_content_maintype() == "text":
                    match = pattern.search(part.get_content())
                    if match:
                        return match.group(0).replace("&amp;", "&")
        time.sleep(0.3)
    raise AssertionError(f"no email to {recipient} with a {path} link")


def to_web(link: str) -> str:
    """Emailed links use WEB_APP_BASE_URL; keep the path and query on the test's web origin."""
    return WEB + link[link.index("/", link.index("//") + 2):]


def sign_up(page: Page, org: str, slug: str, name: str, mail: str) -> None:
    page.goto(f"{WEB}/signup")
    page.get_by_label("Organization name").fill(org)
    page.get_by_label("Sign-in name").fill(slug)
    page.get_by_label("Your name").fill(name)
    page.get_by_label("Email").fill(mail)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Confirm password").fill(PASSWORD)
    page.get_by_role("button", name="Create organization").click()
    expect(page.get_by_role("heading", name="Check your email")).to_be_visible()
    page.goto(to_web(wait_for_link(mail, "/verify-email")))
    page.get_by_role("button", name="Verify my email").click()
    expect(page.get_by_role("status")).to_contain_text(re.compile("verified", re.I), timeout=15000)


def sign_in(page: Page, slug: str, mail: str) -> None:
    page.goto(f"{WEB}/login")
    page.get_by_label("Organization").fill(slug)
    page.get_by_label("Email").fill(mail)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name=re.compile("Welcome"))).to_be_visible(timeout=15000)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        channel = os.environ.get("E2E_BROWSER_CHANNEL", "chrome")
        instance = p.chromium.launch(channel=channel or None, headless=True)
        yield instance
        instance.close()


def test_the_mvp_journey(browser, tmp_path) -> None:
    owner_mail = f"owner-{RUN}@example.com"
    slug = f"e2e-{RUN}"
    guild_id = str(10**17 + int(RUN, 16) % 10**17)
    channel_id = str(int(guild_id) + 1)
    page = browser.new_page()

    # 1. Self-service sign-up, email verification, sign-in.
    sign_up(page, f"E2E Guild {RUN}", slug, "Owner", owner_mail)
    sign_in(page, slug, owner_mail)

    # 2. Web-based Discord linking: a one-time setup code ...
    page.get_by_role("link", name="Discord", exact=True).click()
    page.get_by_role("button", name="Create setup code").click()
    code = page.locator("p").filter(has_text=re.compile(r"^[A-Za-z0-9-]{6,}$")).first.inner_text().strip()

    bot = BotClient(API, BOT)
    if True:
        # ... which the bot completes for the server (what /guilddesk-setup does).
        linked = bot.post("/api/v1/discord/setup/complete", json={
            "code": code, "discord_guild_id": guild_id, "discord_guild_name": f"E2E Server {RUN}",
            "discord_user_id": "500000000000000001"})
        assert linked.status_code in (200, 201), linked.text
        assert bot.post("/api/v1/discord/setup/complete", json={
            "code": code, "discord_guild_id": guild_id, "discord_guild_name": "again",
            "discord_user_id": "500000000000000001"}).status_code >= 400  # a code works once

        # 3. Category, ticket, conversation, attachment, claim, transfer, close (the bot's calls).
        category = bot.post(f"/api/v1/discord/guilds/{guild_id}/ticket-categories", json={
            "discord_guild_id": guild_id, "name": "Billing", "discord_category_channel_id": "600000000000000001",
            "staff_discord_role_ids": ["700000000000000001"]})
        assert category.status_code == 201, category.text
        category_id = category.json()["data"]["id"]
        ticket = bot.post("/api/v1/discord/tickets", json={
            "category_id": category_id, "discord_guild_id": guild_id, "discord_channel_id": channel_id,
            "title": "Refund for order 42", "opener_discord_user_id": "800000000000000001"})
        assert ticket.status_code == 201, ticket.text
        ticket_id = ticket.json()["data"]["id"]
        sent_times = []
        for message_id, author, body in [
            (sf(1), "800000000000000001", "I was charged twice."),
            (sf(3), "900000000000000001", "Sorry about that, refunding now."),
        ]:
            sent = bot.post(f"/api/v1/discord/tickets/by-channel/{channel_id}/messages", json={
                "body": body, "author_discord_user_id": author, "discord_message_id": message_id})
            assert sent.status_code == 201, sent.text
            sent_times.append(sent.json()["data"]["created_at"])
        # A message missed during an outage, replayed later by backfill with its original time.
        replay = bot.post(f"/api/v1/discord/tickets/by-channel/{channel_id}/messages", json={
            "body": "Here is the receipt.", "author_discord_user_id": "800000000000000001",
            "discord_message_id": sf(2),
            "sent_at": _between(sent_times[0], sent_times[1])})
        assert replay.status_code == 201, replay.text
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
            "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
        upload = bot.post(f"/api/v1/discord/tickets/by-channel/{channel_id}/attachments",
                          data={"uploaded_by_discord_user_id": "800000000000000001",
                                "discord_attachment_id": sf(500)},
                          files={"file": ("receipt.png", png, "image/png")})
        assert upload.status_code == 201, upload.text
        assert bot.post(f"/api/v1/discord/tickets/{ticket_id}/claim",
                        json={"claimant_discord_user_id": "900000000000000001"}).status_code == 200
        assert bot.post(f"/api/v1/discord/tickets/{ticket_id}/transfer",
                        json={"new_claimant_discord_user_id": "900000000000000002"}).status_code == 200
        assert bot.post(f"/api/v1/discord/tickets/{ticket_id}/close",
                        json={"closed_by_discord_user_id": "900000000000000002"}).status_code == 200

    # 4. The web dashboard shows the ticket, its whole conversation in order, and the attachment.
    page.get_by_role("link", name="Tickets", exact=True).click()
    page.get_by_role("link", name="Refund for order 42").click()
    expect(page.get_by_role("heading", name=re.compile("Refund for order 42"))).to_be_visible()
    bodies = page.get_by_role("list", name="Conversation").locator("li p").all_inner_texts()
    assert bodies == ["I was charged twice.", "Here is the receipt.", "Sorry about that, refunding now."]
    expect(page.get_by_text("Closed", exact=True).first).to_be_visible()
    expect(page.get_by_role("img", name="receipt.png")).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("button", name="Download").click()
    assert download.value.suggested_filename == "receipt.png"

    # 4b. Orders: the refund ticket becomes an order, tracked to delivery and refund.
    ticket_orders = page.get_by_role("region", name="Orders for this ticket")
    form = ticket_orders.get_by_role("form", name="Create order for this ticket")
    form.get_by_label("Product or service").fill("Premium plan (1 month)")
    form.get_by_label("Price").fill("12.5")
    expect(form.get_by_role("button", name="Add order")).to_be_enabled()
    form.get_by_label("Price").fill("12.555")
    expect(form.get_by_role("button", name="Add order")).to_be_disabled()  # two decimals at most
    form.get_by_label("Price").fill("1250.50")
    form.get_by_label("Currency").select_option("EGP")
    form.get_by_role("button", name="Add order").click()
    order_link = ticket_orders.get_by_role("link", name="#1 Premium plan (1 month)")
    expect(order_link).to_be_visible()
    expect(ticket_orders.get_by_text("1,250.50 EGP · Payment pending · New")).to_be_visible()
    order_link.click()
    expect(page.get_by_role("heading", name="Order #1: Premium plan (1 month)")).to_be_visible()
    page.get_by_label("Payment", exact=True).select_option(label="Paid")
    expect(page.get_by_label("Payment", exact=True)).to_have_value("received")
    page.get_by_label("Delivery", exact=True).select_option(label="Delivered")
    expect(page.get_by_label("Delivery", exact=True)).to_have_value("delivered")
    page.get_by_label("Payment", exact=True).select_option(label="Refunded")
    expect(page.get_by_label("Payment", exact=True)).to_have_value("refunded")
    page.get_by_role("link", name="Orders", exact=True).click()
    orders = page.get_by_role("table", name="Orders")
    expect(orders.get_by_role("row", name=re.compile("Premium plan"))).to_contain_text("Refunded")
    page.get_by_label("Payment").select_option(label="Payment pending")
    expect(page.get_by_text("No orders yet.")).to_be_visible()  # filter: none pending

    # 5. Category management: rename, then deactivate (confirmed).
    page.get_by_role("link", name="Discord", exact=True).click()
    categories = page.get_by_role("list", name=f"Ticket categories in E2E Server {RUN}")
    categories.get_by_role("button", name="Rename").click()
    categories.get_by_role("textbox").fill("Payments")
    categories.get_by_role("button", name="Save").click()
    expect(categories.get_by_text("Payments")).to_be_visible()
    page.once("dialog", lambda dialog: dialog.accept())
    categories.get_by_role("button", name="Deactivate").click()
    expect(categories.get_by_text("Payments (inactive)")).to_be_visible()

    # 6. Team onboarding: invite (default role member), accept from the email, teammate signs in.
    mate_mail = f"mate-{RUN}@example.com"
    page.get_by_role("link", name="Invitations", exact=True).click()
    expect(page.get_by_label("Role for invitation")).to_have_value(re.compile(".+"))
    assert page.get_by_label("Role for invitation").locator("option:checked").inner_text() == "member"
    page.get_by_label("Email to invite").fill(mate_mail)
    page.get_by_role("button", name="Send invitation").click()
    expect(page.get_by_text(mate_mail)).to_be_visible()

    mate = browser.new_page()
    mate.goto(to_web(wait_for_link(mate_mail, "/accept-invitation")))
    expect(mate.get_by_role("heading", name="Join your team on GuildDesk")).to_be_visible()
    assert "token=" not in mate.url  # stripped from the address bar
    mate.get_by_label("Your name").fill("Mate")
    mate.get_by_label("Password", exact=True).fill(PASSWORD)
    mate.get_by_label("Confirm password").fill(PASSWORD)
    mate.get_by_role("button", name="Accept invitation").click()
    expect(mate.get_by_role("heading", name="You're in")).to_be_visible()
    sign_in(mate, slug, mate_mail)
    mate.get_by_role("link", name="Tickets", exact=True).click()
    expect(mate.get_by_role("link", name="Refund for order 42")).to_be_visible()

    # 7. Isolation: a member of another organization cannot open this ticket.
    other_mail = f"other-{RUN}@example.com"
    other = browser.new_page()
    sign_up(other, f"Other {RUN}", f"other-{RUN}", "Other", other_mail)
    sign_in(other, f"other-{RUN}", other_mail)
    other.goto(f"{WEB}/tickets/{ticket_id}")
    expect(other.get_by_role("heading", name="Ticket not found")).to_be_visible()
    other.goto(f"{WEB}/orders")
    expect(other.get_by_text("No orders yet.")).to_be_visible()  # the other org's orders are not listed
    other.goto(f"{WEB}/no-such-page")
    expect(other.get_by_role("heading", name="Page not found")).to_be_visible()

    # 8. Sign out ends the session.
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("heading", name="Sign in to GuildDesk")).to_be_visible()
    page.goto(f"{WEB}/tickets")
    expect(page.get_by_role("heading", name="Sign in to GuildDesk")).to_be_visible()

    # 9. The signed-out pages switch to Arabic (right to left), German, and back to English.
    page.get_by_label("Language / اللغة / Sprache").select_option("ar")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    expect(page.get_by_role("heading", name="تسجيل الدخول إلى GuildDesk")).to_be_visible()
    expect(page.get_by_role("button", name="تسجيل الدخول")).to_be_visible()
    page.get_by_label("Language / اللغة / Sprache").select_option("de")
    expect(page.locator("html")).to_have_attribute("dir", "ltr")
    expect(page.locator("html")).to_have_attribute("lang", "de")
    page.get_by_label("Language / اللغة / Sprache").select_option("en")
    expect(page.get_by_role("heading", name="Sign in to GuildDesk")).to_be_visible()
