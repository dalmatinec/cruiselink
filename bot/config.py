"""Конфигурация из .env. Только то, что нельзя хранить в базе: всё остальное меняется в /admin."""
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True, slots=True)
class Config:
    bot_token: str                 # главный бот: меню для людей + админка
    owner_ids: frozenset[int]
    data_dir: Path
    log_level: str
    gen_token: str = ""            # скрытый бот-генератор ссылок (пусто - ссылки делает главный бот)
    webhook_base: str = ""         # https://домен - если пусто, боты работают через long polling
    webhook_secret: str = ""
    web_host: str = "127.0.0.1"
    web_port: int = 8080
    design_command: str = "oform"  # секретная команда оформления (без /), только для владельцев
    web_login: str = ""  # вход в веб-админку из установщика (дальше меняется в боте или на сайте)
    web_hash: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bot.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def use_webhook(self) -> bool:
        return bool(self.webhook_base)

    def hook_url(self, bot_id: int) -> str:
        return f"{self.webhook_base.rstrip('/')}/tg/{bot_id}"

    def hook_secret(self, bot_id: int) -> str:
        """Секрет вебхука для каждого бота свой: чужой запрос на /tg/<id> не пройдёт."""
        base = self.webhook_secret or self.bot_token
        return hashlib.sha256(f"{base}:{bot_id}".encode()).hexdigest()[:48]


def load_config() -> Config:
    _load_dotenv(Path(".env"))
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN не задан (см. .env.example)")
    raw = os.environ.get("OWNER_IDS") or os.environ.get("ADMIN_IDS", "")
    owners = frozenset(int(x) for x in raw.replace(" ", "").split(",") if x)
    if not owners:
        raise SystemExit("OWNER_IDS не задан: укажите Telegram ID владельца (через запятую)")
    return Config(
        bot_token=token,
        owner_ids=owners,
        data_dir=Path(os.environ.get("DATA_DIR", "data")),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        gen_token=os.environ.get("GEN_TOKEN", "").strip(),
        webhook_base=os.environ.get("WEBHOOK_BASE", "").strip(),
        webhook_secret=os.environ.get("WEBHOOK_SECRET", "").strip(),
        web_host=os.environ.get("WEB_HOST", "127.0.0.1").strip(),
        web_port=int(os.environ.get("WEB_PORT", "8080")),
        design_command=(os.environ.get("DESIGN_COMMAND", "oform").strip().lstrip("/") or "oform").lower(),
        web_login=os.environ.get("WEB_LOGIN", "").strip(),
        web_hash=os.environ.get("WEB_PASSWORD_HASH", "").strip(),
    )
