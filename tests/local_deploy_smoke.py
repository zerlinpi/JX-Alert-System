"""Exercise the documented localhost deployment on the CI runner's disposable Compose project."""
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener

ORIGIN = "https://localhost:8443"


def compose(*args, **options):
    return subprocess.run(["docker", "compose", "-p", "jx-local-ci", *args], check=True, text=True, **options)


def wait_for_login():
    # Caddy can still be issuing the localhost certificate when Compose reports the service running.
    for _ in range(30):
        try:
            cert = compose("exec", "-T", "local-https", "cat", "/data/caddy/pki/authorities/local/root.crt",
                           capture_output=True).stdout
            trust = ssl.create_default_context(cadata=cert)
            client = build_opener(ProxyHandler({}), HTTPSHandler(context=trust), HTTPCookieProcessor(CookieJar()))
            with client.open(ORIGIN + "/console/login", timeout=4) as response:
                page = response.read().decode()
            return client, re.search(r'name="csrf" value="([^"]+)"', page)[1]
        except (OSError, subprocess.CalledProcessError):
            time.sleep(1)
    raise RuntimeError("Trusted localhost login page did not become ready")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or not Path.cwd().is_relative_to(os.environ["RUNNER_TEMP"]):
        raise SystemExit("Run in the disposable GitHub Actions job.")
    password = secrets.token_urlsafe(32)
    compose("run", "--rm", "--no-deps", "--build", "-T", "console", "python", "/app/scripts/setup_console_owner.py",
            input=f"{password}\n{password}\n")
    compose("up", "-d", "--build", "--wait", "--wait-timeout", "180", "local-https")
    expected = {"app", "db", "console", "local-https"}
    assert set(compose("ps", "--status", "running", "--services", capture_output=True).stdout.split()) == expected
    published = []
    for service in sorted(expected):
        container = compose("ps", "-q", service, capture_output=True).stdout.strip()
        ports = subprocess.check_output(["docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}",
                                         container], text=True)
        for target, bindings in (json.loads(ports) or {}).items():
            published.extend((service, target, addr["HostIp"], addr["HostPort"]) for addr in bindings or [])
    assert published == [("console", "8443/tcp", "127.0.0.1", "8443")]

    client, csrf = wait_for_login()
    overview = ORIGIN + "/console/api/overview"
    try:
        client.open(overview, timeout=5).close()
    except HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError("The console accepted an anonymous API request")
    form = urlencode({"csrf": csrf, "password": password}).encode()
    with client.open(Request(ORIGIN + "/console/login", data=form, headers={"Origin": ORIGIN}), timeout=5) as home:
        assert home.url == ORIGIN + "/console/"
    with client.open(overview, timeout=10) as response:
        data = json.load(response)
        assert data["feishu"]["dry_run"] and not data["feishu"]["delivery_enabled"]
        assert not data["feishu"]["bot_enabled"] and not data["feishu"]["scheduler_enabled"]

    fixture = "from jx_alert.storage.db import SessionLocal; from jx_alert.storage.models import SyncJob; "
    compose("exec", "-T", "app", "python", "-c",
            fixture + "db=SessionLocal(); db.add(SyncJob(job_type='local_ci_persistence', status='OK')); db.commit()")
    compose("down", "--timeout", "10")
    compose("up", "-d", "--wait", "--wait-timeout", "180", "local-https")
    wait_for_login()
    # Reuse the original client's trust root and logged-in session after all containers are replaced.
    with client.open(overview, timeout=10) as response:
        assert "csrf" in json.load(response)
    compose("exec", "-T", "app", "python", "-c",
            fixture + "db=SessionLocal(); assert db.query(SyncJob).filter_by(job_type='local_ci_persistence').count()==1")
    print("Local HTTPS, owner login, delivery settings, session and database persistence verified.")


if __name__ == "__main__":
    main()
