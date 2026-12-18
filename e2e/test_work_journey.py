"""Browser end-to-end test of the work features: workspaces, projects, boards, tasks,
assignment, automations, notifications and the audit log, through the web app in Chrome,
against the real API, PostgreSQL, Redis and RabbitMQ. Started by e2e/run.sh.

Journey: the owner signs up and invites a teammate, who joins -> the owner creates a
workspace and a project (ready board with To do / In progress / Review / Done), gives the
teammate access and invites them to the project -> the teammate accepts -> the owner adds a
task, moves it across the board (its status follows), edits it, sets a due date and assigns
the teammate -> the owner builds an automation (Open -> Escalated: priority critical and
notify the teammate) and runs it on the task -> the task is critical, the run is in its
history, the teammate sees the notification and the task -> the audit log shows the work ->
another organization cannot open the project or the task.
"""

from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from test_mvp_journey import API, BOT, PASSWORD, RUN, WEB, BotClient, browser, sign_in, sign_up, to_web, wait_for_link  # noqa: F401

SLUG = f"work-{RUN}"
OWNER = f"work-owner-{RUN}@example.com"
MATE = f"work-mate-{RUN}@example.com"


def _select(page: Page, label: str, option_text: str) -> None:
    page.get_by_label(label).select_option(label=option_text)


