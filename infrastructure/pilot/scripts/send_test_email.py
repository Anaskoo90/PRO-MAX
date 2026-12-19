"""Send one test email with the pilot's mail settings (the same sender the product uses).

Usage (by pilot.ps1 / pilot.sh "email test <address>"), inside the api container:
    app-env.sh python /pilot-bin/send_test_email.py you@example.com
Prints where it was sent through, never the password.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys

# Run as a file from /pilot-bin, Python looks for imports next to the script: add the
# platform's own folder (the image's working directory) so `app` is found.
sys.path.insert(0, os.environ.get("PILOT_PLATFORM_DIR", os.getcwd()))

from app.platform_core.configuration.settings import get_settings  # noqa: E402
from app.platform_core.notifications.email_provider import (  # noqa: E402
    EmailMessage,
    EmailSendError,
    SmtpEmailProvider,
)

_ADDRESS = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not _ADDRESS.match(argv[1]):
        print("Usage: email test you@example.com", file=sys.stderr)
        return 2
    s = get_settings()
    provider = SmtpEmailProvider(
        host=s.smtp_host, port=s.smtp_port, from_address=s.smtp_from_address, from_name=s.smtp_from_name,
        username=s.smtp_username, password=s.smtp_password.get_secret_value() if s.smtp_password else None,
        use_ssl=s.smtp_use_ssl, start_tls=s.smtp_start_tls, timeout_seconds=s.smtp_timeout_seconds,
    )
    where = f"{s.smtp_host}:{s.smtp_port}"
    try:
        asyncio.run(provider.send(EmailMessage(
            to_address=argv[1], subject="GuildDesk test email",
            html_body="<p>This is a test from your GuildDesk pilot. Emails are working.</p>",
            text_body="This is a test from your GuildDesk pilot. Emails are working.",
        )))
    except EmailSendError as error:
        cause = error.__cause__
        print(f"Sending through {where} failed: {type(cause).__name__ if cause else 'error'}. "
              "Check the server, port, username and password (pilot email).", file=sys.stderr)
        return 1
    mailbox = " (the local Mailpit inbox: http://127.0.0.1:8025)" if s.smtp_host == "mailpit" else ""
    print(f"Test email sent to {argv[1]} through {where}{mailbox}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
