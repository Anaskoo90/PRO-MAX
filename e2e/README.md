# End-to-end tests

`test_mvp_journey.py` drives the MVP journey in Chrome against the real API, PostgreSQL, Redis
and RabbitMQ: sign-up and email verification, Discord linking with a one-time code, tickets with
their conversation and attachment (the Discord side through the bot's own HTTP API), category
management, inviting and onboarding a teammate, cross-organization isolation, and sign-out.

`test_work_journey.py` covers workspaces, projects, boards, tasks, automations and the audit log.
`test_operations_journey.py` covers the store-operations features: linking a member's Discord
account, priority and escalation, a website reply delivered by the bot, reopening a closed
ticket, the activity timeline, a part-paid order, the monthly report, the system status, shift
auto-assign and the German interface. Set `E2E_SCREENSHOTS=<dir>` to save a screenshot per step.

Run locally with the services up and migrated (see `.github/workflows/e2e.yml` for the exact
environment):

```bash
E2E_PYTHON=.venv/bin/python E2E_TEST_PYTHON=<python with playwright and pytest> bash e2e/run.sh
```

`smtp_sink.py` is a local SMTP receiver for the verification and invitation emails; it listens
on 127.0.0.1 only. A live Discord server is validated separately (manual test matrix D1-D13).
The journey commits real organizations, so point `DATABASE_URL` at a database of its own, not the
one the backend test suite uses: some backend tests assume no organization roles exist yet.
Each run registers two organizations, so locally the registration rate limit (5 per IP per hour)
allows about two runs an hour against the same Redis.
