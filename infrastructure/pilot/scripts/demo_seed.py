"""Fill the pilot with demo companies, people and work, through the product's own API.

Run with `.\\pilot.ps1 demo` (Windows) or `./pilot.sh demo`: it asks you for one password that
every demo account gets, so you can sign in as any of them. The password is read from the
DEMO_PASSWORD environment variable of this process only and is never printed.

For each company it: registers the organization, verifies the owner's email with the link
from the pilot mailbox (Mailpit), signs in, invites the staff and accepts each invitation
from its email, then creates teams, a workspace, projects, a board and tasks with assignees,
priorities, due dates, statuses and comments. Nothing is written to the database directly.

Demo addresses use example.com subdomains, so no real person ever receives an email.
Safe to run twice: a company whose slug already exists is skipped.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

API = os.environ.get("DEMO_API", "http://127.0.0.1:8000") + "/api/v1"
MAILPIT = os.environ.get("DEMO_MAILPIT", "http://mailpit:8025")
MAIL_DIR = os.environ.get("DEMO_MAIL_DIR")  # local tests: a directory of .eml files instead of Mailpit
SUFFIX = os.environ.get("DEMO_SLUG_SUFFIX", "")  # local tests only: unique slugs and addresses

COMPANIES = [
    {
        "name": "نايل تك للبرمجيات", "slug": "nile-tech", "domain": "niletech.example.com",
        "owner": ("mona", "منى عادل"),
        "staff": [("karim", "كريم حسن"), ("sara", "سارة محمود"), ("omar", "عمر خالد"),
                  ("laila", "ليلى سمير"), ("youssef", "يوسف إبراهيم"), ("nour", "نور الدين")],
        "teams": [("فريق التطوير", [0, 2, 4]), ("فريق الدعم الفني", [1, 3, 5])],
        "projects": {
            "تطبيق المتجر": [
                ("تصميم شاشة تسجيل الدخول", "high", "done"), ("ربط بوابة الدفع", "critical", "in_progress"),
                ("صفحة سلة المشتريات", "high", "in_progress"), ("إشعارات الطلبات", "medium", "todo"),
                ("اختبار الأداء على الموبايل", "medium", "review"), ("إصلاح خطأ تكرار الطلب", "critical", "todo"),
                ("ترجمة الواجهة للعربي", "low", "todo"),
            ],
            "لوحة التحكم الداخلية": [
                ("تقارير المبيعات الشهرية", "high", "in_progress"), ("صلاحيات الموظفين", "medium", "todo"),
                ("تصدير البيانات Excel", "low", "done"), ("تحسين سرعة البحث", "medium", "review"),
            ],
        },
    },
    {
        "name": "متجر القاهرة للألعاب", "slug": "cairo-games", "domain": "cairogames.example.com",
        "owner": ("ahmed", "أحمد فؤاد"),
        "staff": [("hana", "هنا مصطفى"), ("tarek", "طارق سعيد"), ("mariam", "مريم أشرف"),
                  ("ziad", "زياد عمرو"), ("salma", "سلمى رضا")],
        "teams": [("فريق المبيعات", [0, 2]), ("فريق خدمة العملاء", [1, 3, 4])],
        "projects": {
            "حملة عروض الشتاء": [
                ("تصميم بانرات العرض", "high", "done"), ("تحديد أسعار الخصومات", "critical", "in_progress"),
                ("نشر الإعلان على ديسكورد", "medium", "todo"), ("كوبونات للعملاء القدام", "medium", "todo"),
                ("متابعة نتائج الحملة", "low", "todo"),
            ],
            "تنظيم المخزون": [
                ("جرد أكواد الألعاب", "high", "in_progress"), ("ربط المخزون بالموقع", "critical", "todo"),
                ("قائمة الموردين الجدد", "low", "review"),
            ],
        },
    },
    {
        "name": "استوديو دلتا للتصميم", "slug": "delta-design", "domain": "deltadesign.example.com",
        "owner": ("rana", "رنا جمال"),
        "staff": [("hossam", "حسام وليد"), ("dina", "دينا كمال"), ("mostafa", "مصطفى ناصر"),
                  ("aya", "آية حمدي")],
        "teams": [("فريق التصميم", [0, 1, 3]), ("فريق المونتاج", [2])],
        "projects": {
            "هوية بصرية لعميل مطعم": [
                ("اسكتشات اللوجو", "high", "done"), ("اختيار الألوان والخطوط", "medium", "review"),
                ("تصميم المنيو", "high", "in_progress"), ("تصميم كروت البزنس", "low", "todo"),
                ("تسليم الملفات النهائية", "critical", "todo"),
            ],
            "فيديو إعلاني 30 ثانية": [
                ("كتابة السكريبت", "high", "done"), ("تصوير المشاهد", "high", "in_progress"),
                ("المونتاج والمؤثرات", "medium", "todo"), ("التعليق الصوتي", "medium", "todo"),
            ],
        },
    },
]

COMMENTS = ["تمام، شغال عليها النهارده", "محتاج توضيح بسيط من العميل", "خلصت أول نسخة، راجعوها",
            "في مشكلة صغيرة هحلها بكرة", "اتأجلت لحد ما يوصل الملف"]
STATUSES = ["todo", "in_progress", "review", "done"]


class ApiError(Exception):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"{status}: {body[:200]}")
        self.status = status


def call(method: str, path: str, body: dict | None = None, token: str | None = None) -> dict | list:
    """One API request; waits and retries when a rate limit (429) says so."""
    for attempt in range(8):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - local API
                raw = response.read()
                if not raw:
                    return {}
                parsed = json.loads(raw)
                return parsed.get("data", parsed) if isinstance(parsed, dict) else parsed
        except urllib.error.HTTPError as error:
            text = error.read().decode(errors="replace")
            if error.code == 429 and attempt < 7:
                wait = int(error.headers.get("Retry-After") or 60)
                print(f"   (rate limit: waiting {min(wait, 120)}s)", flush=True)
                time.sleep(min(wait, 120))
                continue
            raise ApiError(error.code, text) from None
    raise ApiError(429, "rate limited")


def _mail_texts(address: str) -> list[str]:
    if MAIL_DIR:
        files = sorted(Path(MAIL_DIR).glob("*.eml"))
        return [f.read_text(errors="replace") for f in reversed(files) if address in f.read_text(errors="replace")]
    query = urllib.parse.quote(f'to:"{address}"')
    with urllib.request.urlopen(f"{MAILPIT}/api/v1/search?query={query}", timeout=15) as response:  # noqa: S310
        found = json.loads(response.read())
    texts = []
    for message in found.get("messages", []):
        with urllib.request.urlopen(f"{MAILPIT}/api/v1/message/{message['ID']}", timeout=15) as response:  # noqa: S310
            texts.append(json.loads(response.read()).get("Text", ""))
    return texts


def token_from_mail(address: str, link_path: str) -> str:
    """The token of the newest link to `link_path` emailed to `address` (waits up to 60s)."""
    pattern = re.compile(re.escape(link_path) + r"\?token=([A-Za-z0-9_\-.~%]+)")
    for _ in range(60):
        for text in _mail_texts(address):
            match = pattern.search(text.replace("=\n", "").replace("=3D", "="))
            if match:
                return urllib.parse.unquote(match.group(1))
        time.sleep(1)
    raise RuntimeError(f"no {link_path} email arrived for {address}")


def seed_company(company: dict, password: str) -> None:
    domain = company["domain"] if not SUFFIX else company["domain"].replace(".example.com", f"{SUFFIX}.example.com")
    company = {**company, "slug": company["slug"] + SUFFIX}
    owner_handle, owner_name = company["owner"]
    owner_email = f"{owner_handle}@{domain}"
    print(f"\n== {company['slug']} ({len(company['staff']) + 1} people)", flush=True)

    try:
        call("POST", "/organizations/register", {
            "org_name": company["name"], "slug": company["slug"], "owner_email": owner_email,
            "owner_password": password, "owner_display_name": owner_name,
        })
    except ApiError as error:
        if error.status in (409, 422) and ("slug" in str(error).lower() or "exist" in str(error).lower()):
            print("   already exists: skipped")
            return
        raise
    call("POST", "/users/me/email/verify", {"token": token_from_mail(owner_email, "/verify-email")})
    owner_token = call("POST", "/auth/login", {
        "org_slug": company["slug"], "email": owner_email, "password": password,
    })["access_token"]
    me = call("GET", "/users/me", token=owner_token)
    org_id, owner_id = me["org_id"], me["id"]
    print("   company registered, owner verified and signed in", flush=True)

    roles = {r["name"]: r["id"] for r in call("GET", f"/organizations/{org_id}/roles", token=owner_token)}
    member_role = roles.get("member") or next(iter(roles.values()))
    people: list[str] = []
    tokens: dict[str, str] = {}
    emails: dict[str, str] = {}
    for index, (handle, name) in enumerate(company["staff"]):
        email = f"{handle}@{domain}"
        role = roles.get("org_admin", member_role) if index == 0 else member_role
        call("POST", f"/organizations/{org_id}/invitations", {"email": email, "role_id": role}, token=owner_token)
        user = call("POST", "/invitations/accept", {
            "token": token_from_mail(email, "/accept-invitation"), "password": password, "display_name": name,
        })
        people.append(user["id"])
        emails[user["id"]] = email
        tokens[user["id"]] = call("POST", "/auth/login", {
            "org_slug": company["slug"], "email": email, "password": password,
        })["access_token"]
        print(f"   joined: {name} <{email}>", flush=True)

    for team_name, members in company["teams"]:
        team = call("POST", "/teams", {"name": team_name}, token=owner_token)
        for i in members:
            if i < len(people):
                call("POST", f"/teams/{team['id']}/members", {"user_id": people[i]}, token=owner_token)
    print(f"   teams: {len(company['teams'])}", flush=True)

    workspace = call("POST", "/workspaces", {"name": "الشغل الأساسي", "slug": f"main-{company['slug']}"},
                     token=owner_token)
    for person in people:
        try:
            call("POST", f"/workspaces/{workspace['id']}/members", {"user_id": person, "role": "member"},
                 token=owner_token)
        except ApiError as error:
            print(f"   (workspace member not added: {error.status})")

    everyone = [owner_id, *people]
    now = datetime.now(UTC)
    count, problems = 0, 0
    for p_index, (project_name, tasks) in enumerate(company["projects"].items()):
        project = call("POST", f"/workspaces/{workspace['id']}/projects", {"name": project_name}, token=owner_token)
        for person in people:  # project members: invited by the owner, accepted by each person
            call("POST", f"/projects/{project['id']}/members/invite", {"email": emails[person], "role": "contributor"},
                 token=owner_token)
            call("POST", f"/projects/{project['id']}/members/accept", token=tokens[person])
        call("PUT", f"/projects/{project['id']}/workflow", {
            "name": "Simple", "statuses": STATUSES,
            "transitions": {s: [x for x in STATUSES if x != s] for s in STATUSES},
        }, token=owner_token)
        board = call("POST", f"/projects/{project['id']}/boards", {"name": "لوحة المهام"}, token=owner_token)
        columns = {}
        for label, status in (("للتنفيذ", "todo"), ("جاري", "in_progress"), ("مراجعة", "review"), ("خلصت", "done")):
            columns[status] = call("POST", f"/boards/{board['id']}/columns",
                                   {"name": label, "mapped_task_status": status}, token=owner_token)["id"]
        for t_index, (title, priority, status) in enumerate(tasks):
            try:
                task = call("POST", f"/projects/{project['id']}/tasks", {
                    "title": title, "priority": priority,
                    "description": f"مهمة تجريبية في مشروع {project_name}.",
                    "due_date": (now + timedelta(days=(t_index * 3 + p_index) - 2)).isoformat(),
                }, token=owner_token)
                assignee = everyone[(t_index + p_index) % len(everyone)]
                call("POST", f"/tasks/{task['id']}/assignments",
                     {"assignee_user_id": assignee, "is_primary": True}, token=owner_token)
                if status != "todo":
                    call("POST", f"/tasks/{task['id']}/status", {"status": status}, token=owner_token)
                call("POST", f"/boards/{board['id']}/cards",
                     {"task_id": task["id"], "column_id": columns[status]}, token=owner_token)
                call("POST", f"/tasks/{task['id']}/comments",
                     {"body": COMMENTS[(t_index + p_index) % len(COMMENTS)]}, token=owner_token)
                count += 1
            except ApiError as error:
                problems += 1
                print(f"   problem with task '{title}': {error}", flush=True)
    print(f"   projects: {len(company['projects'])}, tasks: {count}" + (f", problems: {problems}" if problems else ""))
    print(f"   sign in: organization '{company['slug']}', e.g. {owner_email} (owner)", flush=True)


def main() -> int:
    password = os.environ.get("DEMO_PASSWORD", "")
    if not password:
        print("DEMO_PASSWORD is empty: run this through `pilot.ps1 demo`, which asks for it.")
        return 2
    failed = 0
    for company in COMPANIES:
        try:
            seed_company(company, password)
        except (ApiError, RuntimeError, OSError) as error:
            failed += 1
            message = str(error)
            if "too many attempts" in message.lower():
                message = "the pilot allows 5 company sign-ups per hour from one place; run demo again in an hour."
            elif "password" in message.lower():
                message = "the API refused the password (too weak?). Use a longer one with letters, digits and a symbol."
            print(f"   FAILED: {message}", flush=True)
    print("\nDone." if not failed else f"\nDone with {failed} failed compan{'y' if failed == 1 else 'ies'}.")
    print("Every demo account uses the password you just typed. Emails: http://127.0.0.1:8025")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
