"""Durable Feishu messages answered by DeepSeek: free conversation plus SparkX read tools.

The event callback only persists the validated envelope (SyncJob
"feishu_question"); a separate worker thread answers it and replies to the
original message through the outbox. No model or SparkX request runs inside
the event callback. Answered turns keep their text so follow-ups have context.

Ad changes: with the 「广告写入」 switch on, an authorized sender may modify ads
within the granted stores. The worker, never the model, decides the turn:
"plan" (writes blocked; the answer lists the change and asks for 「确认执行」) or
"execute" (the requester's message is exactly 「确认执行」 and their previous turn
in this conversation was such a plan, at most CONFIRM_WINDOW old). An execute
turn never runs twice: a retried one only says that changes may have been made.
Every write attempt is kept as a SyncJob "sparkx_write" row without the
confirmToken.
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import time

from sqlalchemy import func, select

from jx_alert.notifications.cards import simple_card
from jx_alert.notifications.outbox import QUESTION_REPLY_PREFIX, enqueue_notification
from jx_alert.notifications.routing import OPEN_ID, load_routing, report_group_delivery
from jx_alert.sparkx import write_access, write_mode
from jx_alert.storage.job_lock import JobAlreadyRunning, database_job_lock
from jx_alert.storage.models import SyncJob

_LOG = logging.getLogger("jx_alert.bot")
JOB = "feishu_question"
TITLE = "JX 广告助手"
# Owner (Nov 2026): an 「OK」 reaction on the question shows that the assistant is answering it.
ACK_EMOJI = "OK"
ACK_TIMEOUT = 5
# Follow-up questions see the recent turns of the same conversation (p2p chat, or one person in the group).
HISTORY_TURNS = 6
HISTORY_WINDOW = timedelta(minutes=60)
MAX_ANSWER_MEMORY = 4000
WRITE_JOB = "sparkx_write"
# A 「确认执行」 answers the plan of the requester's previous turn, given at most this long ago.
CONFIRM_WINDOW = timedelta(minutes=30)
MAX_WRITE_REQUEST = 20000
MAX_WRITE_RESULT = 4000
INTERRUPTED_WRITE = ("上次执行在完成前中断，部分修改可能已经提交。请先让我查一下当前状态，"
                     "确认后再重新发起修改。")
UNSURE_WRITE = "这次执行没有完成，部分修改可能已经提交。请先让我查一下当前状态，确认后再重新发起修改。"


def _utcnow():
    return datetime.now(timezone.utc)


def _route(settings):
    return report_group_delivery(settings, load_routing(settings.feishu_routing_file), role="group_question")


def _explicit_readers(settings, routing):
    """Leads, group administrators and mapped operators may ask privately."""
    from jx_alert.reports.recipients import ad_leads, company_leads
    from jx_alert.sparkx import stores as directory_module

    readers = {person["open_id"] for person in (*company_leads(settings, routing), *ad_leads(routing))}
    group = (routing.get("groups") or {}).get(getattr(settings, "feishu_daily_report_chat_id", ""), {})
    readers.update(uid for uid in group.get("admin_open_ids", []) if isinstance(uid, str))
    try:
        directory = directory_module.load(settings)
    except directory_module.StoreDirectoryError:
        directory = {"profiles": {}}
    for entry in directory["profiles"].values():
        readers.update(row["open_id"] for row in entry["operators"])
    return readers


def validate_question_delivery(settings, delivery):
    """Fail closed on removed access; Feishu lookup failures propagate for a later retry."""
    if (not getattr(settings, "feishu_bot_enabled", False) or not settings.delivery_enabled()
            or not isinstance(delivery, dict) or delivery.get("receive_id_type") != "chat_id"):
        return False
    routing = load_routing(settings.feishu_routing_file)
    current = report_group_delivery(settings, routing, role="group_question")
    if delivery.get("role") == "group_question":
        return (delivery.get("receive_id") == current["receive_id"]
                and delivery.get("routing_alias", current.get("routing_alias")) == current.get("routing_alias")
                and delivery.get("routing_changed_at") == current.get("routing_changed_at"))
    if delivery.get("role") != "private_question":
        return False
    chat, sender = delivery.get("receive_id"), delivery.get("sender_open_id")
    if (not isinstance(chat, str) or not re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat)
            or any(isinstance(group, dict) and group.get("chat_id") == chat
                   for group in routing.get("groups", {}).values())
            or not isinstance(sender, str) or not OPEN_ID.fullmatch(sender)
            or sender == getattr(settings, "feishu_bot_open_id", "")):
        return False
    if sender in _explicit_readers(settings, routing):
        return True
    from jx_alert.admin_feishu import members
    return sender in members(settings, current["receive_id"])


def _question_delivery(settings, meta):
    if meta.get("chat_type") == "p2p":
        return {"role": "private_question", "receive_id_type": "chat_id", "open_ids": [],
                "receive_id": meta["chat_id"], "sender_open_id": meta["sender_id"],
                "reply_to_message_id": meta["message_id"]}
    saved = meta.get("question_route")
    if not isinstance(saved, dict):
        saved = {**_route(settings), "routing_changed_at": None}
    return {**saved, "role": "group_question", "receive_id": meta["chat_id"],
            "reply_to_message_id": meta["message_id"]}


class QuestionAccessChanged(ValueError):
    """An earlier authorized conversation no longer permits this reply."""


def _reply(db, settings, meta, cards):
    delivery = _question_delivery(settings, meta)
    if not validate_question_delivery(settings, delivery):
        raise QuestionAccessChanged("Original question is outside the current allowed conversation")
    ids = []
    for index, value in enumerate(cards):
        row = enqueue_notification(db, idempotency_key=f"{QUESTION_REPLY_PREFIX}{meta['message_id']}:{index}",
                                   text=value["header"]["title"]["content"], delivery=delivery, card=value)
        ids.append(row.id)
    return ids


def enqueue_group_question(db, settings, event_dict):
    """Persist only validated envelopes; authorize private readers in the worker."""
    if not getattr(settings, "feishu_bot_enabled", False) or not settings.delivery_enabled():
        return {"status": "DISABLED"}
    if not isinstance(event_dict, dict) or event_dict.get("schema") != "2.0":
        return {"status": "IGNORED"}
    header, event = event_dict.get("header", {}), event_dict.get("event", {})
    if not isinstance(header, dict) or not isinstance(event, dict):
        return {"status": "IGNORED"}
    sender, message = event.get("sender", {}), event.get("message", {})
    tenant = getattr(settings, "feishu_bot_tenant_key", "")
    if (header.get("event_type") != "im.message.receive_v1" or header.get("app_id") != settings.feishu_app_id
            or (tenant and header.get("tenant_key") != tenant)
            or not isinstance(sender, dict) or not isinstance(message, dict)
            or sender.get("sender_type") != "user" or message.get("chat_type") not in {"group", "p2p"}
            or message.get("message_type") != "text"):
        return {"status": "IGNORED"}
    kind, chat = message["chat_type"], message.get("chat_id")
    intake_route = _route(settings)
    current_chat = intake_route["receive_id"]
    if (not isinstance(chat, str) or not re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat)
            or (kind == "group" and chat != current_chat) or (kind == "p2p" and chat == current_chat)):
        return {"status": "IGNORED"}
    mentions = message.get("mentions") or []
    own_id = getattr(settings, "feishu_bot_open_id", "")
    if not own_id or not isinstance(mentions, list) or (kind == "group" and not any(
            isinstance(m, dict) and isinstance(m.get("id"), dict) and m["id"].get("open_id") == own_id
            for m in mentions)):
        return {"status": "IGNORED"}
    message_id = message.get("message_id")
    sender_id = sender.get("sender_id", {}).get("open_id") if isinstance(sender.get("sender_id"), dict) else None
    if not isinstance(message_id, str) or not re.fullmatch(r"om_[A-Za-z0-9_-]+", message_id):
        return {"status": "IGNORED"}
    if not isinstance(sender_id, str) or not OPEN_ID.fullmatch(sender_id) or sender_id == own_id:
        return {"status": "IGNORED"}
    try:
        content = json.loads(message.get("content", ""))
        question = content.get("text", "") if isinstance(content, dict) else None
    except (TypeError, ValueError):
        return {"status": "IGNORED"}
    if not isinstance(question, str):
        return {"status": "IGNORED"}
    for mention in mentions:
        if isinstance(mention, dict) and isinstance(mention.get("key"), str):
            question = question.replace(mention["key"], "")
    question = question.strip()
    if not question or len(question) > 1200:
        return {"status": "IGNORED"}
    clock = _utcnow().replace(tzinfo=None)
    with database_job_lock(db.get_bind(), "feishu_question_ingest"):
        existing = db.scalar(select(SyncJob).where(SyncJob.job_type == JOB,
                                                   SyncJob.metadata_json["message_id"].as_string() == message_id))
        if existing:
            return {"status": "REUSED", "job_id": existing.id}
        pending = db.scalar(select(func.count(SyncJob.id)).where(SyncJob.job_type == JOB,
                                                                 SyncJob.status.in_(["PENDING", "RUNNING"])))
        recent = db.scalar(select(func.count(SyncJob.id)).where(
            SyncJob.job_type == JOB, SyncJob.started_at >= clock - timedelta(minutes=1),
            SyncJob.metadata_json["sender_id"].as_string() == sender_id))
        busy = pending >= getattr(settings, "feishu_bot_max_pending", 50) or recent >= 3
        meta = {"message_id": message_id, "sender_id": sender_id, "chat_id": chat, "chat_type": kind,
                "question": question, "attempts": 0}
        if kind == "group":
            meta["question_route"] = intake_route
        job = SyncJob(job_type=JOB, status="SUCCEEDED" if busy else "PENDING", started_at=clock, metadata_json=meta)
        db.add(job)
        db.flush()
        if busy:
            # No roster API call or data disclosure from the SDK callback; private excess stays silent.
            ids = _reply(db, settings, meta, [simple_card("提问较多", "请稍后重试。")]) if kind == "group" else []
            job.metadata_json = {**meta, "outbox_ids": ids}
            job.finished_at = clock
        db.commit()  # Publish deduplication while the ingestion lock is held.
        return {"status": "BUSY" if busy else "QUEUED", "job_id": job.id}


# ---------------------------------------------------------------- answer rendering

def answer_cards(title, answer):
    """DeepSeek's Markdown answer as at most three reply cards (tables stay tables), with no source footer."""
    from jx_alert.reports.cards import report_cards

    return report_cards(title, answer, reserve=0, max_cards=3)


