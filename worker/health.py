import asyncio
import json
from datetime import datetime, timezone


class WorkerHealth:
    def __init__(self) -> None:
        self.site_ready = False
        self.last_poll_ok_at: str | None = None
        self.last_error: str | None = None

    def mark_site_ready(self) -> None:
        self.site_ready = True
        self.last_error = None

    def mark_poll_ok(self) -> None:
        self.site_ready = True
        self.last_poll_ok_at = datetime.now(timezone.utc).isoformat()
        self.last_error = None

    def mark_error(self, error: str) -> None:
        self.last_error = error

    def payload(self) -> dict:
        status = "ok" if self.site_ready else "starting"
        if self.last_error and not self.site_ready:
            status = "error"
        return {
            "status": status,
            "site": "ok" if self.site_ready else "starting",
            "last_poll_ok_at": self.last_poll_ok_at,
            "last_error": self.last_error,
        }


health = WorkerHealth()


async def start_health_server(host: str, port: int) -> asyncio.AbstractServer:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read(1024)
            payload = health.payload()
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            status_code = 200 if payload["status"] == "ok" else 503
            status_text = "OK" if status_code == 200 else "Service Unavailable"
            response = (
                f"HTTP/1.1 {status_code} {status_text}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("ascii") + body
            writer.write(response)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    return await asyncio.start_server(handle, host, port)