def test_the_work_journey(browser) -> None:  # noqa: F811 - the fixture
    owner = browser.new_page()
    sign_up(owner, f"Work Co {RUN}", SLUG, "Olivia Owner", OWNER)
    sign_in(owner, SLUG, OWNER)

    # Teammate joins the organization.
    owner.get_by_role("link", name="Invitations", exact=True).click()
    owner.get_by_label("Email to invite").fill(MATE)
    owner.get_by_role("button", name="Send invitation").click()
    expect(owner.get_by_text(MATE)).to_be_visible()
    mate = browser.new_page()
    mate.goto(to_web(wait_for_link(MATE, "/accept-invitation")))
    mate.get_by_label("Your name").fill("Mo Mate")
    mate.get_by_label("Password", exact=True).fill(PASSWORD)
    mate.get_by_label("Confirm password").fill(PASSWORD)
    mate.get_by_role("button", name="Accept invitation").click()
    expect(mate.get_by_role("heading", name="You're in")).to_be_visible()
    sign_in(mate, SLUG, MATE)

    # 1. Workspace and a ready-to-use project.
    owner.get_by_role("link", name="Work", exact=True).click()
    owner.get_by_label("Workspace name").fill("Operations")
    owner.get_by_role("button", name="Create workspace").click()
    workspace = owner.get_by_role("region", name="Workspace Operations")
    expect(workspace).to_be_visible()
    workspace.get_by_label("Project name").fill("Store launch")
    workspace.get_by_role("button", name="Create project").click()
    expect(owner.get_by_role("heading", name="Store launch")).to_be_visible(timeout=15000)
    project_url = owner.url
    board = owner.get_by_label("Board")
    for column in ("To do", "In progress", "Review", "Done"):
        expect(board.get_by_role("region", name=f"Column {column}")).to_be_visible()

    # 2. The teammate gets access: workspace, then a project invitation they accept.
    owner.get_by_role("link", name="All projects").click()
    _select(owner, "Give a teammate access to this workspace", "Mo Mate")
    owner.get_by_role("button", name="Add to workspace").click()
    expect(owner.get_by_role("status")).to_contain_text("Mo Mate can now see the projects")
    owner.goto(project_url)
    members = owner.get_by_role("region", name="Project members")
    _select(owner, "Invite a teammate", "Mo Mate")
    owner.get_by_role("button", name="Invite").click()
    expect(members.get_by_text("contributor (invited)")).to_be_visible()

    mate.get_by_role("link", name="Work", exact=True).click()
    mate.get_by_role("link", name="Store launch").click()
    mate.get_by_role("button", name="Accept invitation").click()
    expect(mate.get_by_role("button", name="Add task")).to_be_visible()

    # 3. A task moves across the board; its status follows the column.
    owner.reload()
    owner.get_by_label("New task").fill("Write the refund FAQ")
    _select(owner, "Priority", "high")
    owner.get_by_role("button", name="Add task").click()
    todo = board.get_by_role("region", name="Column To do")
    expect(todo.get_by_role("article", name="Task Write the refund FAQ")).to_be_visible()
    owner.get_by_label("Move Write the refund FAQ").select_option(label="In progress")
    expect(board.get_by_role("region", name="Column In progress").get_by_role(
        "article", name="Task Write the refund FAQ")).to_be_visible()
    # Drag and drop works too (the picker stays for keyboard users).
    owner.get_by_role("article", name="Task Write the refund FAQ").drag_to(
        board.get_by_role("region", name="Column Done"))
    expect(board.get_by_role("region", name="Column Done").get_by_role(
        "article", name="Task Write the refund FAQ")).to_be_visible()

    # 4. Task page: status matches the board, edit, due date, assign the teammate.
    owner.get_by_role("link", name="Write the refund FAQ").click()
    expect(owner.get_by_role("heading", name="Write the refund FAQ")).to_be_visible()
    task_url = owner.url
    expect(owner.get_by_label("Status")).to_have_value("done")
    _select(owner, "Status", "In progress")
    expect(owner.get_by_label("Status")).to_have_value("in_progress")
    owner.get_by_role("button", name="Edit").click()
    owner.get_by_label("Description").fill("Cover double charges and refunds.")
    owner.get_by_role("button", name="Save").click()
    expect(owner.get_by_text("Cover double charges and refunds.")).to_be_visible()
    owner.get_by_label("Due date").fill("2030-01-15")
    expect(owner.get_by_label("Due date")).to_have_value("2030-01-15")
    _select(owner, "Assign to", "Mo Mate")
    owner.get_by_role("button", name="Assign").click()
    assignees = owner.get_by_role("region", name="Assignees")
    expect(assignees.get_by_text("Mo Mate")).to_be_visible()

    # 4b. Comments: the owner mentions the teammate, who replies; edit and delete.
    comments = owner.get_by_role("region", name="Comments")
    comments.get_by_label("Write a comment").fill("Please review the wording.")
    comments.get_by_label("Mention").select_option(label="Mo Mate")
    expect(comments.get_by_label("Write a comment")).to_have_value("Please review the wording. @Mo Mate ")
    comments.get_by_role("button", name="Post comment").click()
    owner_comment = comments.get_by_role("listitem", name="Comment by Olivia Owner")
    expect(owner_comment.get_by_text("Please review the wording. @Mo Mate")).to_be_visible()
    owner_comment.get_by_role("button", name="Edit comment").click()
    comments.get_by_label("Edited comment").fill("Please review the wording today. @Mo Mate")
    comments.get_by_role("button", name="Save comment").click()
    expect(owner_comment.get_by_text("edited", exact=False)).to_be_visible()

    mate.goto(task_url)
    mate_comments = mate.get_by_role("region", name="Comments")
    expect(mate_comments.get_by_text("Please review the wording today. @Mo Mate")).to_be_visible()
    expect(mate_comments.get_by_role("listitem", name="Comment by Olivia Owner").get_by_role(
        "button", name="Edit comment")).to_have_count(0)  # not the author
    mate_comments.get_by_label("Write a comment").fill("Typo, ignore")
    mate_comments.get_by_role("button", name="Post comment").click()
    mine = mate_comments.get_by_role("listitem", name="Comment by Mo Mate")
    expect(mine).to_be_visible()
    mate.once("dialog", lambda dialog: dialog.accept())
    mine.get_by_role("button", name="Delete comment").click()
    expect(mate_comments.get_by_text("Typo, ignore")).to_have_count(0)

    # 4c. Labels, subtasks and "blocked by".
    owner.goto(task_url)
    labels = owner.get_by_role("region", name="Labels")
    labels.get_by_label("New label").fill("Urgent")
    labels.get_by_role("button", name="Create label").click()
    expect(labels.get_by_text("Urgent")).to_be_visible()
    subtasks = owner.get_by_role("region", name="Subtasks")
    subtasks.get_by_label("New subtask").fill("Draft the answers")
    subtasks.get_by_role("button", name="Add subtask").click()
    expect(subtasks.get_by_role("link", name="Draft the answers")).to_be_visible()
    blocked = owner.get_by_role("region", name="Blocked by")
    blocked.get_by_label("Waits for").select_option(label="Draft the answers")
    blocked.get_by_role("button", name="Add", exact=True).click()
    expect(blocked.get_by_role("link", name="Draft the answers")).to_be_visible()
    expect(blocked.get_by_text("Not done")).to_be_visible()

    # 4d. Column settings: a WIP limit shows next to the count.
    owner.goto(project_url)
    review = owner.get_by_label("Board").get_by_role("region", name="Column Review")
    review.get_by_text("Column settings").click()
    review.get_by_label("Limit (WIP)").fill("3")
    review.get_by_role("button", name="Save column").click()
    expect(review.get_by_text("0 / 3")).to_be_visible()

    # 5. Automation: Open -> Escalated raises the priority and notifies the teammate.
    owner.goto(project_url)
    owner.get_by_role("link", name="Automations").click()
    owner.get_by_label("Automation name").fill("Escalation")
    owner.get_by_label("Steps (comma-separated)").fill("Open, Escalated")
    owner.get_by_role("button", name="Create automation").click()
    step = owner.get_by_label("Step change Move to Escalated")
    expect(step).to_be_visible()
    step.get_by_label("Action", exact=True).select_option(label="Change priority")
    step.get_by_label("Action priority").select_option(label="critical")
    step.get_by_role("button", name="Add action").click()
    expect(step.get_by_text("Change priority to critical")).to_be_visible()
    step.get_by_label("Action", exact=True).select_option(label="Notify")
    step.get_by_label("Action member").select_option(label="Mo Mate")
    step.get_by_label("Action message").fill("The refund FAQ needs you now")
    step.get_by_role("button", name="Add action").click()
    expect(step.get_by_text(re.compile("Notify Mo Mate"))).to_be_visible()

    # The escalation needs a ticked checklist item and a teammate's approval.
    gates = owner.get_by_label("Gates of Move to Escalated")
    gates.get_by_role("textbox", name="Checklist item").fill("Customer was told")
    gates.get_by_role("button", name="Add item").click()
    expect(gates.get_by_text("Customer was told")).to_be_visible()
    gates.get_by_label("Requires approval for Move to Escalated").click()  # saved, then re-rendered checked
    expect(gates.get_by_label("Requires approval for Move to Escalated")).to_be_checked()

    owner.goto(task_url)
    automation = owner.get_by_label("Automation Escalation")
    automation.get_by_role("button", name="Start this automation").click()
    expect(automation.get_by_text("Current step: Open")).to_be_visible()
    run_step = automation.get_by_role("button", name="Move to Escalated")
    expect(run_step).to_be_disabled()  # checklist and approval first
    automation.get_by_role("button", name="Mark done").click()
    expect(automation.get_by_text("☑ Customer was told")).to_be_visible()
    automation.get_by_role("button", name="Ask for approval").click()
    expect(automation.get_by_text(re.compile("Waiting for approval"))).to_be_visible()
    expect(automation.get_by_role("button", name="Approve")).to_have_count(0)  # not your own request
    mate.goto(task_url)
    mate.get_by_label("Automation Escalation").get_by_role("button", name="Approve").click()
    expect(mate.get_by_label("Automation Escalation").get_by_text("Approved", exact=True)).to_be_visible()
    owner.reload()
    automation = owner.get_by_label("Automation Escalation")
    automation.get_by_role("button", name="Move to Escalated").click()
    expect(automation.get_by_text("Current step: Escalated")).to_be_visible()
    expect(owner.get_by_label("History of Escalation").get_by_text("Open → Escalated")).to_be_visible()
    expect(owner.get_by_label("Priority", exact=True)).to_have_value("critical")

    # 6. The teammate is notified and sees the assigned task.
    mate.get_by_role("link", name=re.compile("^Notifications")).click()
    notifications = mate.get_by_role("list", name="Notifications")
    expect(notifications.get_by_text("The refund FAQ needs you now")).to_be_visible()
    expect(notifications.get_by_text(re.compile("assigned to 'Write the refund FAQ'"))).to_be_visible()
    expect(notifications.get_by_text("Olivia Owner mentioned you on 'Write the refund FAQ'")).to_be_visible()
    mate.get_by_role("button", name="Mark all as read").click()
    expect(mate.get_by_role("button", name="Mark all as read")).to_be_hidden()
    mate.goto(task_url)
    expect(mate.get_by_role("heading", name="Write the refund FAQ")).to_be_visible()

    # 6b. Commissions: 10% for the teammate, on a paid order they handle; approved; they see it.
    owner.get_by_role("link", name="Commissions", exact=True).click()
    rule_form = owner.get_by_role("form", name="Set commission rule")
    rule_form.get_by_label("Rule member").select_option(label="Mo Mate")
    rule_form.get_by_label("Rule value").fill("10")
    rule_form.get_by_role("button", name="Save rule").click()
    expect(owner.get_by_role("region", name="Commission rules").get_by_text("10.00% of each order")).to_be_visible()
    owner.get_by_role("link", name="Orders", exact=True).click()
    order_form = owner.get_by_role("form", name="Create order")
    order_form.get_by_label("Product or service").fill("Logo design")
    order_form.get_by_label("Price").fill("200")
    order_form.get_by_label("Currency").select_option("EGP")
    order_form.get_by_label("Handled by").select_option(label="Mo Mate")
    order_form.get_by_role("button", name="Add order").click()
    owner.get_by_role("link", name="Logo design").click()
    owner.get_by_label("Payment", exact=True).select_option(label="Paid")
    expect(owner.get_by_label("Recorded commission")).to_contain_text("20.00 EGP")
    owner.get_by_role("link", name="Commissions", exact=True).click()
    statement = owner.get_by_role("region", name="Statement of Mo Mate")
    expect(statement.get_by_text("Commission: 20.00 EGP")).to_be_visible()
    statement.get_by_role("button", name="Approve this statement").click()
    expect(statement.get_by_text(re.compile("^Approved"))).to_be_visible()
    mate.get_by_role("link", name="Commissions", exact=True).click()
    expect(mate.get_by_role("region", name="Statement of Mo Mate").get_by_text("Commission: 20.00 EGP")).to_be_visible()
    expect(mate.get_by_role("form", name="Set commission rule")).to_have_count(0)

    # 6b2. Link the FAQ task to the order; the order page lists the task, the teammate sees the link.
    owner.goto(task_url)
    task_links = owner.get_by_role("region", name="Linked orders and tickets")
    link_form = task_links.get_by_role("form", name="Add a link")
    link_form.get_by_label("Link to").select_option("order")
    which = link_form.get_by_label("Which one")
    which.locator("option", has_text="Logo design").wait_for(state="attached")
    which.select_option(which.locator("option", has_text="Logo design").get_attribute("value"))
    link_form.get_by_role("button", name="Add link").click()
    order_link = task_links.get_by_role("link", name=re.compile("Logo design"))
    expect(order_link).to_be_visible()
    order_link.click()
    linked_tasks = owner.get_by_role("region", name="Linked tasks")
    expect(linked_tasks.get_by_role("link", name="Write the refund FAQ")).to_be_visible()
    mate.goto(task_url)
    expect(mate.get_by_role("region", name="Linked orders and tickets").get_by_role(
        "link", name=re.compile("Logo design"))).to_be_visible()

    # 6c. Schedule: a shift covering now puts the teammate "on now"; their leave gets approved.
    import datetime as _dt
    today = _dt.datetime.now()
    tomorrow = (today + _dt.timedelta(days=1)).date().isoformat()
    owner.get_by_role("link", name="Schedule", exact=True).click()
    shift_form = owner.get_by_role("form", name="Add shift")
    shift_form.get_by_label("Shift member").select_option(label="Mo Mate")
    shift_form.get_by_label("Shift day").select_option(str(today.weekday()))
    shift_form.get_by_label("Shift start").fill("00:00")
    shift_form.get_by_label("Shift end").fill("23:59")
    shift_form.get_by_role("button", name="Add shift").click()
    expect(owner.get_by_role("region", name="On now").get_by_text("Mo Mate")).to_be_visible()
    expect(owner.get_by_role("table", name="Shift table").get_by_text("00:00–23:59")).to_be_visible()
    # The Discord bot's /on-now asks the API by server: link a server, then ask.
    owner.get_by_role("link", name="Discord", exact=True).click()
    owner.get_by_role("button", name="Create setup code").click()
    code = owner.locator("p").filter(has_text=re.compile(r"^[A-Za-z0-9-]{6,}$")).first.inner_text().strip()
    work_guild = str(2 * 10**17 + int(RUN, 16) % 10**17)
    bot = BotClient(API, BOT)
    assert bot.post("/api/v1/discord/setup/complete", json={
        "code": code, "discord_guild_id": work_guild, "discord_guild_name": f"Work Server {RUN}",
        "discord_user_id": "500000000000000002"}).status_code in (200, 201)
    on_now = bot.get(f"/api/v1/discord/staff/on-now?discord_guild_id={work_guild}&tz=UTC")
    assert on_now.status_code == 200, on_now.text
    assert [e["display_name"] for e in on_now.json()["data"]] == ["Mo Mate"]
    assert set(on_now.json()["data"][0]) == {"display_name", "start_time", "end_time", "timezone"}  # no emails or ids
    assert bot.get("/api/v1/discord/staff/on-now?discord_guild_id=1&tz=UTC").status_code == 422  # unknown server
    owner.get_by_role("link", name="Schedule", exact=True).click()
    mate.get_by_role("link", name="Schedule", exact=True).click()
    expect(mate.get_by_role("form", name="Add shift")).to_have_count(0)  # managers only
    mate.get_by_label("Leave from").fill(tomorrow)
    mate.get_by_label("Leave to").fill(tomorrow)
    mate.get_by_label("Leave reason").fill("Exam")
    mate.get_by_role("button", name="Request leave").click()
    expect(mate.get_by_role("listitem", name="Leave of Mo Mate").get_by_text("Pending")).to_be_visible()
    owner.reload()
    leave = owner.get_by_role("listitem", name="Leave of Mo Mate")
    leave.get_by_role("button", name="Approve").click()
    expect(leave.get_by_text("Approved")).to_be_visible()

    # 7. The audit log records the work.
    owner.get_by_role("link", name="Audit log").click()
    entries = owner.get_by_role("table", name="Audit log entries")
    for action in ("project created", "task created", "task assigned", "workflow created", "task comment added"):
        expect(entries.get_by_text(action, exact=True).first).to_be_visible()

    # 7a. Sprints and swimlanes.
    owner.goto(project_url)
    owner.get_by_role("link", name="Sprints", exact=True).click()
    owner.get_by_label("Sprint name").fill("Sprint 1")
    owner.get_by_label("Sprint goal").fill("Refund help")
    owner.get_by_role("button", name="Create sprint").click()
    sprint = owner.get_by_role("region", name="Sprint Sprint 1")
    sprint.get_by_label("Task for Sprint 1").select_option(label="Write the refund FAQ")
    sprint.get_by_role("button", name="Add to sprint").click()
    expect(sprint.get_by_role("link", name="Write the refund FAQ")).to_be_visible()
    sprint.get_by_label("Points for Write the refund FAQ").fill("5")
    sprint.get_by_label("Points for Write the refund FAQ").blur()
    expect(sprint.get_by_text(re.compile("Points: 5"))).to_be_visible()
    sprint.get_by_role("button", name="Start sprint").click()
    expect(sprint.get_by_text("Active", exact=True)).to_be_visible()
    sprint.get_by_role("button", name="Complete sprint").click()
    expect(sprint.get_by_text("Completed", exact=True)).to_be_visible()
    expect(sprint.get_by_text(re.compile("Velocity:"))).to_be_visible()
    owner.goto(project_url)
    owner.get_by_label("Group rows by").select_option("priority")
    expect(owner.get_by_role("region", name=re.compile("^Swimlane critical", re.I))).to_be_visible()
    owner.get_by_label("Group rows by").select_option("none")
    expect(owner.get_by_label("Board", exact=True)).to_be_visible()
    owner.get_by_role("link", name="Audit log").click()

    # 7b. Arabic interface: right to left, translated, still signed in; then back to English.
    owner.get_by_label("Language / اللغة / Sprache").select_option("ar")
    expect(owner.locator("html")).to_have_attribute("dir", "rtl")
    expect(owner.get_by_role("link", name="الطلبات")).to_be_visible()
    expect(owner.get_by_role("heading", name="سجل العمليات")).to_be_visible()
    owner.reload()
    expect(owner.get_by_role("link", name="الطلبات")).to_be_visible()  # remembered
    owner.get_by_label("Language / اللغة / Sprache").select_option("en")
    expect(owner.locator("html")).to_have_attribute("dir", "ltr")
    expect(owner.get_by_role("link", name="Orders", exact=True)).to_be_visible()

    # 8. Isolation: another organization cannot open the project or the task.
    other = browser.new_page()
    sign_up(other, f"Rival {RUN}", f"rival-{RUN}", "Rival", f"rival-{RUN}@example.com")
    sign_in(other, f"rival-{RUN}", f"rival-{RUN}@example.com")
    other.goto(project_url)
    expect(other.get_by_role("heading", name="Project not found")).to_be_visible()
    other.goto(task_url)
    expect(other.get_by_role("heading", name="Task not found")).to_be_visible()