def _conversation(meta):
    """Turns of one private chat, or of one person inside the group, belong together."""
    return (meta.get("chat_id"), None if meta.get("chat_type") == "p2p" else meta.get("sender_id"))


def history(db, meta, job_id, now):
    """Recent answered turns of the same conversation, oldest first (no other person's turns)."""
    since = now.replace(tzinfo=None) - HISTORY_WINDOW
    rows = db.scalars(select(SyncJob).where(
        SyncJob.job_type == JOB, SyncJob.status == "SUCCEEDED", SyncJob.id < job_id, SyncJob.started_at >= since,
        SyncJob.metadata_json["chat_id"].as_string() == meta.get("chat_id"))
        .order_by(SyncJob.id.desc()).limit(40)).all()
    turns = []
    for row in rows:
        item = row.metadata_json or {}
        if _conversation(item) == _conversation(meta) and isinstance(item.get("answer_text"), str):
            turns.append({"question": str(item.get("question") or ""), "answer": item["answer_text"]})
        if len(turns) >= HISTORY_TURNS:
            break
    return list(reversed(turns))


# ---------------------------------------------------------------- write mode

def previous_turn(db, meta, job_id):
    """The latest earlier question of the same conversation, whatever became of it, or None."""
    rows = db.scalars(select(SyncJob).where(
        SyncJob.job_type == JOB, SyncJob.id < job_id,
        SyncJob.metadata_json["chat_id"].as_string() == meta.get("chat_id"))
        .order_by(SyncJob.id.desc()).limit(40)).all()
    return next((row for row in rows if _conversation(row.metadata_json or {}) == _conversation(meta)), None)


