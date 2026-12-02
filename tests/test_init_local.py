import os
from pathlib import Path
import shutil
import subprocess
import sys


def test_new_local_config_is_private_and_safe_to_retry(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "init_local.py"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts" / script.name, script)
    first = subprocess.run([sys.executable, script], capture_output=True, check=True)
    env_file = tmp_path / ".env"
    data = env_file.read_bytes()
    config = dict(line.split("=", 1) for line in data.decode().splitlines())
    assert config["DB_PASSWORD"] != config["DB_ROOT_PASSWORD"]
    assert len(config["DB_PASSWORD"]) == len(config["DB_ROOT_PASSWORD"]) == 64
    assert config["APP_DRY_RUN"] == "true" and config["COMPOSE_PROJECT_NAME"] == "jx-local"
    assert config["FEISHU_ENABLED"] == config["FEISHU_BOT_ENABLED"] == config["SCHEDULER_ENABLED"] == "false"
    if os.name != "nt":
        assert env_file.stat().st_mode & 0o077 == 0
    second = subprocess.run([sys.executable, script], capture_output=True)
    assert second.returncode and env_file.read_bytes() == data
    for key in ("DB_PASSWORD", "DB_ROOT_PASSWORD"):
        assert config[key].encode() not in first.stdout + first.stderr + second.stdout + second.stderr
    assert not list(tmp_path.glob(".jx-local-*"))
