"""A minimal local SMTP receiver for end-to-end tests: stores each message as a file.

Usage: python e2e/smtp_sink.py <port> <directory>. Accepts plain SMTP (no TLS, no auth) on
127.0.0.1 only. Never use outside tests.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, out: Path) -> None:
    def send(line: str) -> None:
        writer.write((line + "\r\n").encode())

    send("220 guilddesk-e2e-sink")
    await writer.drain()
    data_mode, lines = False, []
    while not reader.at_eof():
        raw = await reader.readline()
        if not raw:
            break
        line = raw.decode(errors="replace").rstrip("\r\n")
        if data_mode:
            if line == ".":
                (out / f"{time.time_ns()}.eml").write_text("\n".join(lines))
                data_mode, lines = False, []
                send("250 stored")
            else:
                lines.append(line[1:] if line.startswith("..") else line)
        else:
            verb = line.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                send("250 ok")
            elif verb == "DATA":
                data_mode = True
                send("354 end with .")
            elif verb == "QUIT":
                send("221 bye")
                await writer.drain()
                break
            else:
                send("250 ok")
        await writer.drain()
    writer.close()


async def main(port: int, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    server = await asyncio.start_server(lambda r, w: handle(r, w, out), "127.0.0.1", port)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]), Path(sys.argv[2])))
