import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

BUFFER_MS = (20, 30, 40, 60, 80)
RETRY_SECONDS = (1, 2, 3, 5, 10, 30)


@dataclass
class Settings:
    source: str = ""
    output: str = ""
    source_name: str = ""
    output_name: str = ""
    buffer_ms: int = 30
    volume: int = 50
    muted: bool = False
    reconnect: bool = True
    retry_seconds: int = 3
    gateway_ids: list[str] = field(default_factory=list)

    def __post_init__(self):
        self.remember_gateway(self.source)

    def remember_gateway(self, endpoint_id):
        if endpoint_id and endpoint_id not in self.gateway_ids:
            self.gateway_ids.append(endpoint_id)

    @classmethod
    def load(cls, path, *, strict=False):
        result = cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("Ожидался объект JSON")
            for field in fields(cls):
                value = raw.get(field.name)
                if field.name == "gateway_ids" and isinstance(value, list):
                    for endpoint_id in value:
                        if isinstance(endpoint_id, str):
                            result.remember_gateway(endpoint_id)
                elif type(value) is type(getattr(result, field.name)):
                    setattr(result, field.name, value)
            # The saved TX source is the assigned gateway in older configurations.
            result.remember_gateway(result.source)
            result.volume = min(100, max(0, result.volume))
            if result.buffer_ms not in BUFFER_MS:
                result.buffer_ms = cls.buffer_ms
            if result.retry_seconds not in RETRY_SECONDS:
                result.retry_seconds = cls.retry_seconds
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError, ValueError):
            if strict:
                raise
            logging.exception("Ошибка чтения настроек %s", path)
        return result

    def save(self, path):
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def save_changes(self, path, changed_fields):
        # Recover untouched preferences even after a transient startup read failure.
        saved = self.load(path, strict=True)
        for name in changed_fields:
            setattr(saved, name, getattr(self, name))
        for endpoint_id in self.gateway_ids:
            saved.remember_gateway(endpoint_id)
        saved.save(path)
        self.gateway_ids = saved.gateway_ids


def data_dir():
    return Path(os.environ["LOCALAPPDATA"]) / "FRN Audio Monitor"