def write_turn(settings, db, meta, job_id, now, roster):
    """Bind a confirmation to the same sender, conversation and permission revision."""
    try:
        state = write_mode.load(settings)
        if not state["enabled"]:
            return None, None
        access = write_access.resolve(settings, meta.get("sender_id"), roster, state)
    except (OSError, RuntimeError, ValueError):
        return "denied", None
    if access is None:
        return "denied", None
    if not write_mode.confirms(meta.get("question")):
        return "plan", access
    last = previous_turn(db, meta, job_id)
    item = (last.metadata_json or {}) if last is not None else {}
    if (last is not None and last.status == "SUCCEEDED" and item.get("write_plan") is True
            and item.get("write_revision") == access.revision
            and item.get("write_profiles") == (sorted(access.profiles) if access.profiles is not None else None)
            and item.get("sender_id") == meta.get("sender_id") and last.finished_at is not None
            and timedelta(0) <= now.replace(tzinfo=None) - last.finished_at <= CONFIRM_WINDOW):
        return "execute", access
    return "plan", access


def write_recorder(session_factory, meta, job_id):
    """``record(attempt, tool, request, status, result)`` for agent.WriteGate: one row per attempt,
    committed at once. RUNNING (submitted, outcome unknown) becomes PREVIEW, EXECUTED or FAILED;
    a blocked call is BLOCKED. Requests and results arrive without the confirmToken."""
    rows = {}

    def record(attempt, tool, request, status, result):
        body = json.dumps(request, ensure_ascii=False, default=str)
        clock = _utcnow().replace(tzinfo=None)
        with session_factory() as db:
            row = db.get(SyncJob, rows[attempt]) if attempt in rows else None
            if row is None:
                row = SyncJob(job_type=WRITE_JOB, started_at=clock)
                db.add(row)
            row.status, row.finished_at = status, None if status == "RUNNING" else clock
            row.metadata_json = {
                "question_job_id": job_id, "message_id": meta.get("message_id"), "sender_id": meta.get("sender_id"),
                "requester": meta.get("requester"), "chat_type": meta.get("chat_type"), "write_mode":
                meta.get("write_mode"), "attempt": attempt, "tool": tool,
                "request": request if len(body) <= MAX_WRITE_REQUEST else {"truncated": body[:MAX_WRITE_REQUEST]},
                "result": result[:MAX_WRITE_RESULT] if isinstance(result, str) else None}
            db.commit()
            rows[attempt] = row.id

    return record


