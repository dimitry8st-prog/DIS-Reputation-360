import json
from pathlib import Path

from config import get_settings


settings = get_settings()
DEFAULT_STATE = {
    "notified_review_ids": [],
    "processed_review_ids": [],
    "telegram_offset": 0,
    "edit_wait": {},
}


class WorkerState:
    def __init__(self, file_path: str) -> None:
        self.path = Path(file_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write(DEFAULT_STATE.copy())

    def _read(self) -> dict:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        merged = {**DEFAULT_STATE, **payload}
        merged["edit_wait"] = dict(payload.get("edit_wait") or {})
        return merged

    def _write(self, payload: dict) -> None:
        self.path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")

    def is_notified(self, review_id: int) -> bool:
        return review_id in self._read()["notified_review_ids"]

    def is_processed(self, review_id: int) -> bool:
        return review_id in self._read()["processed_review_ids"]

    def mark_notified(self, review_id: int) -> None:
        payload = self._read()
        if review_id not in payload["notified_review_ids"]:
            payload["notified_review_ids"].append(review_id)
            self._write(payload)

    def mark_processed(self, review_id: int) -> None:
        payload = self._read()
        if review_id not in payload["processed_review_ids"]:
            payload["processed_review_ids"].append(review_id)
        if review_id not in payload["notified_review_ids"]:
            payload["notified_review_ids"].append(review_id)
        self._write(payload)

    def get_telegram_offset(self) -> int:
        return int(self._read().get("telegram_offset") or 0)

    def set_telegram_offset(self, offset: int) -> None:
        payload = self._read()
        payload["telegram_offset"] = offset
        self._write(payload)

    def get_edit_wait(self, chat_id: str) -> int | None:
        value = self._read()["edit_wait"].get(str(chat_id))
        return int(value) if value is not None else None

    def set_edit_wait(self, chat_id: str, review_id: int | None) -> None:
        payload = self._read()
        wait = dict(payload.get("edit_wait") or {})
        if review_id is None:
            wait.pop(str(chat_id), None)
        else:
            wait[str(chat_id)] = review_id
        payload["edit_wait"] = wait
        self._write(payload)


def get_worker_state() -> WorkerState:
    return WorkerState(settings.state_file_path)
