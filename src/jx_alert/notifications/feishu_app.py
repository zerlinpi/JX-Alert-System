"""One enterprise app bot for group mentions and individual manager messages.

The durable outbox holds ambiguous submissions. A UUID is not a durable receipt.

Official contracts:
https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal
https://open.feishu.cn/document/server-docs/im-v1/message/create
https://open.feishu.cn/document/server-docs/im-v1/message-content-description/create_json
https://open.feishu.cn/document/server-docs/im-v1/file/create
"""
import hashlib
import html
import json
from pathlib import Path
import re
import threading
import time

import httpx

from jx_alert.notifications.receipt import strict_response_json, unique_json_fields


class FeishuAppError(RuntimeError):
    """A sanitized failure that can safely be stored in notification logs."""


class FeishuTokenRefused(FeishuAppError):
    """A valid authentication rejection for this POST, not a receipt."""


class FeishuRejected(FeishuAppError):
    """Feishu answered this request with an error code (HTTP 2xx or 4xx): nothing was created.

    https://open.feishu.cn/document/server-docs/im-v1/message/create (错误码)
    """

    def __init__(self, message, code, *, subcode=None):
        super().__init__(message)
        self.code = code
        self.subcode = subcode


def _card_subcode(data):
    """Extract Feishu's documented nested card code without retaining error text."""
    if data["code"] != 230099 or not isinstance(message := data.get("msg"), str):
        return None
    found = re.search(r"\bext=ErrCode:\s*([1-9][0-9]{3,7})\s*;", message[:512])
    return int(found[1]) if found else None


class FeishuUploadRejected(FeishuRejected):
    """Feishu refused to store a file before any message was sent (e.g. a missing upload scope).

    https://open.feishu.cn/document/server-docs/im-v1/file/create (错误码)
    """