# ---------------------------------------------------------------- worker

def _reaction_client(settings):
    from jx_alert.notifications.feishu_app import FeishuAppClient

    client = FeishuAppClient.from_settings(settings)
    client.timeout = min(client.timeout, ACK_TIMEOUT)
    return client


def acknowledge(settings, meta):
    """The 「OK」 reaction on a question whose answer is being prepared; at most once per question.

    Best effort: a refused or failed reaction is recorded and never delays or blocks the answer.
    """
    if meta.get("acknowledged"):
        return meta["acknowledged"]
    from jx_alert.notifications.feishu_app import FeishuRejected

    try:
        _reaction_client(settings).add_reaction(meta["message_id"], ACK_EMOJI)
        return "OK"
    except FeishuRejected as exc:
        _LOG.warning("Question reaction refused (code=%s)", exc.code)
        return f"REJECTED:{exc.code}"
    except Exception as exc:  # noqa: BLE001 - never log provider text; the answer goes ahead regardless.
        _LOG.warning("Question reaction failed (%s)", type(exc).__name__)
        return "FAILED"


def _complete(db, settings, job_id, meta, cards, provider):
    job = db.get(SyncJob, job_id)
    try:
        ids = _reply(db, settings, meta, cards)
    except QuestionAccessChanged:
        job.status, job.error_message = "SKIPPED", "会话或读取权限已变更，本次未回复。"
        ids = []
    else:
        job.status = "SUCCEEDED"
    job.finished_at = _utcnow().replace(tzinfo=None)
    job.metadata_json = {**meta, "outbox_ids": ids, "analysis_provider": provider}
    db.commit()
    return {"status": job.status, "job_id": job_id, "outbox_ids": ids}


def _recover_interrupted(db, settings):
    for row in db.scalars(select(SyncJob).where(SyncJob.job_type == JOB, SyncJob.status == "RUNNING")).all():
        meta = row.metadata_json or {}
        if meta.get("attempts", 0) < 2:
            row.status = "PENDING"
        else:
            row.status, row.finished_at = "FAILED", _utcnow().replace(tzinfo=None)


