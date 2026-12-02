"""Create the settings for a new, local-only Docker Compose installation."""
import os
from pathlib import Path
import secrets
import tempfile


def initialize(root):
    settings = "\n".join((
        "COMPOSE_PROJECT_NAME=jx-local",
        "COMPOSE_PATH_SEPARATOR=|",
        "COMPOSE_FILE=docker-compose.yml|docker-compose.local.yml",
        "COMPOSE_PROFILES=console",
        "CONSOLE_PUBLIC_URL=https://localhost:8443",
        "DB_PASSWORD=" + secrets.token_hex(32),
        "DB_ROOT_PASSWORD=" + secrets.token_hex(32),
        "APP_DRY_RUN=true",
        "SCHEDULER_ENABLED=false",
        "FEISHU_ENABLED=false",
        "FEISHU_BOT_ENABLED=false",
        "FEISHU_DAILY_REPORT_CHAT_ID=reports",
        "",
    ))
    # Publish only a fully written file. A concurrent run or an existing .env wins.
    fd, temporary = tempfile.mkstemp(dir=root, prefix=".jx-local-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(settings)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, root / ".env")
    finally:
        Path(temporary).unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        initialize(Path(__file__).resolve().parents[1])
    except FileExistsError:
        raise SystemExit("此目录已有 .env。请在单独的新项目目录中初始化。") from None
    except OSError as exc:
        raise SystemExit(f"无法在项目目录创建本地配置（{type(exc).__name__}）。") from None
    print("本地配置已创建。请先设置管理台口令：")
    print("docker compose run --rm --no-deps --build console python /app/scripts/setup_console_owner.py")
    print("然后启动：docker compose up -d --build local-https")
