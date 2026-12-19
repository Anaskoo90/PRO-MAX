"""Browser end-to-end test of the store-operations features, through the web app in Chrome,
against the real API, PostgreSQL, Redis and RabbitMQ. Started by e2e/run.sh. The Discord side is
driven through the bot's own HTTP API with its service secret, exactly the calls the bot makes.

Journey: the owner signs up and a teammate joins -> the server is linked and a ticket panel is
recorded -> the owner links their Discord account with a one-time code -> a customer opens a
ticket -> the owner sets it to Urgent, escalates it to the teammate and replies from the web ->
the bot claims the reply and reports it sent, and the web shows it delivered -> the teammate
marks the escalation handled -> the bot closes the ticket and the owner reopens it from the web
-> the activity timeline lists what happened -> an order from the ticket is part paid ->
the monthly report, the system status and the auto-assign settings load -> the dashboard in German.

With E2E_SCREENSHOTS=<dir>, a full-page screenshot is saved at each step.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from playwright.sync_api import Page, expect

from test_mvp_journey import BOT, API, RUN, WEB, BotClient, browser, sign_in, sign_up, to_web, wait_for_link, PASSWORD  # noqa: F401

SLUG = f"ops-{RUN}"
OWNER = f"ops-owner-{RUN}@example.com"
MATE = f"ops-mate-{RUN}@example.com"
GUILD = str(3 * 10**17 + int(RUN, 16) % 10**17)  # 1x: MVP journey, 2x: work journey
CHANNEL = str(int(GUILD) + 7)
OWNER_DISCORD = str(int(GUILD) + 11)
CUSTOMER_DISCORD = str(int(GUILD) + 12)
SHOTS = os.environ.get("E2E_SCREENSHOTS")


def shot(page: Page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def test_the_operations_journey(browser) -> None:  # noqa: F811 - the fixture
    owner = browser.new_page()
    owner.on("dialog", lambda dialog: dialog.accept())
    sign_up(owner, f"Ops Store {RUN}", SLUG, "Olivia Owner", OWNER)
    sign_in(owner, SLUG, OWNER)

    owner.get_by_role("link", name="Invitations", exact=True).click()
    owner.get_by_label("Email to invite").fill(MATE)
    owner.get_by_role("button", name="Send invitation").click()
    expect(owner.get_by_text(MATE)).to_be_visible()
    mate = browser.new_page()
    mate.goto(to_web(wait_for_link(MATE, "/accept-invitation")))
    mate.get_by_label("Your name").fill("Mona Mate")
    mate.get_by_label("Password", exact=True).fill(PASSWORD)
    mate.get_by_label("Confirm password").fill(PASSWORD)
    mate.get_by_role("button", name="Accept invitation").click()
    expect(mate.get_by_role("heading", name="You're in")).to_be_visible()
    sign_in(mate, SLUG, MATE)

    # The server is linked, a category exists and the bot records the panel it posted.
    bot = BotClient(API, BOT)
    owner.get_by_role("link", name="Discord", exact=True).click()
    owner.get_by_role("button", name="Create setup code").click()
    code = owner.locator("p").filter(has_text=re.compile(r"^[A-Za-z0-9-]{6,}$")).first.inner_text().strip()
    linked = bot.post("/api/v1/discord/setup/complete", json={
        "code": code, "discord_guild_id": GUILD, "discord_guild_name": f"Ops Server {RUN}",
        "discord_user_id": OWNER_DISCORD})
    assert linked.status_code in (200, 201), linked.text
    category = bot.post(f"/api/v1/discord/guilds/{GUILD}/ticket-categories", json={
        "discord_guild_id": GUILD, "name": "Orders", "discord_category_channel_id": str(int(GUILD) + 3),
        "staff_discord_role_ids": [str(int(GUILD) + 4)]})
    assert category.status_code == 201, category.text
    panel = bot.post(f"/api/v1/discord/guilds/{GUILD}/ticket-panels", json={
        "discord_channel_id": str(int(GUILD) + 5), "discord_message_id": str(int(GUILD) + 6),
        "posted_by_discord_user_id": OWNER_DISCORD})
    assert panel.status_code in (200, 201, 204), panel.text

    # The owner links their own Discord account with a one-time code.
    owner.get_by_role("link", name="Settings", exact=True).click()
    owner.get_by_role("button", name="Account", exact=True).click()
    owner.get_by_role("button", name="Link Discord account").click()
    command = owner.get_by_label("Command to type in Discord").inner_text()
    member_code = command.split("code:")[-1].strip()
    done = bot.post("/api/v1/discord/member-links", json={
        "code": member_code, "discord_guild_id": GUILD, "discord_user_id": OWNER_DISCORD})
    assert done.status_code in (200, 201), done.text
    owner.get_by_role("button", name="I've done it, check again").click()
    expect(owner.get_by_text("Linked to")).to_be_visible()
    shot(owner, "01-discord-account-linked")

    # A customer opens a ticket in Discord.
    ticket = bot.post("/api/v1/discord/tickets", json={
        "category_id": category.json()["data"]["id"], "discord_guild_id": GUILD,
        "discord_channel_id": CHANNEL, "title": "Where is my order?",
        "opener_discord_user_id": CUSTOMER_DISCORD})
    assert ticket.status_code == 201, ticket.text
    ticket_id = ticket.json()["data"]["id"]
    sent = bot.post(f"/api/v1/discord/tickets/by-channel/{CHANNEL}/messages", json={
        "body": "I paid yesterday and got nothing.", "author_discord_user_id": CUSTOMER_DISCORD,
        "discord_message_id": str(int(GUILD) + 100)})
    assert sent.status_code == 201, sent.text

    # Triage: priority and escalation.
    owner.goto(f"{WEB}/tickets/{ticket_id}")
    expect(owner.get_by_role("heading", name=re.compile("Where is my order"))).to_be_visible()
    owner.get_by_label("Priority").select_option(label="Urgent")
    expect(owner.get_by_label("Priority")).to_have_value("urgent")
    shot(owner, "02a-ticket-before-escalation")
    escalate = owner.get_by_role("form", name="Escalate this ticket")
    escalate.get_by_label("To").select_option(label="Mona Mate")
    escalate.get_by_label("Why").fill("Payment check needed")
    escalate.get_by_role("button", name="Escalate").click()
    expect(owner.get_by_role("region", name="Escalation")).to_contain_text("Payment check needed")

    # A reply from the web, delivered by the bot.
    reply = owner.get_by_role("form", name="Reply to the customer")
    reply.get_by_role("textbox").fill("Checking your payment now.")
    reply.get_by_role("button", name="Send reply").click()
    expect(owner.get_by_text("Checking your payment now.")).to_be_visible()
    expect(owner.get_by_text("Sending to Discord…")).to_be_visible()
    claimed = bot.post("/api/v1/discord/reply-deliveries/claim", json={"discord_guild_ids": [GUILD]})
    assert claimed.status_code == 200, claimed.text
    mine = [d for d in claimed.json()["data"] if d.get("ticket_id") == ticket_id]
    assert mine, claimed.text
    for delivery in mine:
        ok = bot.post(f"/api/v1/discord/reply-deliveries/{delivery['message_id']}/sent",
                      json={"discord_message_id": str(int(GUILD) + 200)})
        assert ok.status_code == 200, ok.text
    owner.reload()
    expect(owner.get_by_text("Sent to Discord")).to_be_visible()
    shot(owner, "02-ticket-urgent-escalated-reply-delivered")

    # The teammate sees the escalation and marks it handled.
    mate.goto(f"{WEB}/tickets/{ticket_id}")
    expect(mate.get_by_role("region", name="Escalation")).to_contain_text("you")
    mate.get_by_role("button", name="Mark handled").click()
    expect(mate.get_by_role("region", name="Escalation")).to_have_count(0)

    # Closed in Discord, reopened from the web; the timeline shows the history.
    assert bot.post(f"/api/v1/discord/tickets/{ticket_id}/close",
                    json={"closed_by_discord_user_id": OWNER_DISCORD}).status_code == 200
    owner.reload()
    owner.get_by_role("button", name="Reopen").click()
    expect(owner.get_by_role("button", name="Mark resolved")).to_be_visible()
    owner.reload()
    activity = owner.get_by_role("list", name="Activity")
    expect(activity).to_contain_text(re.compile("reopen", re.I))
    expect(activity).to_contain_text(re.compile("escalat", re.I))
    shot(owner, "03-ticket-reopened-timeline")

    # An order from the ticket, part paid.
    orders = owner.get_by_role("region", name="Orders for this ticket")
    form = orders.get_by_role("form", name="Create order for this ticket")
    form.get_by_label("Product or service").fill("Gold pack")
    form.get_by_label("Price").fill("100")
    form.get_by_role("button", name="Add order").click()
    orders.get_by_role("link", name=re.compile("Gold pack")).click()
    pay = owner.get_by_role("form", name="Record a payment")
    pay.get_by_label("Amount").fill("40")
    pay.get_by_role("button", name="Record payment").click()
    expect(owner.get_by_role("table", name="Payments ledger")).to_contain_text("40")
    expect(owner.get_by_label("Paid so far")).to_contain_text("40")
    shot(owner, "04-order-part-paid")

    # The customer: their ticket, their order and what they paid, from the Customers page.
    owner.get_by_role("link", name="Customers", exact=True).click()
    customers = owner.get_by_role("table", name="Customers")
    expect(customers).to_contain_text("40.00 USD")
    customers.get_by_role("link", name=f"Discord user {CUSTOMER_DISCORD}").click()
    expect(owner.get_by_role("heading", name=f"Discord user {CUSTOMER_DISCORD}")).to_be_visible()
    expect(owner.get_by_role("table", name="Customer tickets")).to_contain_text("Where is my order?")
    expect(owner.get_by_role("table", name="Customer orders")).to_contain_text("Gold pack")
    shot(owner, "04b-customer")

    # Reports, system status, auto-assign.
    owner.goto(f"{WEB}/reports")
    expect(owner.get_by_role("heading", level=1)).to_be_visible()
    expect(owner.get_by_text("40").first).to_be_visible()
    shot(owner, "05-monthly-report")
    owner.goto(f"{WEB}/")
    status = owner.get_by_role("region", name="System status")
    expect(status).to_contain_text("Discord bot")
    expect(status).to_contain_text("Replies waiting for Discord: 1")  # the reopen notice, not yet posted
    shot(owner, "06-dashboard-system-status")
    owner.goto(f"{WEB}/schedule")
    handover = owner.get_by_role("region", name="Hand over and share out tickets")
    handover.get_by_label("Hand over and share out tickets by shift").click()  # updates after the server answers
    expect(handover.get_by_label("Hand over and share out tickets by shift")).to_be_checked()
    handover.get_by_role("button", name="Do it now").click()
    expect(handover.get_by_role("status")).to_have_text("Nothing to move right now.")  # nobody is on shift
    shot(owner, "07-schedule-auto-assign")

    # German.
    owner.goto(f"{WEB}/")
    owner.get_by_label("Language / اللغة / Sprache").select_option("de")
    expect(owner.locator("html")).to_have_attribute("lang", "de")
    expect(owner.get_by_role("region", name="Systemstatus")).to_be_visible()
    shot(owner, "08-dashboard-german")
    owner.get_by_label("Language / اللغة / Sprache").select_option("en")