def process_one_question(settings, session_factory, engine, *, answer=None):
    if not getattr(settings, "feishu_bot_enabled", False) or not settings.delivery_enabled():
        return {"status": "DISABLED"}
    from jx_alert.ai.deepseek import DeepSeekError
    from jx_alert.bot_agent import answer_question
    from jx_alert.sparkx.client import SparkXError
    from jx_alert.sparkx.stores import latest_roster

    with database_job_lock(engine, "feishu_question_worker"):
        with session_factory() as db:
            _recover_interrupted(db, settings)
            db.commit()
            job = db.scalar(select(SyncJob).where(SyncJob.job_type == JOB, SyncJob.status == "PENDING")
                            .order_by(SyncJob.id).limit(1))
            if job is None:
                return {"status": "IDLE"}
            now = _utcnow()
            if now.replace(tzinfo=None) - job.started_at > timedelta(minutes=settings.feishu_bot_question_max_age_minutes):
                job.status, job.finished_at = "EXPIRED", now.replace(tzinfo=None)
                db.commit()
                return {"status": "EXPIRED"}
            meta, job_id = dict(job.metadata_json), job.id
            meta["attempts"] = meta.get("attempts", 0) + 1
            job.status, job.metadata_json = "RUNNING", meta
            db.commit()
            if not validate_question_delivery(settings, _question_delivery(settings, meta)):
                job.status, job.finished_at = "SKIPPED", _utcnow().replace(tzinfo=None)
                job.error_message = "会话或读取权限已变更，本次未回复。"
                db.commit()
                return {"status": "SKIPPED", "job_id": job_id}
            # Only a question that will be answered gets the reaction, and only once (also across retries).
            # A new dict: mutating the one attached to the job would hide the change from the session.
            meta = {**meta, "acknowledged": acknowledge(settings, meta)}
            job.metadata_json = meta
            db.commit()
            turns = history(db, meta, job_id, now)
            roster, _ = latest_roster(db)
            # An execute turn never runs twice: some of its changes may already have been made.
            interrupted = meta.get("write_mode") == "execute"
            if not interrupted:
                mode, access = write_turn(settings, db, meta, job_id, now, roster)
                meta = {**meta, "write_mode": mode, "requester": access.name if access else None,
                        "write_revision": access.revision if access else None,
                        "write_profiles": sorted(access.profiles) if access and access.profiles is not None else None}
                job.metadata_json = meta
                db.commit()
        if interrupted:
            meta = {**meta, "answer_text": INTERRUPTED_WRITE, "write_plan": False}
            with session_factory() as db:
                return _complete(db, settings, job_id, meta, [simple_card(TITLE, INTERRUPTED_WRITE)],
                                 "write_interrupted")
        mode = meta["write_mode"]
        record = write_recorder(session_factory, meta, job_id) if mode in {"plan", "execute"} else None
        # After a failed execute turn the reader must know that changes may have been made.
        unsure = "\n\n" + UNSURE_WRITE if mode == "execute" else ""
        try:
            options = {"access": access, "session_factory": session_factory} if access else {}
            result = (answer or answer_question)(settings, meta["question"], history=turns, roster=roster,
                                                 write=mode, record=record, **options)
        except DeepSeekError as exc:
            text, provider = f"暂时无法回答：{exc}{unsure}", "deepseek_unavailable"
            cards = [simple_card(TITLE, text)]
        except SparkXError as exc:
            text, provider = f"暂时查不到广告数据：{exc.message}{unsure}", "sparkx_error"
            cards = [simple_card(TITLE, text)]
        else:
            text, provider = None, result["provider"]
            cards = answer_cards(TITLE, result["answer"])
            meta["sparkx_calls"] = result.get("calls", 0)
            meta["answer_text"] = result["answer"][:MAX_ANSWER_MEMORY]
            # Only a write-mode answer that asks for 「确认执行」 can be confirmed by the next message.
            meta["write_plan"] = (result.get("write") in {"plan", "execute"}
                                  and write_mode.CONFIRM_WORD in result["answer"])
            if mode == "execute":
                meta["writes"] = result.get("writes", 0)
        if text is not None and mode == "execute":
            meta = {**meta, "answer_text": text, "write_plan": False}
        with session_factory() as db:
            return _complete(db, settings, job_id, meta, cards, provider)


def run_question_worker():
    from jx_alert.config import get_settings
    from jx_alert.notifications.worker import process_outbox_batch
    from jx_alert.storage.db import SessionLocal, engine

    while True:
        try:
            result = process_one_question(get_settings(), SessionLocal, engine)
            ids = list(dict.fromkeys(result.get("outbox_ids", [])))
            for offset in range(0, len(ids), 5):
                process_outbox_batch(batch_size=5, outbox_ids=ids[offset:offset + 5], question_replies_only=True)
            # A standalone bot may be the only reply worker; never touch other producers' rows.
            process_outbox_batch(batch_size=5, question_replies_only=True)
        except JobAlreadyRunning:
            pass
        except Exception as exc:  # noqa: BLE001 - keep the worker alive; never log provider text.
            _LOG.error("Question processing failed: %s", type(exc).__name__)
        time.sleep(2)