class FeishuAppClient:
    """Send as one app identity; cache its tenant token only in server memory."""

    _TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"
    _MESSAGE_PATH = "/open-apis/im/v1/messages"
    _FILE_PATH = "/open-apis/im/v1/files"
    _EXPIRED_TOKEN_CODE = 99991663
    MAX_FILE_BYTES = 30 * 1024 * 1024

    def __init__(self, app_id: str, app_secret: str, timeout: int = 20,
                 base_url: str = "https://open.feishu.cn"):
        if not isinstance(app_id, str) or not app_id.strip():
            raise ValueError("FEISHU_APP_ID is required for app bot delivery")
        if not isinstance(app_secret, str) or not app_secret.strip():
            raise ValueError("FEISHU_APP_SECRET is required for app bot delivery")
        if base_url.rstrip("/") not in {
            "https://open.feishu.cn", "https://open.larksuite.com"
        }:
            raise ValueError("Feishu app base URL must be an official Feishu/Lark HTTPS origin")
        if timeout <= 0:
            raise ValueError("Feishu app timeout must be positive")
        self._app_id = app_id.strip()
        self._app_secret = app_secret
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()

    @property
    def application_identity(self):
        """Non-secret fingerprint of the app to which this token client is bound."""
        return hashlib.sha256(self._app_id.encode("utf-8")).hexdigest()

    @classmethod
    def configured_app_identity(cls, settings):
        """Fingerprint currently configured credentials, without requesting a token."""
        return cls._from_configured_credentials(settings).application_identity

    @classmethod
    def configured_app_id(cls, settings):
        """The configured public App ID (``cli_…``, not a secret), without requesting a token."""
        return cls._from_configured_credentials(settings)._app_id

    @classmethod
    def from_settings(cls, settings):
        return cls._from_configured_credentials(settings)

    @classmethod
    def _from_configured_credentials(cls, settings):
        """Use configured credentials or a private, unlogged credential file."""
        app_id = getattr(settings, "feishu_app_id", "")
        secret = getattr(settings, "feishu_app_secret", "")
        secret = secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret
        if not app_id or not secret:
            path = getattr(settings, "feishu_app_credentials_file", "")
            if path:
                try:
                    credentials = json.loads(Path(path).read_text(encoding="utf-8"),
                                             object_pairs_hook=unique_json_fields)
                except FileNotFoundError:
                    credentials = {}
                except (OSError, ValueError):
                    raise FeishuAppError("Feishu app credentials file cannot be read") from None
                if not isinstance(credentials, dict):
                    raise FeishuAppError("Feishu app credentials file must contain an object")
                # Never combine an app ID from one application with another's secret.
                if app_id and credentials.get("app_id") not in (None, app_id):
                    raise FeishuAppError("Feishu app credentials contain conflicting app IDs")
                if secret and secret != credentials.get("app_secret"):
                    raise FeishuAppError("Feishu app credentials contain conflicting secrets")
                app_id = app_id or credentials.get("app_id", "")
                secret = secret or credentials.get("app_secret", "")
        return cls(app_id=app_id, app_secret=secret, timeout=settings.feishu_timeout)

    def _post_json(self, path: str, payload: dict, *, token: str | None = None,
                   params: dict | None = None) -> dict:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
                response = client.post(
                    self.base_url + path, headers=headers, params=params, json=payload,
                )
        except httpx.HTTPError as exc:
            # Do not propagate response bodies, request headers, URLs or causes.
            raise FeishuAppError(
                f"Feishu app HTTP request failed: {type(exc).__name__}"
            ) from None
        try:
            data = strict_response_json(response)
        except ValueError:
            raise FeishuAppError("Feishu app returned invalid JSON") from None
        if not isinstance(data, dict):
            raise FeishuAppError("Feishu app returned an unexpected response")
        code = data.get("code")
        if not isinstance(code, int) or isinstance(code, bool):
            raise FeishuAppError("Feishu app response did not contain a valid status code")
        if not 200 <= response.status_code < 300:
            # An expired token can be reported with a non-2xx HTTP status.
            message_path = path == self._MESSAGE_PATH or re.fullmatch(
                re.escape(self._MESSAGE_PATH) + r"/om_[A-Za-z0-9_-]+/(?:reply|reactions)", path)
            if not (message_path and response.status_code in (400, 401) and code == self._EXPIRED_TOKEN_CODE):
                message = f"Feishu app HTTP request rejected: HTTP {response.status_code}, code={code}"
                # A 4xx answer with an error code is a definite refusal; a 5xx answer may not be.
                if 400 <= response.status_code < 500 and code != 0:
                    raise FeishuRejected(message, code, subcode=_card_subcode(data))
                raise FeishuAppError(message)
        return data

    def _get_token(self, *, rejected_token: str | None = None) -> str:
        with self._token_lock:
            now = time.monotonic()
            if (
                self._token and now < self._token_expires_at
                and self._token != rejected_token
            ):
                return self._token
            self._token = None
            self._token_expires_at = 0.0
            data = self._post_json(self._TOKEN_PATH, {
                "app_id": self._app_id, "app_secret": self._app_secret,
            })
            if data["code"] != 0:
                raise FeishuAppError(f"Feishu app token request rejected: code={data['code']}")
            token, expires_in = data.get("tenant_access_token"), data.get("expire")
            if (
                not isinstance(token, str) or not token.strip()
                or not isinstance(expires_in, int) or isinstance(expires_in, bool)
                or expires_in <= 0
            ):
                raise FeishuAppError("Feishu app returned an invalid token response")
            # Use the server's actual lifetime and leave a refresh margin, also
            # for unusually short-lived tokens. Never hardcode a two-hour TTL.
            refresh_margin = min(60.0, expires_in * 0.1)
            self._token = token
            self._token_expires_at = now + expires_in - refresh_margin
            return token

    def send_text(self, text: str, *, receive_id: str,
                  receive_id_type: str = "chat_id",
                  open_ids: list[str] | None = None,
                  idempotency_key: str, before_submit=None) -> dict:
        """Send text and return ``{"message_id": ...}`` on confirmed success.

        The key must identify one delivery to one recipient. Retries must reuse
        it; separate group and individual deliveries must use distinct keys.
        Only mapped Open IDs can create mentions. Data cannot inject @all tags.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Feishu message text cannot be empty")
        if receive_id_type not in {"chat_id", "open_id"}:
            raise ValueError("Feishu receive_id_type must be chat_id or open_id")
        prefix = "oc_" if receive_id_type == "chat_id" else "ou_"
        if not isinstance(receive_id, str) or not re.fullmatch(
            re.escape(prefix) + r"[A-Za-z0-9_-]+", receive_id,
        ):
            raise ValueError("Feishu message recipient has an invalid ID")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("Feishu message idempotency_key is required")
        if open_ids is not None and (
            not isinstance(open_ids, list) or not all(
                isinstance(uid, str) and re.fullmatch(r"ou_[A-Za-z0-9_-]+", uid)
                for uid in open_ids
            )
        ):
            raise ValueError("Feishu mentions must contain valid Open IDs")
        mentions = "".join(
            f'<at user_id="{uid}">提醒</at> '
            for uid in dict.fromkeys(open_ids or [])
        )
        content = {"text": mentions + html.escape(text, quote=False)}
        payload = {
            "receive_id": receive_id,
            "msg_type": "text",
            "content": json.dumps(content, ensure_ascii=False),
            "uuid": hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:40],
        }
        return self._send_message_payload(payload, receive_id_type, before_submit=before_submit)

    def send_card(self, card: dict, *, receive_id: str, receive_id_type: str = "chat_id",
                  open_ids: list[str] | None = None, mention_labels: dict | None = None,
                  idempotency_key: str, before_submit=None) -> dict:
        """Deliver a native table card with only explicitly mapped mentions (labelled with their stores)."""
        from jx_alert.notifications.cards import with_mentions
        if receive_id_type not in {"chat_id", "open_id"}:
            raise ValueError("Feishu message receive_id_type is invalid")
        prefix = "oc_" if receive_id_type == "chat_id" else "ou_"
        if not isinstance(receive_id, str) or not re.fullmatch(prefix + r"[A-Za-z0-9_-]+", receive_id):
            raise ValueError("Feishu message recipient has an invalid ID")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("Feishu message idempotency_key is required")
        payload = {
            "receive_id": receive_id, "msg_type": "interactive",
            "content": json.dumps(with_mentions(card, open_ids or [], mention_labels), ensure_ascii=False),
            "uuid": hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:40],
        }
        return self._send_message_payload(payload, receive_id_type, before_submit=before_submit)

    def reply_card(self, message_id: str, card: dict, *, idempotency_key: str,
                   reply_in_thread: bool = True, before_submit=None) -> dict:
        """Reply to the original question, keeping private replies in the main chat."""
        from jx_alert.notifications.cards import with_mentions
        if not isinstance(message_id, str) or not re.fullmatch(r"om_[A-Za-z0-9_-]+", message_id):
            raise ValueError("Feishu reply requires a valid original message ID")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("Feishu reply requires an idempotency key")
        if type(reply_in_thread) is not bool:
            raise ValueError("Feishu reply_in_thread must be a boolean")
        payload = {"msg_type": "interactive", "content": json.dumps(with_mentions(card, []), ensure_ascii=False),
                   "uuid": hashlib.sha256(idempotency_key.encode()).hexdigest()[:40],
                   "reply_in_thread": reply_in_thread}
        return self._send_message_payload(payload, None, path=f"{self._MESSAGE_PATH}/{message_id}/reply",
                                          before_submit=before_submit)

    def upload_file(self, data: bytes, file_name: str, file_type: str = "xls") -> str:
        """Store a file with Feishu and return its file_key; uploading sends nothing to anyone.

        https://open.feishu.cn/document/server-docs/im-v1/file/create (im:resource or im:resource:upload)
        """
        if not isinstance(data, bytes) or not 0 < len(data) <= self.MAX_FILE_BYTES:
            raise ValueError("Feishu files must be 1 byte to 30 MB")
        if not isinstance(file_name, str) or not re.fullmatch(r"[^/\\\x00-\x1f]{1,200}", file_name):
            raise ValueError("Feishu file name is invalid")
        if file_type not in {"xls", "pdf", "doc", "ppt", "stream"}:
            raise ValueError("Feishu file type is invalid")
        token = self._get_token()
        for attempt in range(2):
            try:
                with httpx.Client(timeout=max(self.timeout, 60), follow_redirects=False) as client:
                    response = client.post(self.base_url + self._FILE_PATH, headers={"Authorization": f"Bearer {token}"},
                                           data={"file_type": file_type, "file_name": file_name},
                                           files={"file": (file_name, data, "application/octet-stream")})
            except httpx.HTTPError as exc:
                raise FeishuAppError(f"Feishu file upload failed: {type(exc).__name__}") from None
            try:
                body = strict_response_json(response)
            except ValueError:
                raise FeishuAppError("Feishu file upload returned invalid JSON") from None
            code = body.get("code") if isinstance(body, dict) else None
            if not isinstance(code, int) or isinstance(code, bool):
                raise FeishuAppError("Feishu file upload response did not contain a valid status code")
            if code == self._EXPIRED_TOKEN_CODE and attempt == 0:
                token = self._get_token(rejected_token=token)
                continue
            if code != 0:
                if response.status_code < 500:
                    raise FeishuUploadRejected(f"Feishu file upload rejected: code={code}", code)
                raise FeishuAppError(f"Feishu file upload failed: HTTP {response.status_code}, code={code}")
            result = body.get("data")
            key = result.get("file_key") if isinstance(result, dict) else None
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", key):
                raise FeishuAppError("Feishu file upload response did not contain a file_key")
            return key
        raise FeishuAppError("Feishu file could not be uploaded")

    def send_file(self, data: bytes, file_name: str, *, receive_id: str, receive_id_type: str = "chat_id",
                  idempotency_key: str, before_submit=None) -> dict:
        """Upload the file, then send it as one file message (msg_type=file); no mentions, no text."""
        if receive_id_type not in {"chat_id", "open_id"}:
            raise ValueError("Feishu message receive_id_type is invalid")
        prefix = "oc_" if receive_id_type == "chat_id" else "ou_"
        if not isinstance(receive_id, str) or not re.fullmatch(prefix + r"[A-Za-z0-9_-]+", receive_id):
            raise ValueError("Feishu message recipient has an invalid ID")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("Feishu message idempotency_key is required")
        file_key = self.upload_file(data, file_name)
        payload = {"receive_id": receive_id, "msg_type": "file",
                   "content": json.dumps({"file_key": file_key}, ensure_ascii=False),
                   "uuid": hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:40]}
        return self._send_message_payload(payload, receive_id_type, before_submit=before_submit)

    def add_reaction(self, message_id: str, emoji_type: str = "OK") -> str:
        """Put one emoji reaction on a message and return its reaction_id.

        https://open.feishu.cn/document/server-docs/im-v1/message-reaction/create
        A reaction is not a message: it mentions no one and carries no content.
        """
        if not isinstance(message_id, str) or not re.fullmatch(r"om_[A-Za-z0-9_-]{1,197}", message_id):
            raise ValueError("Feishu reaction requires a valid original message ID")
        if not isinstance(emoji_type, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,40}", emoji_type):
            raise ValueError("Feishu reaction requires a valid emoji type")
        path = f"{self._MESSAGE_PATH}/{message_id}/reactions"
        token = self._get_token()
        for attempt in range(2):
            data = self._post_json(path, {"reaction_type": {"emoji_type": emoji_type}}, token=token)
            if data["code"] == self._EXPIRED_TOKEN_CODE and attempt == 0:
                token = self._get_token(rejected_token=token)
                continue
            if data["code"] != 0:
                raise FeishuRejected(f"Feishu reaction rejected: code={data['code']}", data["code"])
            result = data.get("data")
            reaction = result.get("reaction_id") if isinstance(result, dict) else None
            if not isinstance(reaction, str) or not reaction.strip():
                raise FeishuAppError("Feishu reaction response did not contain a reaction_id")
            return reaction
        raise FeishuAppError("Feishu reaction could not be added")

    def _send_message_payload(self, payload, receive_id_type, *, path=None, before_submit=None):
        # Bound operational alerts conservatively, including JSON escaping.
        if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 20 * 1024:
            raise ValueError("Feishu app text message exceeds the 20 KB application limit")
        token = self._get_token()
        if before_submit is not None:
            # The exact final content includes rendered mentions, UUID and thread setting.
            # Never pass the bearer token, headers or app secret to the outbox.
            before_submit({
                "operation": "reply" if path else "create",
                "body_sha256": hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                    sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                "provider_uuid": payload["uuid"],
                "app_identity_sha256": self.application_identity,
            })
        for attempt in range(2):
            data = self._post_json(
                path or self._MESSAGE_PATH, payload, token=token,
                params={"receive_id_type": receive_id_type} if receive_id_type else None,
            )
            if data["code"] == self._EXPIRED_TOKEN_CODE and before_submit is not None:
                # One durable intent authorizes one POST. Do not silently issue
                # another after refreshing credentials outside the outbox fence.
                with self._token_lock:
                    if self._token == token:
                        self._token_expires_at = 0.0
                raise FeishuTokenRefused(f"Feishu app token rejected: code={data['code']}")
            if data["code"] == self._EXPIRED_TOKEN_CODE and attempt == 0:
                token = self._get_token(rejected_token=token)
                continue
            if data["code"] != 0:
                raise FeishuRejected(f"Feishu app message rejected: code={data['code']}", data["code"],
                                     subcode=_card_subcode(data))
            result = data.get("data")
            message_id = result.get("message_id") if isinstance(result, dict) else None
            if not isinstance(message_id, str) or not re.fullmatch(r"om_[A-Za-z0-9_-]{1,197}", message_id):
                raise FeishuAppError("Feishu app success response did not contain a message_id")
            return {"message_id": message_id}
        raise FeishuAppError("Feishu app message could not be sent")
