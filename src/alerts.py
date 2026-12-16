# src/alerts.py
"""Email alert system via Brevo SMTP.

Credentials come from three environment variables, all supplied as GitHub secrets:

    BREVO_SMTP_LOGIN   SMTP username — the login shown in Brevo under
                       Settings -> SMTP & API -> SMTP, of the form
                       <id>@smtp-brevo.com. NOT the Brevo account email.
    BREVO_SMTP_KEY     SMTP password — an SMTP key from the same page.
                       NOT the account password and NOT a v3 REST API key.
    ALERT_EMAIL        Recipient, and the From address. Brevo will reject a
                       From address that is not a verified sender on the account.

This previously authenticated as the literal username "apikey", which is
SendGrid's convention — Brevo does not accept it and answered every send with
535 5.7.8 Authentication failed, no matter how valid the key was.
"""

import json
import os
import re
import smtplib
from datetime import UTC, datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from src.links import address_line, address_path
from src.utils import (
    DATA_DIR,
    atomic_write_json,
    now_ms,
    read_cursor,
    save_latest,
    write_cursor,
)

SMTP_HOST = "smtp-relay.brevo.com"
SMTP_PORT = 587  # STARTTLS

# Once a send fails (e.g. bad SMTP credentials), it will keep failing for the
# rest of this run. Short-circuit so a batch of alerts doesn't attempt hundreds
# of dead SMTP connections and blow the job timeout / spam the log.
_smtp_disabled_this_run = False


def _record_delivery(subject: str, delivered: bool, reason: str | None = None) -> None:
    """Persist alert delivery health where the operator can actually see it.

    Email cannot report its own failure, and a failed send returns False without
    failing the job — so a dead output channel looks exactly like a quiet week
    from the Actions tab, the data and the dashboard alike.

    That is not hypothetical. On 2026-08-12 an audit found 25 candidates promoted
    to ALERT across the scan history, not one alert cursor ever committed (they
    are written only after a successful send), and the SMTP Delivery Check run
    once — on 2026-07-27 — and failed. Six months of collection and three
    detection vectors feeding an output that went nowhere, with every scan run
    reporting success.

    EACH RUN WRITES ITS OWN SHARD, since 2026-09-12. This used to be a
    read-modify-write on one shared file, which was safe only because every
    committing workflow shared the `data-commit` concurrency group and so never
    overlapped. Once watch.yml got its own group that stopped being true, and
    the push step settles a conflict with `git rebase -X theirs` — which takes
    the pushing run's file WHOLE. Two runs computing counters from the same
    base, one of them winning, erases the other's record:

        run A  base healthy=true -> send FAILS -> writes healthy=false
        run B  base healthy=true -> suppressed -> writes healthy=true
        B pushes second, B wins, A's failure is gone

    which is precisely the outage this file exists to make visible. So the
    durable record is now data/alerts/runs/<run id>.json, which two runs can
    never collide on, and latest.json is a DERIVED cache recomputed from every
    shard on each write. The dashboard and its tests see an unchanged shape; a
    rollup discarded by a rebase now costs nothing, because the shards it was
    built from all survive and the next write rebuilds it.

    Never raises: a diagnostic that can take down the thing it diagnoses is
    worse than no diagnostic.
    """
    try:
        now = datetime.now(UTC).isoformat()
        # An alert no channel was ever going to carry reports nothing about the
        # channels — see _health_bearing. It is still counted and still kept in
        # `recent`, so suppression stays visible; it just leaves every health
        # field describing the last alert that actually had somewhere to go.
        suppressed = not delivered and not _health_bearing(subject)
        status = "delivered" if delivered else ("suppressed" if suppressed else "failed")
        event = {"at": now, "subject": subject, "delivered": delivered,
                 "status": status, "reason": reason}

        _migrate_legacy_record()
        _append_to_shard(event)
        _prune_shards()
        save_latest(str(DATA_DIR / "alerts"), derive_health(load_shard_events()))
    except Exception as e:  # noqa: BLE001 - must never break alerting
        print(f"[alerts] could not record delivery health: {type(e).__name__}: {e}")


# How long a shard is kept, and how many may exist at once. Retention bounds the
# directory; it also bounds `suppressed`, which is a count over the window
# rather than over all time — see derive_health.
SHARD_MAX_AGE_DAYS = 30.0
SHARD_MAX_FILES = 400

# Rows kept in the rollup. Unchanged: the dashboard renders this list.
RECENT_LIMIT = 20


def _shard_dir():
    return DATA_DIR / "alerts" / "runs"


def _run_id() -> str:
    """Identifies the writer. One shard per run is what makes this collide-free.

    GITHUB_RUN_ID in CI; the pid locally, so two local processes still differ.
    """
    raw = os.environ.get("GITHUB_RUN_ID") or f"local-{os.getpid()}"
    return "".join(c if (c.isalnum() or c in "-_") else "-" for c in str(raw))[:64]


def _shard_path():
    """This run's shard. Stable within a run, so repeat sends append to one file."""
    return _shard_dir() / f"{_run_id()}.json"


def _append_to_shard(event: dict) -> None:
    """Add one event to this run's own file. A run owns it, so nothing races us."""
    path = _shard_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    events = []
    if path.exists():
        try:
            with open(path) as f:
                events = (json.load(f) or {}).get("events") or []
        except (OSError, ValueError):
            events = []
    events.append(event)
    atomic_write_json(path, {"run_id": _run_id(), "events": events})


def load_shard_events() -> list[dict]:
    """Every event from every shard. An unreadable shard is skipped, not fatal."""
    out: list[dict] = []
    directory = _shard_dir()
    if not directory.exists():
        return out
    for path in sorted(directory.glob("*.json")):
        try:
            with open(path) as f:
                out.extend((json.load(f) or {}).get("events") or [])
        except (OSError, ValueError):
            continue
    return out


def _migrate_legacy_record() -> None:
    """Carry a pre-shard latest.json into a shard once, so history is not lost.

    Keyed on there being NO shards yet, not on legacy.json being absent. Once
    sharding has started, latest.json is itself derived from the shards, so
    migrating it again would fold every event back in a second time — and
    `legacy.json` may by then have been pruned for age, which would let that
    happen repeatedly.
    """
    directory = _shard_dir()
    if directory.exists() and any(directory.glob("*.json")):
        return
    legacy = directory / "legacy.json"
    path = DATA_DIR / "alerts" / "latest.json"
    if not path.exists():
        return
    try:
        with open(path) as f:
            rows = (json.load(f) or {}).get("recent") or []
    except (OSError, ValueError):
        return
    if not rows:
        return
    legacy.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(legacy, {"run_id": "legacy", "events": rows})


def partition_shards_by_age(items, max_age_days: float,
                            max_files: int | None = None):
    """(name, age_days) pairs -> (kept, dropped). Youngest survive. Pure."""
    ordered = sorted(items, key=lambda it: it[1])
    kept = [it for it in ordered if it[1] <= max_age_days]
    if max_files is not None and len(kept) > max_files:
        kept = kept[:max_files]
    keep_names = {name for name, _age in kept}
    return kept, [it for it in ordered if it[0] not in keep_names]


def _prune_shards() -> None:
    """Bound the directory. Deleting a file never conflicts with another run."""
    directory = _shard_dir()
    if not directory.exists():
        return
    now = datetime.now(UTC).timestamp()
    items = []
    for path in directory.glob("*.json"):
        # `legacy.json` holds the pre-shard history and has no run to rewrite
        # it, so it ages out on mtime like any other shard.
        try:
            items.append((path.name, (now - path.stat().st_mtime) / 86400.0))
        except OSError:
            continue
    _kept, dropped = partition_shards_by_age(items, SHARD_MAX_AGE_DAYS,
                                             SHARD_MAX_FILES)
    for name, _age in dropped:
        try:
            (directory / name).unlink()
        except OSError:
            continue


def _event_sort_key(event: dict):
    try:
        return datetime.fromisoformat(str(event.get("at")))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)


def derive_health(events: list[dict]) -> dict:
    """The rollup, computed from scratch. Pure, so it cannot drift.

    Every field is a function of the events, which is the property that makes a
    lost rollup harmless: recomputing from the surviving shards gives the same
    answer. An event whose `status` is "suppressed" is counted and kept but
    never touches a health field — that is policy withholding an alert, not a
    channel failing. Note that a DELIVERED info is not suppressed and does
    count as a success, which is the behaviour the previous implementation had.

    `suppressed` counts the retention window rather than all time, because the
    shards are the only record and they are pruned at 30 days.
    """
    ordered = sorted(events or [], key=_event_sort_key)
    state = {
        "updated_at": datetime.now(UTC).isoformat(),
        "healthy": True,
        "consecutive_failures": 0,
        "undelivered": 0,
        "suppressed": 0,
        "last_success_at": None,
        "last_failure_at": None,
        "last_failure_reason": None,
        "recent": ordered[-RECENT_LIMIT:],
    }
    for event in ordered:
        status = event.get("status")
        if status is None:
            status = ("delivered" if event.get("delivered") else
                      ("suppressed" if not _health_bearing(
                          str(event.get("subject") or "")) else "failed"))
        if status == "suppressed":
            state["suppressed"] += 1
            continue
        delivered = status == "delivered"
        state["healthy"] = delivered
        state["consecutive_failures"] = (
            0 if delivered else state["consecutive_failures"] + 1)
        state["undelivered"] = 0 if delivered else state["undelivered"] + 1
        if delivered:
            state["last_success_at"] = event.get("at")
        else:
            state["last_failure_at"] = event.get("at")
            state["last_failure_reason"] = event.get("reason")
    return state


def _cooldown_ok(key: str, hours: float) -> bool:
    """Rate-limit repeat alerts. Cursor is only written after a successful send."""
    last = read_cursor(f"alert_{key}")
    return not last or (now_ms() - last) >= hours * 3600 * 1000


# A second channel that needs no credential the operator has to activate. The
# workflows already hold `issues: write` and Actions already injects a token, so
# this works with nothing new configured — which is the point: email delivery has
# never once succeeded on this deployment (last_success_at was null across 1,947
# consecutive failures, Brevo answering "your SMTP account is not yet activated"),
# and a detector that cannot reach its operator is not a detector.
#
# Severities worth waking someone for. INFO alerts stay email-only: there are
# hundreds of them and they would bury the two that matter.
ESCALATING_SEVERITIES = ("CRITICAL", "HIGH")

# Per run, across every call. The backlog is in the thousands; without this an
# outage that clears would open an issue for every one of them.
MAX_ISSUES_PER_RUN = 3
_issues_opened_this_run = 0


def _severity_of(subject: str) -> str:
    """The severity the subject was built with, or "" if it carries none."""
    for level in ("CRITICAL", "HIGH", "INFO"):
        if f"] {level}:" in subject:
            return level
    return ""


def _health_bearing(subject: str) -> bool:
    """Whether failing to deliver this alert says anything about channel health.

    INFO is deliberately routed nowhere that buzzes — `_send_webhooks` gates on
    severity, and so does the GitHub fallback — so an INFO alert that no channel
    took is this system's own policy working, not an outage. Counting it as a
    delivery failure is what pinned `healthy` to false all through 2026-09-11
    while every CRITICAL that afternoon arrived on ntfy within seconds, and a
    flag that is always false cannot report the outage it exists for.

    Everything else is health-bearing, including a subject whose severity
    cannot be read: an alert we cannot classify must never be assumed harmless.
    `NTFY_INCLUDE_INFO` puts INFO back on the instant channels, and an alert
    that is meant to arrive is one whose failure to arrive counts again.
    """
    if _severity_of(subject) != "INFO":
        return True
    return bool(os.environ.get("NTFY_INCLUDE_INFO"))


def discovery_severity(classification: str) -> str:
    """The severity a transfer-graph discovery of this class alerts at."""
    return "CRITICAL" if classification == "MIGRATION_CANDIDATE" else (
        "HIGH" if classification == "POSSIBLE_LINKED_WALLET" else "INFO")


def discovery_withheld(classification: str) -> bool:
    """Whether such a discovery is withheld by policy rather than delivered.

    `fire_alerts` needs this to report what actually left the process, and it
    must not carry its own copy of the rule — asking here means `NTFY_INCLUDE_INFO`
    flows through in one place and the log cannot disagree with the channel.
    """
    return not _health_bearing(f"[EZEKIEL] {discovery_severity(classification)}: x")


_ADDR_RE = re.compile(r"0x[0-9a-fA-F]{40}")


def _redact_addresses(text: str) -> str:
    """Shorten full 20-byte addresses to `0x123456…7890` for PUBLIC surfaces.

    The repo is public and GitHub issue titles are indexed by search engines, so a
    fallback issue that names a full wallet address is a durable breadcrumb about
    the target that outlives the alert. The short form stays recognisable to the
    operator, who cross-references it against the private channel and dashboard,
    without publishing the searchable full address. Instant channels (ntfy /
    Telegram) are private, so they still carry the full address.
    """
    return _ADDR_RE.sub(lambda m: m.group(0)[:8] + "…" + m.group(0)[-4:], text or "")


def _github_issue_fallback(key: str, subject: str, body: str) -> bool:
    """Open a GitHub issue so a failed email still reaches the operator.

    Returns True only when an issue was actually created or already exists for
    this alert — either way the operator can see it, so the caller may treat it
    as delivered and start the cooldown.

    Silent no-op without a token (every local run), so this never becomes a
    reason a developer's run behaves differently from CI's.
    """
    global _issues_opened_this_run

    if _severity_of(subject) not in ESCALATING_SEVERITIES:
        return False
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return False
    if _issues_opened_this_run >= MAX_ISSUES_PER_RUN:
        print(f"[alerts] GitHub fallback cap reached ({MAX_ISSUES_PER_RUN} this "
              f"run), not opening an issue for: {subject}")
        return False

    import requests

    # This issue is public and search-indexed; never publish a full address here.
    title = _redact_addresses(f"{subject} [{key}]")
    body = _redact_addresses(body)
    headers = {"Authorization": f"Bearer {token}",
               "Accept": "application/vnd.github+json"}
    api = f"https://api.github.com/repos/{repo}/issues"
    try:
        # An open issue for this exact alert already reaches the operator;
        # opening a second one every 30 minutes would not add information.
        existing = requests.get(api, headers=headers,
                                params={"state": "open", "per_page": 100},
                                timeout=20)
        if existing.status_code == 200:
            for issue in existing.json():
                if issue.get("title") == title:
                    print(f"[alerts] GitHub issue already open for {key}")
                    return True

        created = requests.post(
            api, headers=headers, timeout=20,
            json={"title": title,
                  "body": (f"{body}\n\n---\nRaised by Ezekiel because the instant "
                           f"channels failed. Addresses are shortened here (this "
                           f"issue is public); the full detail is on the private "
                           f"channel and dashboard. Close this once actioned.")})
        if created.status_code in (200, 201):
            _issues_opened_this_run += 1
            print(f"[alerts] Email failed — raised GitHub issue instead: {subject}")
            _record_delivery(subject, True, "delivered via GitHub issue fallback")
            return True
        print(f"[alerts] GitHub fallback failed (HTTP {created.status_code})")
    except Exception as exc:                          # noqa: BLE001 - transport
        print(f"[alerts] GitHub fallback failed ({type(exc).__name__}): {exc}")
    return False


def _send_with_cooldown(key: str, hours: float, subject: str, body: str) -> bool:
    """True when the alert has been DISPOSED OF — delivered, or deliberately
    withheld. False only when something meant to arrive did not, which is the
    one case a caller should queue for retry.

    The distinction is the difference between a retry and a livelock. A failed
    send must consume no cooldown and stay queued, because the next run may
    succeed. An alert policy routes nowhere can never succeed on a retry, so
    treating it as pending re-fires it every run forever: measured 2026-09-11,
    one INFO notice came round seven times in five hours, each pass evicting a
    real row from the 20-entry delivery record while the wallet sat permanently
    in the transfer graph's `undelivered_alerts`.
    """
    if not _cooldown_ok(key, hours):
        print(f"[alerts] Cooldown active for {key}, skipping: {subject}")
        return False
    if send_alert(subject, body):
        write_cursor(f"alert_{key}", now_ms())
        return True
    # Email failed. For anything worth waking someone for, try the channel that
    # does not depend on a mail provider being activated.
    if _github_issue_fallback(key, subject, body):
        write_cursor(f"alert_{key}", now_ms())
        return True
    # Nothing carried it — but if nothing was ever going to, that is this
    # system's own policy working, and there is nothing for a retry to fix.
    # It is on the dashboard and counted in the delivery record; consume the
    # cooldown so it does not come round again.
    if not _health_bearing(subject):
        print(f"[alerts] Withheld by policy (not routed at this severity): {subject}")
        write_cursor(f"alert_{key}", now_ms())
        return True
    return False


def _send_email(subject: str, body: str, html_body: str | None = None) -> tuple[bool, str | None]:
    """Send by SMTP. Returns (delivered, reason) and records nothing itself."""
    global _smtp_disabled_this_run

    if _smtp_disabled_this_run:
        print(f"[alerts] SMTP disabled after earlier failure this run, skipping: {subject}")
        return False, "skipped: SMTP disabled after an earlier failure this run"

    smtp_login = os.environ.get("BREVO_SMTP_LOGIN")
    smtp_key = os.environ.get("BREVO_SMTP_KEY")
    alert_email = os.environ.get("ALERT_EMAIL")

    # Name what is missing, never its value.
    missing = [name for name, value in (
        ("BREVO_SMTP_LOGIN", smtp_login),
        ("BREVO_SMTP_KEY", smtp_key),
        ("ALERT_EMAIL", alert_email),
    ) if not value]
    if missing:
        print(f"[alerts] SMTP not configured — missing: {', '.join(missing)}. "
              f"Alert not sent: {subject}")
        if "BREVO_SMTP_LOGIN" in missing:
            print("[alerts] BREVO_SMTP_LOGIN is the SMTP login from Brevo "
                  "Settings -> SMTP & API (<id>@smtp-brevo.com), not the account "
                  "email and not an API key.")
        print(f"[alerts] {body[:200]}")
        # Unconfigured is a delivery outage too. Name the variables, never values.
        return False, f"not configured: missing {', '.join(missing)}"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"Ezekiel Alerts <{alert_email}>"
    msg["To"] = alert_email

    msg.attach(MIMEText(body, "plain"))
    if html_body:
        msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.starttls()
            # Username is the Brevo SMTP login, password is the SMTP key. Passing
            # the literal "apikey" here (SendGrid's convention) is what produced
            # 535 5.7.8 Authentication failed on every send.
            server.login(smtp_login, smtp_key)
            server.sendmail(msg["From"], [alert_email], msg.as_string())
        print(f"[alerts] Sent: {subject}")
        return True, None
    except smtplib.SMTPAuthenticationError as e:
        # Credentials were rejected. Report the server's code and the variable
        # names involved — never the values.
        print(f"[alerts] SMTP authentication REJECTED by {SMTP_HOST} "
              f"(code {e.smtp_code}). Check that BREVO_SMTP_LOGIN is the SMTP "
              f"login from Brevo Settings -> SMTP & API (<id>@smtp-brevo.com) and "
              f"that BREVO_SMTP_KEY is an SMTP key from that same page — the "
              f"account password and v3 API keys are not accepted.")
        _smtp_disabled_this_run = True
        print("[alerts] Disabling further sends for this run.")
        return False, (f"SMTP authentication rejected (code {e.smtp_code}) - check "
                       f"BREVO_SMTP_LOGIN and BREVO_SMTP_KEY")
    except smtplib.SMTPSenderRefused as e:
        print(f"[alerts] Sender address refused (code {e.smtp_code}). ALERT_EMAIL "
              f"must be a verified sender on the Brevo account.")
        _smtp_disabled_this_run = True
        print("[alerts] Disabling further sends for this run.")
        return False, (f"sender address refused (code {e.smtp_code}) - ALERT_EMAIL must be "
                       f"a verified sender on the Brevo account")
    except Exception as e:
        print(f"[alerts] Failed to send ({type(e).__name__}): {e}")
        _smtp_disabled_this_run = True
        print("[alerts] Disabling further sends for this run.")
        return False, f"{type(e).__name__}: {e}"


def _send_webhooks(subject: str, body: str) -> list[str]:
    """Deliver through the instant channels, if configured. Returns the ones that took it.

    Email through Brevo has never once delivered on this deployment (the
    account was never activated), and the GitHub-issue fallback carries only
    CRITICAL and HIGH. A Telegram bot or an ntfy topic is free, needs no
    activation, and arrives in seconds. Configure either or both:

        TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID   a bot token from @BotFather and
                                                 the chat it should post to
        NTFY_TOPIC                               a topic name on ntfy.sh

    Never raises: a dead channel is reported, and the others still run.
    """
    delivered: list[str] = []
    text = subject + "\n\n" + body
    severity = _severity_of(subject)
    # Severity-gated for the same reason the GitHub fallback is: there are
    # hundreds of INFO alerts and two that matter. Measured 2026-09-11, the
    # first trace run after this channel went live pushed 24 "Operational
    # Counterparty" notices at 3-11% confidence to a phone in one minute,
    # which is how an operator learns to swipe the channel away. INFO is still
    # written to disk, still on the dashboard, and still in the delivery
    # record; it just does not buzz. Set NTFY_INCLUDE_INFO=1 to opt back in.
    if severity not in ESCALATING_SEVERITIES and not os.environ.get("NTFY_INCLUDE_INFO"):
        return delivered
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            import requests
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": text[:4000],
                                    "disable_web_page_preview": True}, timeout=20)
            if r.status_code == 200:
                delivered.append("telegram")
            else:
                print(f"[alerts] Telegram rejected the message (HTTP {r.status_code})")
        except Exception as exc:                      # noqa: BLE001 - transport
            print(f"[alerts] Telegram send failed ({type(exc).__name__}): {exc}")
    topic = os.environ.get("NTFY_TOPIC")
    if topic:
        try:
            import requests
            title = subject.encode("ascii", "ignore").decode()
            r = requests.post(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"),
                              headers={"Title": title,
                                       "Priority": "high" if severity in ESCALATING_SEVERITIES
                                       else "default"}, timeout=20)
            if r.status_code == 200:
                delivered.append("ntfy")
            else:
                print(f"[alerts] ntfy rejected the message (HTTP {r.status_code})")
        except Exception as exc:                      # noqa: BLE001 - transport
            print(f"[alerts] ntfy send failed ({type(exc).__name__}): {exc}")
    return delivered


def send_notice(title: str, body: str, priority: str = "low", click: str | None = None) -> list[str]:
    """Deliver a scheduled NOTICE on the instant channels, quietly.

    For the daily digest (`src/digest.py`), position notices and X-account
    notices: messages the operator asked to receive, not detections. It
    bypasses the severity gate on purpose, is sent at LOW priority unless the
    caller asks louder (ntfy and Telegram stay silent at low), and it
    records nothing in delivery health — a digest that fails to arrive says
    nothing about the channel a CRITICAL needs, and counting it would be the
    INFO-pins-healthy-false mistake again. Never raises; returns the channels
    that took it.
    """
    delivered: list[str] = []
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            import requests
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": (title + "\n\n" + body)[:4000],
                                    "disable_web_page_preview": True,
                                    # Silent like ntfy's low; anything above sounds.
                                    "disable_notification": priority in ("min", "low")},
                              timeout=20)
            if r.status_code == 200:
                delivered.append("telegram")
            else:
                print(f"[alerts] Telegram rejected the notice (HTTP {r.status_code})")
        except Exception as exc:                      # noqa: BLE001 - transport
            print(f"[alerts] Telegram notice failed ({type(exc).__name__}): {exc}")
    topic = os.environ.get("NTFY_TOPIC")
    if topic:
        try:
            import requests
            r = requests.post(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"),
                              headers={"Title": title.encode("ascii", "ignore").decode(),
                                       "Priority": priority, "Tags": "clipboard",
                                       # Tapping the notification opens this URL.
                                       **({"Click": click} if click else {})}, timeout=20)
            if r.status_code == 200:
                delivered.append("ntfy")
            else:
                print(f"[alerts] ntfy rejected the notice (HTTP {r.status_code})")
        except Exception as exc:                      # noqa: BLE001 - transport
            print(f"[alerts] ntfy notice failed ({type(exc).__name__}): {exc}")
    return delivered


def send_alert(subject: str, body: str, html_body: str | None = None) -> bool:
    """Deliver an alert on every configured channel. True if any took it.

    Webhooks first (instant, never needed activation), then email. Delivery
    on any channel counts: an operator who reads Telegram must not have the
    alert marked undelivered because Brevo is still unactivated. Health is
    recorded once, naming the channel that delivered and the email reason
    when it did not.
    """
    via = _send_webhooks(subject, body)
    smtp_ok, reason = _send_email(subject, body, html_body)
    if via:
        note = f"delivered via {', '.join(via)}"
        if not smtp_ok and reason:
            note += f"; email: {reason}"
        _record_delivery(subject, True, note)
        return True
    _record_delivery(subject, smtp_ok, reason)
    return smtp_ok


def alert_fund_movement(wallet: str, amount: str, destination: str, tx_hash: str,
                        asset: str = "USDC", chain: str = "arbitrum",
                        occurred_at: str | None = None) -> bool:
    """`asset`/`chain` default to the pre-substrate behavior (this was always
    Arbitrum USDC) so this stays correct for a caller that doesn't pass them.
    The caller now sourced from every chain and asset must pass the real
    ones — reporting "USDC" for a USDT withdrawal would be a false statement
    in the one artifact this system exists to produce.

    `amount` is expected to already be a dollar-qualified string (e.g.
    "$2,000,000.00"), not a bare number — this function does not add its own
    currency symbol. That figure is always a USD value, never a token
    quantity, even when `asset` is not a dollar-pegged stablecoin: reporting
    "Withdrawal of 2,000,000.00 ETH" would say the trader moved a thousand
    times more ETH than they did the moment a non-stablecoin's price is
    actually looked up, so the wording spells out "of <asset>" rather than
    letting the number and the asset run together.
    """
    when = (f"When: {occurred_at}\n" if occurred_at
            else "When: unknown - this may be a historical transfer surfacing now\n")
    subject = f"[EZEKIEL] CRITICAL: Fund Movement Detected ({amount} of {asset} on {chain})"
    body = (
        f"{address_line(wallet, 'Wallet')}\n"
        f"Event: Withdrew {amount} of {asset} on {chain}\n"
        # WHEN the money moved, not when we noticed. An alert omitting it
        # reads as breaking news regardless of age: this fired for a transfer
        # from 2025-10-17 and the first person to read it took it for current
        # activity. A cursor advancing, a queued alert finally delivering, or
        # a newly swept wallet all surface old transfers.
        f"{when}"
        f"{address_line(destination, 'Destination')}\n"
        f"TX Hash: {tx_hash}\n"
        f"\nTracing destination wallet..."
    )
    return _send_with_cooldown(f"fund_movement_{tx_hash.lower()}", 24, subject, body)


def alert_new_wallet_found(source_wallet: str, new_wallet: str, method: str, confidence: float) -> bool:
    subject = f"[EZEKIEL] {'CRITICAL' if method == 'fund_trace' else 'HIGH'}: New Linked Wallet Detected"
    body = (
        f"{address_line(new_wallet, 'New Wallet')}\n"
        f"Detection Method: {method}\n"
        f"Confidence: {confidence:.0%}\n"
        f"{address_line(source_wallet, 'Source Wallet')}\n"
    )
    return _send_with_cooldown(f"new_wallet_{new_wallet.lower()}", 72, subject, body)


def alert_behavioral_match(candidate: str, score: float, dimensions: dict) -> bool:
    subject = f"[EZEKIEL] HIGH: Behavioral Match ({score:.0%} similarity)"
    # Dimensions excluded for insufficient data are None — sort and format would
    # both raise on them, so they are listed separately rather than dropped.
    scored = {k: v for k, v in dimensions.items() if isinstance(v, (int, float))}
    skipped = [k for k, v in dimensions.items() if not isinstance(v, (int, float))]
    dim_lines = "\n".join(
        f"  - {k}: {v:.2f}" for k, v in sorted(scored.items(), key=lambda x: -x[1])
    )
    if skipped:
        dim_lines += f"\n  (not comparable, excluded: {', '.join(sorted(skipped))})"
    body = (
        f"{address_line(candidate, 'Candidate Wallet')}\n"
        f"Similarity Score: {score:.2f} / 1.00\n\n"
        f"Matching Dimensions:\n{dim_lines}\n"
    )
    return _send_with_cooldown(f"behavioral_{candidate.lower()}", 24, subject, body)


def _edge_time(e: dict) -> str | None:
    """An edge's ISO time. In-memory graph edges carry only `ts`."""
    if e.get("timestamp"):
        return e["timestamp"]
    ts = e.get("ts")
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC).isoformat() if ts else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def alert_execution_program_match(wallet: str, match: dict, severity: str) -> bool:
    """Fire when a wallet reproduces the target's execution program (his slicer).

    The discriminating fact is his CLIP TABLE — the exact base size he runs per
    coin (ZEC 1, SILVER 20, NEAR 250, BTC 0.1). Reproducing it is a BEHAVIOUR
    signal: a shared bot or frontend is the confounder (rule 9), so this
    corroborates and never confirms alone, and only once the census has measured
    the match rare (rule 4). Two severities, decided by the caller:

      * CRITICAL — the wallet already carries an independent financial or protocol
        vector, so this is two independent vectors agreeing on the same wallet.
      * HIGH — a census-rare match on its own: a strong lead, but our inference,
        not proof about him.

    A match flagged `known_self` is a wallet the config already names as his, so it
    is never a new identification and the caller never routes it CRITICAL: the text
    says it is a known wallet of his now running his program. Same cooldown key.
    """
    severity = severity if severity in ESCALATING_SEVERITIES else "HIGH"
    ratio = match.get("clip_match_ratio")
    matched = match.get("clips_matched")
    compared = match.get("clips_compared")
    coins = match.get("clips_matched_coins") or []
    coins_line = f"Matched clips: {', '.join(str(c) for c in coins)}.\n" if coins else ""
    rho = match.get("notional_structure_rho")
    rho_line = (f"Per-coin size structure (rank rho): {rho} over "
                f"{match.get('notional_coins_compared')} coins.\n") if rho is not None else ""
    how = {
        "exact": "the exact clip match beats the census's 99th percentile",
        "structure": "the size-rank structure beats the census's 99th percentile",
        "bounded": "comparable strangers are measured at most 5% of the venue "
                   "(Wilson 95% ceiling), and this match is strong",
    }.get(match.get("rarity_path"))
    path_line = f"Judged rare because {how}.\n" if how else ""
    reading = (
        f"Reproduces {matched} of {compared} of the target's per-coin clip sizes "
        f"(match ratio {ratio}).\n"
        f"{coins_line}{rho_line}"
        f"Cadence agreement: {match.get('cadence_agreement')}; "
        f"5% IOC offset agreement: {match.get('offset_agreement')}.\n"
        f"{path_line}"
        f"Round sizes on majors (BTC 0.1, ETH 2, XRP 1000) are common; his odd sizes "
        f"(ZEC 1, SILVER 20, NEAR 250) are not: weigh WHICH coins matched.\n"
    )
    if match.get("known_self"):
        subject = (f"[EZEKIEL] {severity}: Execution Program on a KNOWN Wallet of His "
                   f"({matched}/{compared} clip sizes)")
        body = (
            f"{address_line(wallet, 'Known Wallet')}\n"
            f"{reading}\n"
            f"This wallet is already known to be his (config known_self_wallets): a KNOWN "
            f"wallet of his now running his execution program, not a new identification.\n"
            f"Worth knowing because the owner copies the target wallet, and orders placed "
            f"from this one are not in that feed.\n"
            f"Action: look at what this wallet is trading now.\n"
        )
        return _send_with_cooldown(f"execprog_{wallet.lower()}", 72, subject, body)
    subject = f"[EZEKIEL] {severity}: Execution Program Match ({matched}/{compared} clip sizes)"
    combined = ("\nThis wallet ALSO carries an independent fund-flow or protocol "
                "vector — two vectors agree.\n") if severity == "CRITICAL" else ""
    body = (
        f"{address_line(wallet, 'Candidate Wallet')}\n"
        f"{reading}"
        f"{combined}\n"
        f"The clip table is the base order size he runs per coin through the SDK "
        f"slicer; reproducing it\nmeans the same program. A shared bot or frontend "
        f"is the alternative — corroborate with flow or authority before treating "
        f"this as his wallet.\n"
        f"Action: run the fund-flow and agent checks against this address.\n"
    )
    return _send_with_cooldown(f"execprog_{wallet.lower()}", 72, subject, body)


def alert_combined_match(candidate: str, score: float, flow_amount: str, flow_method: str) -> bool:
    """Fire when the same wallet appears in both fund-flow tracing AND behavioral matching."""
    subject = "[EZEKIEL] CRITICAL: Fund Trace + Behavioral Match on Same Wallet"
    body = (
        f"HIGHEST CONFIDENCE SIGNAL — BOTH VECTORS POINT TO SAME WALLET\n\n"
        f"{address_line(candidate, 'Candidate Wallet')}\n"
        f"Behavioral Similarity: {score:.2f} / 1.00\n"
        f"Fund Flow: {flow_amount} USDC via {flow_method}\n\n"
        f"This wallet received funds from the target AND matches the behavioral fingerprint.\n"
        f"Recommended action: begin monitoring this wallet immediately.\n"
    )
    return _send_with_cooldown(f"combined_{candidate.lower()}", 12, subject, body)


def alert_target_silence(days_silent: float) -> bool:
    # HIGH, not "WARNING": the severity token is the routing key, and a word
    # outside CRITICAL/HIGH/INFO reaches no channel at all while still counting
    # as a delivery failure. HIGH rather than CRITICAL because this is the
    # fixed 3-day threshold; `alert_target_dormant` is the one calibrated on his
    # own rhythm (median gap 2d, p90 5d) and that one rates CRITICAL.
    subject = f"[EZEKIEL] HIGH: Target Wallet Silent for {days_silent:.1f} Days"
    body = (
        f"The target wallet has made NO fills for {days_silent:.1f} days.\n\n"
        f"This may indicate migration to a new wallet.\n"
        f"Action: check Recovery page for behavioral candidates and fund flow activity.\n"
    )
    return send_alert(subject, body)


def alert_migration_correlation(candidate: str, score: float, days_silent: float) -> bool:
    subject = "[EZEKIEL] CRITICAL: Migration Correlation — Target Silent + New Candidate"
    body = (
        f"HIGH CONFIDENCE MIGRATION SIGNAL\n\n"
        f"Target wallet has been silent for {days_silent:.1f} days\n"
        f"AND a new behavioral candidate appeared in the same window:\n\n"
        f"{address_line(candidate, 'Candidate')}\n"
        f"Behavioral Match: {score:.2f} / 1.00\n\n"
        f"These two signals together are the strongest possible migration indicator.\n"
        f"Recommended action: begin monitoring candidate wallet immediately.\n"
    )
    return _send_with_cooldown(f"migration_{candidate.lower()}", 24, subject, body)


def alert_vault_match(candidate: str, shared_vaults: list) -> bool:
    subject = "[EZEKIEL] HIGH: Vault Overlap — Candidate Uses Same HL Vault as Target"
    vault_lines = "\n".join(f"  - {v}" for v in shared_vaults[:5])
    body = (
        f"Candidate wallet deposits to the same Hyperliquid vault(s) as the target.\n"
        f"This is a strong behavioral link — vault addresses are not widely shared.\n\n"
        f"{address_line(candidate, 'Candidate')}\n"
        f"Shared Vaults:\n{vault_lines}\n"
    )
    return _send_with_cooldown(f"vault_{candidate.lower()}", 72, subject, body)


def alert_hl_native_transfer(destination: str, out_usd: float, in_usd: float,
                             bidirectional: bool, tokens: list) -> bool:
    """Fire when the target sends significant funds to a wallet ENTIRELY within
    Hyperliquid (no L1 footprint). This is the most likely migration path and is
    invisible to the L1 tracer."""
    subject = "[EZEKIEL] CRITICAL: HL-Native Transfer to New Wallet"
    token_str = ", ".join(tokens[:5]) if tokens else "USDC"
    body = (
        f"The target moved funds to another wallet ENTIRELY INSIDE Hyperliquid.\n"
        f"This leaves no Arbitrum L1 trace — it is the most likely migration path.\n\n"
        f"{address_line(destination, 'Destination')}\n"
        f"Sent to this wallet: ${out_usd:,.2f}\n"
        f"Received from this wallet: ${in_usd:,.2f}\n"
        f"Two-way relationship: {'YES — very likely same owner' if bidirectional else 'no'}\n"
        f"Tokens: {token_str}\n\n"
        f"Action: this wallet is now a top migration candidate. Check the Recovery "
        f"page — it is being behaviorally scanned automatically.\n"
    )
    return _send_with_cooldown(f"hl_transfer_{destination.lower()}", 72, subject, body)


def alert_discovery_stalled(hours: float, last_expansion_at: str | None,
                            status: str | None, error: str | None,
                            queued: int, top_queued: str | None) -> bool:
    """Fire when the transfer graph's frontier has stopped finding new addresses.

    The frontier is the only vector that can reach an address nobody has seen.
    Every other vector needs something already known: a counterparty to follow,
    an amount to match, a fingerprint to compare against. When the walk stops
    the graph still rebuilds from known edges, the roster still tiers, and every
    report still looks healthy — so the failure presents as an absence of
    discoveries, which is indistinguishable from there being nothing to find.

    Not hypothetical. From 2026-09-09 18:56 to 2026-09-11 the walk explored zero
    wallets on every run, deferring each one over three chains Etherscan's free
    tier refuses outright, and nothing said so. `0xf078969e...` — CONFIRMED,
    two-way with the target — sat at the head of the queue the whole time.

    HIGH rather than CRITICAL by design: CRITICAL in this system means something
    about the TARGET — he moved, a wallet is his. This is a capability of ours
    being down. Filing it as CRITICAL would teach the operator to discount the
    severity that matters most.
    """
    subject = f"[EZEKIEL] HIGH: Wallet Discovery Stalled ({hours:.1f}h)"
    last = last_expansion_at or "never — no expansion on record"
    if top_queued:
        cost = (f"  {queued} wallet(s) queued behind the stall. Highest priority:\n"
                f"    {top_queued}\n")
    else:
        cost = f"  {queued} wallet(s) queued behind the stall.\n"
    body = f"""The transfer graph's L1 frontier has not expanded a single wallet in
{hours:.1f} hours.

  last expansion  : {last}
  last run status : {status or "unknown"}
  reason          : {error or "(none recorded)"}

WHAT IT IS COSTING
{cost}
WHY THIS MATTERS
  The frontier is the only vector that reaches an address nobody has seen.
  Everything else starts from something we already have. While it is stalled
  the system cannot find a wallet he funded from somewhere unobserved, and the
  failure looks exactly like there being nothing to find.

WHERE TO LOOK
  data/transfer_graph/latest.json -> health.expansion
  `status`, `partial_failures` and `degraded_sources` name the chains that
  could not be read. `unsupported_sources` is NOT a fault: those chains are
  off our API plan permanently and are expected to be listed on every run.
"""
    return _send_with_cooldown("discovery_stalled", 24, subject, body)


def alert_scorer_unreliable(self_score: float, best_stranger: float,
                            margin: float, rank: int, total: int,
                            failures: list) -> bool:
    """Fire when the self-match backtest says the scorer cannot identify the target.

    The backtest scores the trader's own recent window against his own fingerprint
    and ranks it among strangers. If he does not come first by a clear margin,
    then "trades like the target" does not mean what the rest of the system
    assumes, and every behavioural score is noise dressed as evidence.

    This has to be loud because its consequence is silence: with no validated
    ceiling the thresholds stay at conservative config values the scorer cannot
    reach, so behavioural corroboration contributes nothing and the failure shows
    up as an absence of alerts rather than as a problem.
    """
    subject = "[EZEKIEL] CRITICAL: Behavioural Scorer Cannot Identify The Target"
    reasons = "\n".join(f"  - {f}" for f in failures) or "  - (none recorded)"
    body = f"""The self-match backtest FAILED. The target's own recent trading was
scored against his own fingerprint and did not stand out from strangers.

  self-match score : {self_score:.4f}
  best stranger    : {best_stranger:.4f}
  margin           : {margin:+.4f}  (needs >= +0.05)
  rank             : {rank} of {total} strangers  (needs 1)

WHY IT FAILED
{reasons}

WHAT THIS MEANS
  Behavioural similarity is not currently reliable evidence of identity for
  this trader. Thresholds stay in OBSERVING, so a behavioural score
  contributes nothing to migration confidence and cannot promote a wallet on
  its own. Fund-flow, HL-native transfers, amount correlation and address
  reuse are unaffected and remain the vectors worth acting on.

  Do NOT fix this by lowering thresholds or reweighting dimensions until it
  passes: that fits the one measurement that validates the scorer, and would
  turn an honest negative into false confidence.
"""
    return _send_with_cooldown("scorer_unreliable", 168, subject, body)


def alert_target_dormant(silent_days: int, stats: dict, unprecedented: bool) -> bool:
    """Fire when the target is quiet for longer than his own history allows.

    "Dormant" means nothing in the abstract. This trader's median gap between
    active days is 2 and he has taken 21 off before, so a fixed "silent for a
    week" rule would cry wolf constantly. The comparison is against HIS
    distribution.

    It matters because a silence is the one migration signal that needs no
    connection at all: if he abandons this wallet and funds a fresh one from
    somewhere unobservable, the alignment of his silence with another wallet's
    birth is the only thing left to find him by.
    """
    level = "unprecedented" if unprecedented else "unusual"
    subject = f"[EZEKIEL] CRITICAL: Target Silent {silent_days} Days ({level})"
    verdict = (
        "This is LONGER THAN ANY SILENCE HE HAS EVER TAKEN. That is a change of\n"
        "behaviour, not a quiet week."
        if unprecedented else
        "This is longer than usual for him, but not unprecedented."
    )
    body = f"""The target has not traded for {silent_days} day(s).

HIS OWN RHYTHM
  median gap between active days : {stats.get('median')}
  90th percentile                : {stats.get('p90')}
  longest silence ever recorded  : {stats.get('max')}
  active days observed           : {stats.get('active_days')}

{verdict}

WHY IT MATTERS
  A wallet going quiet while another comes alive is the clearest migration
  signature there is, and the only one needing no transfer, shared address or
  authorised agent to connect them.

Action: look for wallets that STARTED trading in the last few days.
"""
    # Keyed in 3-day bands so a lengthening silence re-alerts as it worsens,
    # rather than once and then never again.
    return _send_with_cooldown(f"dormant_{silent_days // 3}", 48, subject, body)


def alert_dormancy_handoff(wallet: str, detail: dict) -> bool:
    """Fire when a wallet's first-ever activity lands inside a target silence.

    The severity is the capital the wallet has held (`dormancy.handoff_severity`):
    about 1 new wallet in 11 lands in one of his silences by chance, and almost
    none of those holds real money. A small one is INFO: recorded, not routed.
    """
    from src.dormancy import handoff_severity
    severity = handoff_severity(detail)

    def usd(x):
        return f"${x:,.0f}" if isinstance(x, (int, float)) and not isinstance(x, bool) else "unread"
    subject = f"[EZEKIEL] {severity}: Dormancy Handoff - Wallet Born During Target Silence"
    body = f"""A wallet began trading while the target was unusually quiet.

{address_line(wallet, 'Wallet')}
Its first activity came {detail.get('delay_days')} day(s) into a {detail.get('gap_length')}-day silence.
Handoff score: {detail.get('score')}
Holds {usd(detail.get('value'))} now; the most it has held is {usd(detail.get('peak_value'))}.
(Measured 2026-11-14: 9% of new wallets land in one of his silences by chance;
0 of 299 did so having ever held $1M, 2 of 299 having ever held $100K.)

This needs no transfer between them, which is exactly why it is worth having:
it is the one signal that survives funding a fresh wallet from somewhere
unobservable.

Action: check whether it trades like him, and whether it shares any deposit
address.
"""
    # One cooldown per severity: a wallet first seen holding nothing must still
    # page when it fills. CRITICAL keeps the bare key the tape's newcomer path
    # shares, so the two never page twice for one wallet.
    key = f"handoff_{wallet.lower()}" + ("" if severity == "CRITICAL" else f"_{severity.lower()}")
    return _send_with_cooldown(key, 168, subject, body)


def alert_position_handover(finding: dict) -> bool:
    """A wallet of his closed a position and a stranger opened it from flat, at
    his size, in the same trade (`src/handover.py`).

    HIGH, never CRITICAL: measured 2026-12-16, 2 of 73 named counterparties of
    his large fills had this shape. One was his next account (ruled on three
    vectors), the other a small FX trader with no other link. So it names a
    lead, and another vector has to agree before the lead is him.
    """
    from src.links import address_line
    cp = finding.get("counterparty") or ""
    subject = "[EZEKIEL] HIGH: Position Handover - A Stranger Took Over His Position"
    body = f"""A wallet of his closed a position, and another account opened exactly that
position from flat, in the same trade.

{address_line(finding.get('wallet') or '', 'His wallet')}
{address_line(cp, 'Opened it')}
{finding.get('coin')}: {finding.get('his_dir')} -> {finding.get('their_dir')}, size {finding.get('size')} at {finding.get('px')} (${float(finding.get('usd') or 0):,.0f})
Trade {finding.get('tid')} at {finding.get('at')}, tx {finding.get('hash')}

This is how GCR moved his book from 0x091159a8 to 0x64b766b0 on 2026-12-05.
Measured on his history, 1 in 73 of his large fills meets a stranger this way,
so it needs a second vector.

Action: look for a cash-out of his landing in it (same amount through an
exchange), the BTC/ETH TWAP-pair habit, and 111 margin amounts.
"""
    return _send_with_cooldown(f"handover_{cp.lower()}", 168, subject, body)


def alert_twap_mirror(finding: dict) -> bool:
    """A wallet of his placed a native TWAP and another account placed the
    opposite one, same coin, same duration, within 2% of his size and a minute
    of it (`src/twap_mirror.py`).

    HIGH, never CRITICAL. It is one reading, and over 14 days of venue BTC/ETH
    TWAPs no stranger produced it (0 of 900 at least $100K), but one reading
    names a lead, and another vector has to agree before the lead is him.
    """
    from src.links import address_line
    cp = finding.get("counterparty") or ""
    usd = finding.get("usd")
    size_usd = f"${float(usd):,.0f}" if isinstance(usd, (int, float)) else "unpriced"
    subject = "[EZEKIEL] HIGH: Mirrored TWAP - Another Account Took The Other Side Of His TWAP"
    body = f"""A wallet of his placed a native TWAP, and another account placed the opposite
TWAP on the same coin, for the same duration and almost the same size, seconds apart.

{address_line(finding.get('wallet') or '', 'His wallet')}
{address_line(cp, 'Mirrored it')}
{finding.get('coin')}: his {finding.get('his_side')} {finding.get('size')} over {finding.get('minutes')} min ({size_usd}); theirs {finding.get('its_size')}, {finding.get('gap_s')} s {'before' if finding.get('leader') == 'it' else 'after'} his

This is how GCR moved his BTC book from 0x64b766b0 into 0x5d2822d7 on 2026-12-05:
three mirrored pairs, 11-15 s apart, sizes within 0.3%. Over 14 days of venue
BTC/ETH TWAPs no stranger mirrored another account this closely.

Action: look for money of his reaching it (a relay or a same-amount deposit),
its first ledger rows, and whether its position grew by his size.
"""
    return _send_with_cooldown(f"twap_mirror_{cp.lower()}", 168, subject, body)


def alert_casebook_wake(wallet: str, kind: str, detail: dict, row: dict, in_silence: bool) -> bool:
    """A suspect already in the casebook woke up (spec 2026-10-08 §8): it opened a
    Hyperliquid account, started trading after 30 quiet days, or grew past $1M.

    CRITICAL while he is in an unusual silence, the dormancy-handoff shape and the
    severity `alert_dormancy_handoff` uses; HIGH otherwise. Each wallet and kind
    pages at most once a week.
    """
    severity = "CRITICAL" if in_silence else "HIGH"
    what = {"hl_opened": "Opened a Hyperliquid Account", "hl_woke": "Started Trading Again",
            "hl_grew": "Grew Past $1M"}.get(kind, kind)
    subject = f"[EZEKIEL] {severity}: Casebook Suspect {what}"

    from src.casebook.report import pct

    def usd(x):
        return "unknown" if not isinstance(x, (int, float)) else f"${x:,.0f}"

    lines = [f"A wallet already in the casebook {what.lower()}.", "",
             address_line(wallet, "Wallet"),
             f"Casebook rank: {row.get('rank')}; likelihood about {pct(row.get('p'), 'unknown')} "
             f"(range {pct(row.get('p_now'), 'unknown')} to {pct(row.get('p_ceiling'), 'unknown')}, "
             "1-in-1,000 prior)",
             f"Why it is a suspect: {row.get('headline')}",
             f"Value now: {usd(detail.get('total_value'))}; 7-day volume {usd(detail.get('week_volume'))}; "
             f"30-day volume {usd(detail.get('month_volume'))}"]
    if detail.get("from_usd") is not None:
        lines.append(f"Value before: {usd(detail.get('from_usd'))}")
    lines += ["", ("He is in an unusual silence right now: this is the dormancy-handoff shape."
                   if in_silence else "He is trading normally right now."),
              "", "Next: open it on Hypurrscan and compare it with his recent trades;",
              f"python scripts/casebook.py show {wallet}"]
    return _send_with_cooldown(f"casebook_{kind}_{wallet.lower()}", 168, subject, "\n".join(lines))


def alert_shared_agent(agent: str, accounts: list) -> bool:
    """Fire when two accounts authorise the same Hyperliquid agent.

    An agent is an address an account EXPLICITLY approved to trade on its
    behalf. A transfer can be a payment to a stranger and an amount match can be
    coincidence, but authorising an agent is a deliberate act of control - so two
    accounts sharing one are operated by the same person. This is the strongest
    single signal this system can produce.
    """
    subject = "[EZEKIEL] CRITICAL: Shared Agent - Accounts Under Common Control"
    listed = chr(10).join(address_line(a, "Account") for a in accounts)
    body = (
        f"Two or more Hyperliquid accounts have authorised the SAME agent "
        f"address.{chr(10)}{chr(10)}"
        f"{address_line(agent, 'Agent')}{chr(10)}{chr(10)}"
        f"AUTHORISED BY{chr(10)}{listed}{chr(10)}{chr(10)}"
        f"An agent is an address an account explicitly approved to trade on its "
        f"behalf.{chr(10)}"
        f"Sharing one is a deliberate act of control by the same operator, not a "
        f"coincidence{chr(10)}of flow or of style.{chr(10)}{chr(10)}"
        f"Action: treat these accounts as the same person unless there is a "
        f"specific reason not to.{chr(10)}"
    )
    return _send_with_cooldown(f"shared_agent_{agent.lower()}", 168, subject, body)


def alert_new_target_agent(wallet: str, agent: dict) -> bool:
    """Fire when the TARGET authorises a new agent.

    An agent is an address he explicitly approved to trade on his behalf, so a
    new one is a new address he controls — and two accounts sharing an agent is
    the one vector strong enough to CONFIRM alone. Nothing diffed his agents
    until 2026-09-22: `watchlist.changes` is the project's only agent diff and
    the target is deliberately outside the close watch, so his frontend agent
    went 0x98cf3fee… -> 0x6f4e393f… with no alert in 60 delivery shards.

    Two severities, on the distinction the endpoints themselves draw:

      * a NAMED agent comes from `extraAgents` and is an API wallet — a bot, a
        script or another device he named. Never routine: CRITICAL.
      * the unnamed frontend agent (`webData2`) rotates when he signs in again.
        Measured twice in the week to 2026-09-22, so it is HIGH, not CRITICAL:
        a weekly CRITICAL for logging in is how an operator learns to swipe the
        channel away.
    """
    address = (agent.get("address") or "").lower()
    name = agent.get("name")
    source = agent.get("source") or "unknown"
    severity = "CRITICAL" if name else "HIGH"
    kind = f"named agent '{name}'" if name else "frontend agent"
    subject = f"[EZEKIEL] {severity}: Target Authorised A New Agent"
    body = (
        f"The target has authorised a new {kind} on Hyperliquid.{chr(10)}{chr(10)}"
        f"{address_line(address, 'Agent')}{chr(10)}"
        f"{address_line(wallet, 'Account')}{chr(10)}"
        f"Source: {source}{chr(10)}{chr(10)}"
        f"An agent is an address the account explicitly approved to trade on its "
        f"behalf, so this{chr(10)}is a NEW ADDRESS HE CONTROLS. If any other "
        f"account authorises the same agent,{chr(10)}that account is his - it is "
        f"the strongest single signal this system produces.{chr(10)}{chr(10)}"
        f"Action: check whether this agent appears on any other account "
        f"(scripts/check_agents.py).{chr(10)}"
    )
    return _send_with_cooldown(f"target_agent_{address}", 168, subject, body)


def alert_explicit_link(kind: str, address: str, linked_to: str, why: str) -> bool:
    """Fire when Hyperliquid itself declares two addresses under one control.

    `userRole` answers that an address is somebody's AGENT or SUB-ACCOUNT, and
    `userFees.stakingLink` declares a staking wallet paired with a trading
    wallet. Each is an act the account owner performed, not an inference from
    flow or style, so each is strong enough to confirm on its own.
    """
    subject = f"[EZEKIEL] CRITICAL: Explicit Hyperliquid Link ({kind})"
    body = (
        f"Hyperliquid reports a deliberate link between two addresses.\n\n"
        f"{address_line(address, 'Address')}\n"
        f"{address_line(linked_to, 'Linked to')}\n"
        f"Kind: {kind}\n"
        f"Why: {why}\n\n"
        f"An agent, a sub-account or a staking link is set up by the account\n"
        f"owner. Treat both addresses as the same person unless there is a\n"
        f"specific reason not to.\n"
    )
    return _send_with_cooldown(f"explicit_{kind}_{address.lower()}", 168, subject, body)


def alert_foreign_destination(wallet: str, kind: str, destination: str,
                              amount, token: str | None, when: str | None,
                              tx_hash: str | None = None,
                              chain: str | None = None) -> bool:
    """Fire when a cluster wallet hands value or control to an address outside
    the cluster, as seen in its own Hyperliquid actions.

    `chain` is set for a `sendToEvmWithData` — Hyperliquid's native Circle
    withdrawal, which names a recipient on ANY CCTP chain. The ledger shows
    it only as a send to `0x2000…0000`, so this alert is the only place the
    operator learns which chain to look at.

    The info API's ledger cannot show where a withdrawal went or which agent
    was approved; the explorer's action record can. A `withdraw3` to a fresh
    Arbitrum address, a `usdSend` to an unknown account, a new agent or a new
    sub-account are each the first observable step of a migration.
    """
    if kind == "approveAgent":
        subject = "[EZEKIEL] HIGH: New Agent Approved by a Cluster Wallet"
        lead = ("A cluster wallet approved a new agent — a fresh address that now\n"
                "signs for the account. Any other account approving the same one is\n"
                "the same person.\n\n")
    elif kind == "convertToMultiSigUser":
        subject = "[EZEKIEL] CRITICAL: Cluster Wallet Made Multi-Sig With an Outside Signer"
        lead = ("A cluster wallet converted itself to a multi-sig account. Every\n"
                "signer can act for the account, so a signer outside the cluster is\n"
                "an address he controls until shown otherwise.\n\n")
    elif kind == "multiSig":
        subject = "[EZEKIEL] CRITICAL: Cluster Wallet Signed For Another Account"
        lead = ("A cluster wallet took part in a multi-sig action tied to an account\n"
                "outside the cluster. Only an authorised signer can, so that account\n"
                "is run with his keys.\n\n")
    elif kind == "sendToEvmWithData":
        subject = (f"[EZEKIEL] CRITICAL: Circle/CCTP withdrawal to an address outside "
                   f"the cluster on {chain or 'an unknown chain'}")
        lead = ("A cluster wallet withdrew through Hyperliquid's native Circle route\n"
                "(`sendToEvmWithData`) to a recipient the roster does not know as his.\n"
                "This route bypasses the Arbitrum bridge entirely: the money is minted\n"
                "as USDC at the recipient on the named chain within minutes, and no\n"
                "L1 sweep of his own addresses will ever see it.\n\n")
    else:
        subject = f"[EZEKIEL] CRITICAL: {kind} to an address outside the cluster"
        lead = (f"A cluster wallet performed `{kind}` towards an address the roster does\n"
                f"not know as his.\n\n")
    body = (
        lead
        + f"{address_line(wallet, 'Wallet')}\n"
        f"{address_line(destination, 'Destination')}\n"
        + (f"Chain: {chain}\n" if chain else "")
        + f"Amount: {amount if amount is not None else 'n/a'} {token or ''}\n"
        f"When: {when or 'unknown'}\n"
        f"Hyperliquid tx: {tx_hash or 'n/a'}\n\n"
        f"This is the account's OWN action, read from the Hyperliquid explorer,\n"
        f"not an inference from flow or style. Check the destination on\n"
        f"Hyperliquid at once: an account funded this way is a new wallet he\n"
        f"controls until shown otherwise.\n"
    )
    key = f"foreign_{kind}_{(destination or '').lower()}"
    return _send_with_cooldown(key, 72, subject, body)


def alert_unresolved_cctp_withdrawal(wallet: str, net_usd, when: str | None,
                                     tx_hash: str | None) -> bool:
    """A Circle withdrawal whose recipient nobody can name any more.

    The ledger shows a send to the USDC system address; the explorer payload
    that carried the recipient has rolled out of its 300-action window; and
    no mint of the amount arrived at any cluster address on a chain the
    substrate reads. That is money leaving Hyperliquid to an address this
    project cannot see — not a contact, so HIGH rather than CRITICAL, but
    never silence. Reported once per withdrawal.
    """
    subject = "[EZEKIEL] HIGH: Circle withdrawal to an address nobody can name"
    body = (
        "A cluster wallet withdrew through Hyperliquid's native Circle route\n"
        "(`sendToEvmWithData`), and the recipient cannot be recovered: the\n"
        "explorer payload has rolled out of its window and no USDC mint of this\n"
        "amount landed at any address the roster knows as his.\n\n"
        f"{address_line(wallet, 'Wallet')}\n"
        f"Amount: {net_usd if net_usd is not None else 'n/a'} USDC\n"
        f"When: {when or 'unknown'}\n"
        f"Hyperliquid tx: {tx_hash or 'n/a'}\n\n"
        "Look for a fresh USDC mint of this amount on the CCTP chains around\n"
        "that time. An account funded this way is a new wallet he controls\n"
        "until shown otherwise.\n"
    )
    key = f"cctp_unresolved_{(tx_hash or when or '').lower()}"
    return _send_with_cooldown(key, 24 * 14, subject, body)


def alert_newborn_whale(wallet: str, account_value: float, age: str,
                        volume: float, display_name: str | None) -> bool:
    """Fire when a large account that did not exist a week ago appears.

    The behavioural sweep scans the 500 largest accounts, so a migrated wallet
    is invisible to it until it has grown. Birth, read from the leaderboard's
    own window volumes, is orthogonal to size and is the one selection that
    catches a fresh wallet early.
    """
    subject = f"[EZEKIEL] HIGH: Newborn Account Holding ${account_value:,.0f}"
    body = (
        f"An account born within the last {age} already holds a large balance.\n\n"
        f"{address_line(wallet, 'Wallet')}\n"
        f"Account value: ${account_value:,.2f}\n"
        f"All-time volume: ${volume:,.0f} (all of it inside the {age})\n"
        f"Display name: {display_name or '(none)'}\n\n"
        f"It is being scanned behaviourally as a priority target. Birth alone\n"
        f"is not evidence of anything; check the roster for corroboration and\n"
        f"whether the target has been quiet.\n"
    )
    return _send_with_cooldown(f"newborn_{wallet.lower()}", 168, subject, body)


def alert_solana_activity(address: str, signatures: list, last_activity: str | None) -> bool:
    """Fire when a cluster Solana address moves."""
    subject = "[EZEKIEL] HIGH: Cluster Solana Address Active"
    sigs = "\n".join(f"  - {s}" for s in signatures[:10]) or "  (none listed)"
    body = (
        f"A Solana address tied to the cluster by decoded bridge calldata has new\n"
        f"transactions.\n\n"
        f"Address: {address}\n"
        f"Latest activity: {last_activity or 'unknown'}\n"
        f"New signatures:\n{sigs}\n\n"
        f"Solana reaches Hyperliquid through Circle CCTP (domain 19). Check\n"
        f"whether any of these is a CCTP burn and, if so, which Hyperliquid\n"
        f"account the hook data names.\n"
    )
    return _send_with_cooldown(f"solana_{address}", 24, subject, body)


def alert_solana_flow(row: dict, severity: str, hl_state: dict | None) -> bool:
    """A decoded transaction of his Solana wallet (src/solana_watch.py): Circle
    money in from a payer outside his world, Circle money out to an address or
    Hyperliquid account outside it, a person paid or paying who was never seen
    before, or a linked Solana wallet bridging out."""
    from src import solana_watch as sw

    headline = {
        sw.KIND_CIRCLE_OUT_OUTSIDE: "His Solana Wallet Sent Circle Money Outside The Cluster",
        sw.KIND_CIRCLE_IN_OUTSIDE: "An Outside Wallet Paid His Solana Wallet Through Circle",
        sw.KIND_NEW_PAYEE: "His Solana Wallet Paid An Address Never Seen Before",
        sw.KIND_NEW_PAYER: "An Address Never Seen Before Paid His Solana Wallet",
        sw.KIND_LEAD_BRIDGED: "A Solana Wallet Linked To Him Bridged Out",
    }.get(row.get("kind"), "His Solana Wallet Moved Money")
    subject = f"[EZEKIEL] {severity}: {headline}"
    from src.chain.bridges import CCTP_DOMAINS as _domains  # noqa: N811
    domain = row.get("destination_domain", row.get("source_domain"))
    chain = _domains.get(domain, f"Circle domain {domain}") if domain is not None else None
    hl = hl_state or {}
    if hl.get("read_ok"):
        hl_line = (f"On Hyperliquid: role {hl.get('role')}, value "
                   f"${float(hl.get('account_value') or 0):,.0f}, born "
                   f"{hl.get('birth') or 'never funded'}, {hl.get('fills', 0)} recent fill(s)\n")
    else:
        hl_line = f"On Hyperliquid: {hl.get('error') or 'not asked (no EVM address on the other end)'}\n"
    when = "unknown"
    try:
        if row.get("block_time"):
            when = datetime.fromtimestamp(int(row["block_time"]), tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        pass
    other = (row.get("hl_account") or row.get("recipient") or row.get("payer") or row.get("to")
             or row.get("authority") or "?")
    amount = row.get("amount_usd")
    amount_line = (f"${float(amount):,.2f}" if amount is not None
                   else f"{float(row.get('amount') or 0):,.4f} {row.get('asset')}")
    body = (
        f"When: {when}\n"
        f"Solana tx: https://solscan.io/tx/{row.get('signature')}\n"
        f"Other end{f' ({chain})' if chain else ''}: {other}\n"
        + (f"Hyperliquid account named by the hook: {row['hl_account']}\n" if row.get("hl_account") else "")
        + f"Amount: {amount_line}\n"
        f"{hl_line}\n"
        f"Decoded from the Solana transaction itself (Circle's receive_message names\n"
        f"the payer on the source chain; a burn names its recipient). A payment is a\n"
        f"financial association to check, not proof of who owns the other end.\n"
    )
    key = f"solana_{sw.finding_key(row)}".lower()
    return _send_with_cooldown(key, 168, subject, body)


def alert_watchlist_contact(wallet: str, contact: str, what: str,
                            why: str | None = None,
                            severity: str = "CRITICAL") -> bool:
    """Fire when a wallet under close watch touches the target's world.

    The watched wallet is there because two inferences agreed about it — an
    amount coincidence and a birth inside his silence. This is not an
    inference: it is a transfer or an action that happened, between it and
    him, a wallet believed to be his, or one of his private deposit
    addresses. That is the third vector, and the one that settles it.
    """
    # A roster tier is an inference this system made; his own addresses are
    # ground truth or measurement. Only the second kind is worth a CRITICAL.
    subject = f"[EZEKIEL] {severity}: Watched Wallet Touched The Target's World"
    body = (
        f"{address_line(wallet, 'Watched wallet')}\n"
        f"{address_line(contact, 'Contact')}\n"
        f"What the contact is: {what}\n"
        f"Why this wallet is watched: {why or '(not recorded)'}\n\n"
        f"This is an observed connection, not a coincidence of amount or of\n"
        f"timing. Verify it by hand — a transfer is still not ownership — and\n"
        f"if it holds, this wallet moves from a question to a finding.\n"
    )
    return _send_with_cooldown(f"watch_contact_{wallet.lower()}_{contact.lower()}",
                               168, subject, body)


def alert_deposit_address_shared(row: dict, hl_state: dict | None = None) -> bool:
    """A wallet outside the cluster paid one of his private deposit addresses.

    A CEX deposit address belongs to one exchange account, so this is his
    account being funded by an address the project did not know: a new wallet
    of his, or someone paying him. Read from the deposit address's own sweep,
    which is the side `linkage.py` never looked at — see src/deposit_sentinels.py
    for the 2024 payment that nothing surfaced.

    CRITICAL when the sender is a measured quiet EOA; HIGH when it could not be
    measured, because an unmeasured sender might be an exchange sweeper.
    """
    from src.deposit_sentinels import severity

    level = severity(row)
    subject = f"[EZEKIEL] {level}: A New Wallet Paid His Private Deposit Address"
    when = "unknown"
    try:
        if row.get("last_ts"):
            when = datetime.fromtimestamp(int(row["last_ts"]), tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        pass
    hl = hl_state or {}
    if hl.get("read_ok"):
        hl_line = (f"Hyperliquid: role {hl.get('role')}, account value "
                   f"${float(hl.get('account_value') or 0):,.0f}, "
                   f"born {hl.get('birth') or 'never funded'}, "
                   f"{hl.get('fills', 0)} recent fill(s)\n")
    else:
        hl_line = f"Hyperliquid: could not be read ({hl.get('error') or 'not asked'})\n"
    body = (
        f"{address_line(row.get('address') or '', 'New sender')}\n"
        f"{address_line(row.get('sentinel') or '', 'His deposit address')}\n"
        f"Paid: ${float(row.get('usd') or 0):,.2f} in {row.get('count')} transfer(s) "
        f"of {', '.join(row.get('assets') or []) or 'unknown'} on "
        f"{', '.join(row.get('chains') or []) or 'unknown'}\n"
        f"Most recent: {when}\n"
        f"Sender measured: {row.get('class')}\n"
        f"{hl_line}\n"
        f"A deposit address belongs to one exchange account. Money arriving from\n"
        f"an address outside the cluster is his account funded by a wallet this\n"
        f"project did not know - check it on Hyperliquid first, then who funded it.\n"
        f"A transfer is still not ownership: someone may simply have paid him.\n"
    )
    key = f"deposit_shared_{(row.get('sentinel') or '').lower()}_{(row.get('address') or '').lower()}"
    return _send_with_cooldown(key, 168, subject, body)


GCR_ALERTS = {
    # kind -> (severity, title, what it means)
    "graph": ("CRITICAL", "A GCR Address Is in the Target's Transfer Graph",
              "An address GCR's own words led to moved money with the target's\n"
              "world. That is flow, not style: the strongest evidence this project\n"
              "can produce about who the target is. Verify the edge by hand."),
    "hyperliquid": ("HIGH", "GCR Acted on Hyperliquid",
                    "A known GCR account acted after its recorded baseline, or a watched\n"
                    "GCR address appeared on Hyperliquid. That is GCR, not yet the target:\n"
                    "check what it traded and whom it paid against the target's world."),
    "bridge": ("HIGH", "A GCR Address Deposited Through the Hyperliquid Bridge",
               "A deposit credits whatever account it names, so this can open an\n"
               "account no endpoint for the address itself would show."),
    "new_hl_accounts": ("HIGH", "A New Wallet Behind GCR's Exchange Account Trades on Hyperliquid",
                        "A quiet wallet paid one of GCR's exchange deposit addresses and holds a\n"
                        "Hyperliquid account. A deposit address belongs to one exchange account,\n"
                        "so this is GCR's — three of his accounts were found this way by hand."),
}


GCR_RULED_ALERTS = {
    # After the operator ruled the target GCR (2026-12-12): GCR's wallets are
    # his, so each of these is a Hyperliquid wallet of his appearing (CRITICAL).
    "hyperliquid": ("CRITICAL", "A Wallet of His (GCR Side) Appeared on Hyperliquid",
                    "One of GCR's addresses that is not yet a known wallet of his acted\n"
                    "on Hyperliquid. The target was ruled GCR, so this is his: follow it,\n"
                    "and rule it him to put it under the close watch."),
    "bridge": ("CRITICAL", "A Wallet of His (GCR Side) Deposited Through the Hyperliquid Bridge",
               "A deposit credits whatever account it names, so this can open an\n"
               "account of his that no endpoint for the address itself would show."),
    "new_hl_accounts": ("CRITICAL", "A New Hyperliquid Account of His, Behind GCR's Exchange Account",
                        "A quiet wallet paid one of GCR's exchange deposit addresses and holds a\n"
                        "Hyperliquid account. A deposit address belongs to one exchange account,\n"
                        "and the target was ruled GCR: this is a wallet of his to follow."),
}


def alert_gcr(kind: str, hit: dict, ruled: bool = False) -> bool:
    """One GCR tripwire hit (src/gcr_wallets.py), routed by what it is about.

    CRITICAL only for a GCR address in the target's transfer graph: flow between
    GCR and HIM. Everything else is GCR moving on Hyperliquid, which is about
    GCR and not yet the target (HIGH). Until 2026-12-12 this alert's subject
    carried no severity token, so it would have reached no channel and been
    recorded as a delivery failure. An unknown kind still routes HIGH.
    `ruled` (the operator ruled the target GCR, 2026-12-12) makes every hit a
    wallet of his appearing: CRITICAL.
    """
    table = {**GCR_ALERTS, **GCR_RULED_ALERTS} if ruled else GCR_ALERTS
    level, title, meaning = table.get(
        kind, ("HIGH", "GCR Tripwire", "A GCR tripwire fired with a kind this alert does not know."))
    address = (hit.get("address") or "").lower()
    lines = [address_line(address, "GCR address"), f"Tier: {hit.get('tier') or 'n/a'}"]
    if hit.get("deposit"):
        lines.append(address_line(hit["deposit"], "GCR deposit address"))
    if hit.get("usd") is not None:
        lines.append(f"Paid to it: ${float(hit['usd']):,.2f}")
    if hit.get("hl_role"):
        lines.append(f"Hyperliquid role: {hit['hl_role']}")
    if hit.get("amount") is not None:
        lines.append(f"Amount: ${float(hit['amount']):,.2f}")
    if hit.get("hash"):
        lines.append(f"Transaction: {hit['hash']}")
    if hit.get("last_activity_ms"):
        when = datetime.fromtimestamp(int(hit["last_activity_ms"]) / 1000, tz=UTC)
        lines.append(f"Acted: {when.strftime('%Y-%m-%d %H:%M UTC')}")
    if hit.get("why"):
        lines.append(f"Why: {hit['why']}")
    body = "\n".join(lines) + "\n\n" + meaning + "\n"
    subject = f"[EZEKIEL] {level}: {title}"
    key = f"gcr_{kind}_{address}_{hit.get('hash') or hit.get('last_activity_ms') or ''}"
    return _send_with_cooldown(key, 168, subject, body)


def alert_trace_reached(row: dict) -> bool:
    """His money reached a Hyperliquid account through quiet wallets only.

    From the trace engine (src/trace/engine.py): the share of HIS dollars that
    arrived, through no exchange, protocol or hub on the way. HIGH, not
    CRITICAL: reaching an account is an inference about flow, not something he
    did to it — a transfer is not ownership (rule 8).
    """
    address = row.get("address") or ""
    subject = (f"[EZEKIEL] HIGH: His Money Reached A Hyperliquid Account "
               f"(${float(row.get('in_usd') or 0):,.0f})")
    parents = ", ".join(row.get("parents") or []) or "unknown"
    body = (
        f"{address_line(address, 'Account')}\n"
        f"His money arriving: ${float(row.get('in_usd') or 0):,.2f} "
        f"(share of its inflow: {float(row.get('share') or 0):.0%})\n"
        f"Hops from his wallets: {row.get('depth')}, via {parents}\n"
        f"Its HL ledger: {row.get('hl_rows')} row(s)\n\n"
        f"Every hop on the way is a quiet wallet, not an exchange or protocol.\n"
        f"Check whether it trades, then who else funds it. A transfer is still\n"
        f"not ownership: he may simply have paid someone.\n"
    )
    return _send_with_cooldown(f"trace_reached_{address.lower()}", 168, subject, body)


def _when(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts), tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return "unknown"


def alert_boundary_finding(row: dict) -> bool:
    """Money crossed Hyperliquid's edge between an outside account and his world.

    Read from the protocol's own record (Bridge2's FinalizedWithdrawal, Circle's
    message, Unit's operation, the HL ledger), so both ends are named. The
    severity is decided in src/boundary/attribution.py: CRITICAL is a live move
    touching his wallets or private deposit addresses; HIGH is history, an
    unknown amount, or an address that only holds his money.
    """
    from src.boundary.attribution import SEVERITIES, TITLES

    level = row.get("severity")
    if level not in SEVERITIES:
        return False
    title = TITLES.get(row.get("kind"), "Money Crossed Hyperliquid's Edge")
    if row.get("retro"):
        title += " (historical)"
    usd = row.get("amount_usd")
    amount = f"${float(usd):,.0f}" if usd is not None else "unknown (not priced)"
    body = (
        f"{address_line(row.get('hl_account') or '', 'Hyperliquid account')}\n"
        f"{address_line(row.get('counterparty') or row.get('counterparty_raw') or '', 'Address')}\n"
        f"Route: {row.get('source')} on {row.get('chain')} ({row.get('direction')} of Hyperliquid)\n"
        f"Amount: {amount}\nWhen: {_when(row.get('ts'))}\nReference: {row.get('ref')}\n"
        f"His world: {row.get('role') or 'outside'} - {row.get('member_why') or 'n/a'}\n\n"
        f"The protocol's own record names both ends. A transfer is still not\n"
        f"ownership: check the account on Hyperliquid, then who funded it.\n")
    return _send_with_cooldown(f"boundary_{row.get('key')}", 168,
                               f"[EZEKIEL] {level}: {title}", body)


def alert_provenance_hit(row: dict) -> bool:
    """A new or reactivated Hyperliquid account's money came from his world."""
    from src.boundary.attribution import SEVERITIES

    level = row.get("severity")
    if level not in SEVERITIES:
        return False
    usd = row.get("usd")
    amount = f"${float(usd):,.0f}" if usd is not None else "unknown"
    via = f" via {row.get('via')}" if row.get("via") else ""
    body = (
        f"{address_line(row.get('account') or '', 'Hyperliquid account')}\n"
        f"{address_line(row.get('member') or '', 'Funded from')}\n"
        f"Role of the source: {row.get('role')} - {row.get('member_why') or 'n/a'}\n"
        f"Hops from the account: {row.get('hop')}{via}\n"
        f"Entry route: {row.get('route')}; amount {amount} at {_when(row.get('ts'))}\n\n"
        f"Traced backwards from the account's own funding. Hop 1 is a direct\n"
        f"transfer; hop 2 runs through one wallet in between.\n")
    return _send_with_cooldown(f"provenance_{row.get('key')}", 168,
                               f"[EZEKIEL] {level}: A Hyperliquid Account Was Funded From His World",
                               body)


def alert_perimeter_hl_account(member: dict, reading: dict) -> bool:
    """An address holding his money (or that funded him) is a Hyperliquid account."""
    body = (
        f"{address_line(member.get('address') or '', 'Address')}\n"
        f"Why it is in his world: {member.get('role')} - {member.get('why')}\n"
        f"Hyperliquid: account value ${float(reading.get('account_value') or 0):,.0f}, "
        f"all-time volume ${float(reading.get('all_time_volume') or 0):,.0f}, "
        f"first funded {reading.get('birth') or 'unknown'}\n\n"
        f"Not one of his configured wallets. Check whether it trades like him.\n")
    return _send_with_cooldown(f"perimeter_hl_{(member.get('address') or '').lower()}", 168,
                               "[EZEKIEL] HIGH: An Address Holding His Money Trades On Hyperliquid",
                               body)


def alert_feed_stale(feed: str, problem: str, path: str) -> bool:
    """A detector has stopped producing readings — a capability of OURS, so HIGH.

    Blindness presents as calm: a dead detector and a quiet target write the
    same nothing. Cooled down a day per feed so a long outage is a reminder,
    not a siren. See src/feed_health.py.
    """
    subject = f"[EZEKIEL] HIGH: Detector Feed Stale ({feed})"
    body = (
        f"Feed: {feed}\n"
        f"Problem: {problem}\n"
        f"File: data/{path}\n\n"
        f"While this lasts, whatever the feed watches is not being watched, and\n"
        f"its silence says nothing about the target. Check the workflow that\n"
        f"writes it (Actions tab) and the local dispatcher's log.\n"
    )
    return _send_with_cooldown(f"feed_stale_{feed.replace(' ', '_').lower()}", 24, subject, body)


def alert_circle_flow(kind: str, row: dict, hl_state: dict | None) -> bool:
    """A Circle transfer into or out of Hyperliquid with one of his wallets on
    one end and an account outside the cluster on the other — read from
    Circle's own events on HyperEVM, so the source chain does not matter and
    the record cannot roll out of an explorer window. See src/circle_flows.py.
    """
    from src import circle_flows as cf

    headline = {
        cf.KIND_FUNDED_OUTSIDE: "A Wallet Of His Funded A Hyperliquid Account Outside The Cluster",
        cf.KIND_OUTSIDE_PAID_HIM: "A Hyperliquid Account Outside The Cluster Paid One Of His Addresses",
        cf.KIND_HIS_ACCOUNT_WITHDREW_OUTSIDE: "His Hyperliquid Account Withdrew Through Circle To An Outside Address",
        cf.KIND_UNATTRIBUTED_PAID_HIM: "A Hyperliquid Withdrawal Nobody Can Attribute Paid One Of His Addresses",
    }.get(kind, "Circle Flow Touching The Cluster")
    # Unattributed means the withdrawer could not be named even from the USDC
    # system ledger: it may still be his own, so it is HIGH, never CRITICAL.
    level = "HIGH" if kind == cf.KIND_UNATTRIBUTED_PAID_HIM else "CRITICAL"
    subject = f"[EZEKIEL] {level}: {headline}"
    hl = hl_state or {}
    if hl.get("read_ok"):
        hl_line = (f"The account on Hyperliquid: role {hl.get('role')}, value "
                   f"${float(hl.get('account_value') or 0):,.0f}, born "
                   f"{hl.get('birth') or 'never funded'}, {hl.get('fills', 0)} recent fill(s)\n")
    else:
        hl_line = f"The account on Hyperliquid: could not be read ({hl.get('error') or 'not asked'})\n"
    direction = "into Hyperliquid" if row.get("direction") == "in" else "out of Hyperliquid"
    body = (
        f"Circle transfer {direction}, {row.get('chain')} side.\n"
        f"{address_line(row.get('hl_account') or '', 'Hyperliquid account')}\n"
        f"Other end ({row.get('chain')}): {row.get('counterparty') or row.get('counterparty_raw')}\n"
        f"Amount: ${float(row.get('amount_usd') or 0):,.2f}\n"
        f"HyperEVM tx: {row.get('tx_hash')} (block {row.get('block')})\n"
        f"{hl_line}\n"
        f"Read from Circle's MessageTransmitter events on HyperEVM: both ends are\n"
        f"named by the protocol, not inferred. An account he funds, or that pays\n"
        f"him, is a financial association to investigate; a transfer does not establish ownership.\n"
    )
    key = f"circle_{kind}_{(row.get('tx_hash') or '').lower()}"
    return _send_with_cooldown(key, 168, subject, body)


def alert_relay_deposit(row: dict, severity: str, hl_state: dict | None) -> bool:
    """Money of his reached a deposit into Hyperliquid on Arbitrum
    (src/relay_watch.py) or Base (src/base_watch.py, `row["chain"]`): through a relay address into an account outside the
    cluster, straight from a wallet of his into an outside account, or through
    a new relay address of his into his own account.

    His measured template (2026-08-21..09-23): P160F forwarded a Circle mint to
    the target 22-48 s after it landed, and the target deposited it 22-42 s
    later. The same two keys with a fresh address in the target's place fund a
    new account of his, and no other detector joins the two halves.
    """
    from src import relay_watch as rw

    headline = {
        rw.KIND_RELAY_OUTSIDE: "His Money Was Relayed Into A Hyperliquid Account Outside The Cluster",
        rw.KIND_HIS_WALLET_OUTSIDE: "A Wallet Of His Deposited Into A Hyperliquid Account Outside The Cluster",
        rw.KIND_HIS_RELAY: "A New Relay Address Of His Funded His Hyperliquid Account",
    }.get(row.get("kind"), "His Money Reached A Hyperliquid Deposit")
    subject = f"[EZEKIEL] {severity}: {headline}"
    hl = hl_state or {}
    if hl.get("read_ok"):
        hl_line = (f"The credited account on Hyperliquid: role {hl.get('role')}, value "
                   f"${float(hl.get('account_value') or 0):,.0f}, born "
                   f"{hl.get('birth') or 'never funded'}, {hl.get('fills', 0)} recent fill(s)\n")
    else:
        hl_line = f"The credited account on Hyperliquid: could not be read ({hl.get('error') or 'not asked'})\n"
    delay = row.get("delay_seconds")
    funders = ", ".join(row.get("funders") or []) or "(the depositor itself)"
    chain = str(row.get("chain") or "arbitrum").capitalize()
    body = (
        f"Route: {row.get('route')} on {chain}, {float(row.get('amount_usd') or 0):,.2f} USDC\n"
        f"{address_line(row.get('hl_account') or '', 'Credited Hyperliquid account')}\n"
        f"{address_line(row.get('depositor') or '', 'Depositing address')}\n"
        f"Paid by his wallet(s): {funders}\n"
        f"His payment: ${float(row.get('funded_usd') or 0):,.2f}"
        + (f", {delay:,.0f} s before the deposit" if isinstance(delay, (int, float)) else "")
        + (" (same transaction)" if row.get("same_transaction") else "") + "\n"
        f"Deposit tx: {row.get('tx_hash')} (block {row.get('block')})\n"
        f"Funding tx(s): {', '.join(row.get('funding_txs') or []) or 'n/a'}\n"
        f"{hl_line}\n"
        f"Read from {chain} logs: the deposit (Bridge2, the CCTP extension or a\n"
        f"Circle burn to HyperCore) and the USDC his wallet paid the depositor.\n"
        f"A payment followed by a deposit is a financial association to check;\n"
        f"it does not establish who owns the account.\n"
    )
    key = f"relay_{rw.finding_key(row)}".lower()
    return _send_with_cooldown(key, 168, subject, body)


def alert_hedge_match(match: dict, hl_state: dict | None) -> bool:
    """A Hyperliquid account holds his size on the other side of his book
    (src/hedge_match.py): spot at the size of a short his own wallets leave
    open, or a perp position squaring spot he holds beyond his short.

    He sizes hedges to his shorts (195,500 LINK short against 195,499.95 LINK
    in 0xf078969e, 2026-12-11), so this is a fingerprint, but one vector: HIGH,
    never CRITICAL, and it casts no roster vote.
    """
    side = {"long": "holds", "short": "is short"}.get(match.get("side"), "holds")
    basis = {"short": "his short", "residual": "what his spot leaves of his short",
             "excess": "the spot he holds beyond his short",
             "long": "his long"}.get(match.get("basis"), match.get("basis"))
    subject = (f"[EZEKIEL] HIGH: Hedge Match - A Hyperliquid Account {side.title()} "
               f"{match.get('coin')} At His Size")
    hl = hl_state or {}
    if hl.get("read_ok"):
        hl_line = (f"On Hyperliquid: role {hl.get('role')}, value "
                   f"${float(hl.get('account_value') or 0):,.0f}, born "
                   f"{hl.get('birth') or 'never funded'}, {hl.get('fills', 0)} recent fill(s)\n")
    else:
        hl_line = f"On Hyperliquid: could not be read ({hl.get('error') or 'not asked'})\n"
    where = {"hl_spot": f"spot {match.get('token')}", "hl_perp": "a perp position",
             "ethereum": f"{match.get('token')} on Ethereum"}.get(match.get("pool"), match.get("pool"))
    body = (
        f"{address_line(match.get('address') or '', 'Account')}\n"
        f"It {side} {float(match.get('size') or 0):,.4f} {match.get('coin')} ({where}).\n"
        f"His size: {float(match.get('want_size') or 0):,.4f} ({basis}), "
        f"{100 * float(match.get('deviation') or 0):.3f}% away.\n"
        f"Strangers expected this close across every search this run: "
        f"{float(match.get('chance_any') or 0):.3f}.\n"
        f"{hl_line}\n"
        f"He sizes his hedges to his shorts, so a holding at his size against\n"
        f"his position is a fingerprint. It is one reading: check it against a\n"
        f"money link, a shared deposit address or his timing before trusting it.\n"
    )
    key = f"hedge_{match.get('key')}".lower()
    return _send_with_cooldown(key, 168, subject, body)


def alert_settled_wallet_new_payee(wallet: str, destination: str, payment: dict,
                                   hl_state: dict | None, severity: str) -> bool:
    """A wallet already believed to be his paid an address never seen before.

    The target's own L1 outbound alerts through the tracer and every cluster
    wallet's HL-native send through the explorer; his other L1 wallets had no
    tripwire at all. Gas and then size to a fresh wallet is how one is funded.
    CRITICAL when Hyperliquid already shows the new address in use (see
    `watchlist.novelty_severity`), HIGH otherwise.
    """
    subject = f"[EZEKIEL] {severity}: A Wallet Of His Paid An Address Never Seen Before"
    when = "unknown"
    try:
        if payment.get("last_ts"):
            when = datetime.fromtimestamp(int(payment["last_ts"]), tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        pass
    hl = hl_state or {}
    if hl.get("read_ok"):
        hl_line = (f"Hyperliquid at the new address: role {hl.get('role')}, account value "
                   f"${float(hl.get('account_value') or 0):,.0f}, born "
                   f"{hl.get('birth') or 'never funded'}, {hl.get('fills', 0)} recent fill(s)\n")
    else:
        hl_line = f"Hyperliquid at the new address: could not be read ({hl.get('error') or 'not asked'})\n"
    value = (f"${float(payment.get('usd') or 0):,.2f}"
             + (f" plus {payment['unvalued']} unpriced native payment(s)" if payment.get("unvalued") else ""))
    body = (
        f"{address_line(wallet, 'His wallet')}\n"
        f"{address_line(destination, 'New address')}\n"
        f"Paid: {value} in {payment.get('count')} payment(s) of "
        f"{', '.join(sorted(payment.get('assets') or [])) or 'unknown'} on "
        f"{', '.join(sorted(payment.get('chains') or [])) or 'unknown'}\n"
        f"Most recent: {when} (tx {payment.get('tx_hash') or 'n/a'})\n"
        f"{hl_line}\n"
        f"No cluster wallet has ever transacted with this address, and it is a quiet\n"
        f"EOA on the whole chain. Funding a fresh wallet looks exactly like this -\n"
        f"so does paying someone. Check it on Hyperliquid, then what it does next.\n"
    )
    key = f"settled_new_payee_{(wallet or '').lower()}_{(destination or '').lower()}"
    return _send_with_cooldown(key, 168, subject, body)


def alert_watchlist_change(wallet: str, changes: list, why: str | None = None) -> bool:
    """Fire when a watched wallet's state changes materially."""
    kinds = ", ".join(sorted({c.get("kind", "?") for c in changes}))
    subject = f"[EZEKIEL] HIGH: Watched Wallet Changed ({kinds})"
    lines = "\n".join(f"  - {c.get('kind')}: {c.get('detail')}" for c in changes)
    body = (
        f"{address_line(wallet, 'Watched wallet')}\n"
        f"Why it is watched: {why or '(not recorded)'}\n\n"
        f"WHAT CHANGED\n{lines}\n\n"
        f"A wallet emptying or going quiet is how a migration continues past\n"
        f"the wallet you are watching; a new agent or sub-account is a new\n"
        f"address it controls; a new withdrawal destination is an address to\n"
        f"compare against his own.\n"
    )
    # Keyed on the kinds, so a different change re-alerts and the same one does
    # not repeat every half hour.
    return _send_with_cooldown(f"watch_change_{wallet.lower()}_{kinds}", 24, subject, body)


def alert_same_hand(wallet: str, result: dict) -> bool:
    """Notify only when a separately validated promotion policy permits it."""
    if result.get('promotable') is not True:
        return False
    subject = "[EZEKIEL] HIGH: Leading Trade-Timing Pattern to Investigate"
    body = (
        f"{address_line(wallet, 'Wallet')}\n"
        f"Paired decisions: {result.get('pairs')} (excess over shifted controls "
        f"{result.get('excess'):+.2f})\n"
        f"Leads or ties the target: {result.get('lead_share'):.0%}\n"
        f"Median lag: {result.get('median_lag_min')} min\n"
        f"Coins: {', '.join(result.get('coins') or [])[:200]}\n\n"
        f"Timing can reflect common news, shared signals or execution software.\n"
        f"Review independent funding and protocol observations. This pattern\n"
        f"does not establish common ownership.\n"
    )
    return _send_with_cooldown(f"same_hand_{wallet.lower()}", 72, subject, body)


def alert_vault_led(vault: str, leader: str, name: str | None, tvl) -> bool:
    subject = "[EZEKIEL] HIGH: A Cluster Wallet Leads a Hyperliquid Vault"
    body = (
        f"{address_line(vault, 'Vault')}\n"
        f"{address_line(leader, 'Leader')}\n"
        f"Name: {name or '(none)'}\nTVL: {tvl}\n\n"
        f"A vault he leads is a tradeable address of his that never appears as a\n"
        f"counterparty in fills or ledgers.\n"
    )
    return _send_with_cooldown(f"vault_led_{vault.lower()}", 168, subject, body)


def alert_cluster_subaccount(link: dict, detail: dict) -> bool:
    """A sub-account on either side of a cluster wallet: a Hyperliquid address
    of his, or the account he is a sub-account of.

    CRITICAL: Hyperliquid only lets a master create a sub-account, so this is
    an act of control declared by the venue itself, not an inference — and a
    sub-account is an address the owner can copy directly.
    """
    subject = "[EZEKIEL] CRITICAL: Sub-Account Linked To His Wallets"
    value = detail.get("account_value")
    body = (
        f"{address_line(link['address'], 'Sub-account')}\n"
        f"{address_line(link['linked_to'], 'Master')}\n"
        f"Name: {detail.get('name') or '(none)'}\n"
        f"Account value: {'unknown' if value is None else f'${value:,.2f}'}\n\n"
        f"Hyperliquid lets only a master create a sub-account, so the two are one\n"
        f"operator. If the master is his, the sub-account is a tradeable address of\n"
        f"his; if the sub-account is his, the master is. Check its book now.\n"
    )
    return _send_with_cooldown(f"hl_subaccount_{link['address'].lower()}", 168, subject, body)


def alert_cluster_referral(link: dict) -> bool:
    """A quiet referral code joining a wallet to a cluster wallet.

    HIGH, not CRITICAL: a code is chosen by whoever types it, so it is an
    association rather than control. Only codes with few users reach here.
    """
    subject = "[EZEKIEL] HIGH: Referral Link To His Wallets"
    body = (
        f"{address_line(link['address'], 'Referred')}\n"
        f"{address_line(link['linked_to'], 'Referrer')}\n"
        f"Accounts on this code: {link.get('code_accounts')}\n\n"
        f"A second account of his is the obvious one to refer — the rebate is free\n"
        f"money — and a code this few accounts use is not a public one.\n"
    )
    return _send_with_cooldown(
        f"hl_referral_{link['address'].lower()}_{link['linked_to'].lower()}", 168, subject, body)


def alert_name_hit(address: str, name: str, source: str) -> bool:
    subject = "[EZEKIEL] HIGH: Naming-Family Match on Hyperliquid"
    body = (
        f"A human-chosen {source} name matches the target's known naming family.\n\n"
        f"{address_line(address, 'Address')}\nName: {name}\n\n"
        f"A name is a reason to look, never a conclusion: check the roster and\n"
        f"the identity report for this address.\n"
    )
    return _send_with_cooldown(f"name_{address.lower()}", 168, subject, body)


def alert_new_dex(wallet: str, fresh: list, known: list) -> bool:
    """Fire when the target opens a book on a HIP-3 dex he has never traded.

    This is what a migration INSIDE Hyperliquid looks like: no L1 trace, no
    transfer, no new address — the same account simply trading somewhere the
    owner is not watching. He has used exactly one dex (`xyz`) out of the ten
    the venue lists, so a second one is a change of venue by the person this
    project exists to follow, and the owner copy-trades by hand and would see
    nothing.

    CRITICAL: this is an observed act by HIM, not an inference about a
    stranger.
    """
    if not fresh:
        return False
    names = ", ".join(sorted(fresh))
    subject = f"[EZEKIEL] CRITICAL: Target Opened A Book On A New Dex ({names})"
    body = (
        f"The target now holds a position on a HIP-3 dex he has never traded.\n\n"
        f"{address_line(wallet, 'Wallet')}\n"
        f"New dex: {names}\n"
        f"Previously: {', '.join(sorted(known)) or 'none recorded'}\n\n"
        f"A migration inside Hyperliquid leaves no L1 trace and moves no funds\n"
        f"between addresses — the account just starts trading somewhere else.\n"
        f"Check the new venue's book now; a copy-trader following only his old\n"
        f"markets is already following a dead book.\n"
    )
    return _send_with_cooldown(f"new_dex_{'_'.join(sorted(fresh))}", 168, subject, body)


def alert_referral_change(wallet: str, changes: list[dict]) -> bool:
    """Fire when a cluster wallet's referral state moves: a code created, an
    account referred through it, or the wallet itself referred by someone.

    A referred account is an address the wallet's owner chose to link to
    himself — a second account of his is the obvious one to refer, since the
    rebate is free money. HIGH rather than CRITICAL: it names addresses to
    check, it is not yet a contact with a wallet believed to be his.
    """
    if not changes:
        return False
    lines = []
    for c in changes:
        kind = c.get("kind")
        if kind == "referral_code":
            after = c.get("after") or {}
            before = c.get("before") or {}
            lines.append(f"Referral code: {before.get('stage')}/{before.get('code') or '-'} -> "
                         f"{after.get('stage')}/{after.get('code') or '-'}")
        elif kind == "referred_account":
            lines.append(f"Referred account: {address_line(c.get('address') or '', 'Account')} "
                         f"(cumulative volume {c.get('cum_vlm') or 'n/a'})")
        elif kind == "referred_by":
            lines.append(f"Referred by: {address_line(c.get('referrer') or '', 'Referrer')}")
        else:
            lines.append(f"{kind}: {c}")
    subject = "[EZEKIEL] HIGH: Referral State Changed On A Cluster Wallet"
    body = (
        "The referral state of a cluster wallet moved. A referral code is a\n"
        "human-chosen label, and every account referred through it is an address\n"
        "its owner chose to link to himself.\n\n"
        f"{address_line(wallet, 'Wallet')}\n\n"
        + "\n".join(lines) + "\n\n"
        "Put every referred account to Hyperliquid at once (identity, agents,\n"
        "sub-accounts, fills). An account he referred is a lead until shown\n"
        "otherwise; one that also matches him on any other vector is his.\n"
    )
    return _send_with_cooldown(f"referral_change_{(wallet or '').lower()}", 24, subject, body)


def alert_target_gained_agent(agent: str, name: str | None) -> bool:
    """Fire when the target authorises an agent he did not have before.

    An agent is a new address he controls. Measured 2026-09-10 he had none, so
    the first one appearing is worth knowing about immediately - it is both a new
    address to watch and a possible precursor to moving accounts.
    """
    subject = "[EZEKIEL] CRITICAL: Target Authorised A New Agent Wallet"
    body = (
        f"The target has authorised an agent address he did not have before."
        f"{chr(10)}{chr(10)}"
        f"{address_line(agent, 'Agent')}{chr(10)}"
        f"Label: {name or '(none)'}{chr(10)}{chr(10)}"
        f"An agent trades on the account's behalf, so this is a NEW address under "
        f"his control.{chr(10)}"
        f"If any other account authorises the same agent, those accounts are the "
        f"same person.{chr(10)}"
    )
    return _send_with_cooldown(f"target_agent_{agent.lower()}", 168, subject, body)



def alert_hyperevm_activation(wallet: str, label: str, nonce: int,
                              previous_nonce: int) -> bool:
    """Fire when a wallet that had never transacted on HyperEVM starts to.

    HyperEVM is reachable from HyperCore without ever touching L1, and its public
    RPC caps log queries at 1000 blocks against ~1s blocks — so once funds move
    there, following them after the fact is not viable. The nonce going above
    zero is the moment worth catching, and it costs one request to watch.

    The target sent $23,000,000 to the USDC system address between 2026-06-12
    and 2026-08-28 while his own HyperEVM nonce stayed 0. If that changes, he has
    begun acting on a chain this project cannot reconstruct in arrears.
    """
    subject = "[EZEKIEL] CRITICAL: HyperEVM Activity Began"
    body = (
        f"{label} has sent its first transaction(s) on HyperEVM.\n\n"
        f"{address_line(wallet, 'Wallet')}\n"
        f"Transactions sent: {previous_nonce} -> {nonce}\n\n"
        f"Why this matters: HyperEVM is reachable from Hyperliquid without any\n"
        f"L1 footprint, and the public RPC limits log queries to 1000 blocks\n"
        f"against roughly one-second blocks — history cannot be reconstructed\n"
        f"after the fact. Funds moved there are followed from now, or not at all.\n\n"
        f"Action: check this address on a HyperEVM explorer and identify where it\n"
        f"sent funds.\n"
    )
    return _send_with_cooldown(f"hyperevm_active_{wallet.lower()}", 72, subject, body)


def alert_deposit_correlation(candidate: str, confidence: float, deposit_usd: float,
                              exit_usd: float, gap_hours: float, exit_source: str,
                              via: str | None = None) -> bool:
    """Fire when a target exit re-appears as a fresh HL deposit (re-linked
    across a CEX/cross-chain gap by amount + timing). `via` names the route
    the deposit took: the Arbitrum bridge, or Circle's CCTP from any chain."""
    subject = "[EZEKIEL] CRITICAL: Deposit/Withdrawal Correlation — Possible Re-entry Wallet"
    route = {"bridge": "through the Arbitrum bridge", "cctp": "through Circle (CCTP)"}.get(via)
    body = (
        f"A wallet deposited to Hyperliquid an amount closely matching a target exit,\n"
        f"shortly after — consistent with cashing out and re-entering on a fresh wallet.\n\n"
        f"{address_line(candidate, 'Candidate Wallet')}\n"
        + (f"Deposit route: {route}\n" if route else "")
        +         f"Correlation Confidence: {confidence:.0%}\n"
        f"Target exit: ${exit_usd:,.2f} ({exit_source})\n"
        f"This deposit: ${deposit_usd:,.2f}\n"
        f"Gap: {gap_hours:.1f} hours\n\n"
        f"This bridges the CEX gap a sophisticated migrator uses. It is being scanned\n"
        f"behaviorally — check the Recovery page.\n"
    )
    return _send_with_cooldown(f"correlation_{candidate.lower()}", 48, subject, body)


def alert_xyz_signature_match(candidate: str, shared_markets: list, score: float,
                              rarity_description: str = "") -> bool:
    """Fire when a wallet shares HIP-3 markets that MEASUREMENT classifies as rare.

    Callers must pass only markets from calibration.rare_markets(). The subject
    previously asserted "Same Rare HIP-3 Markets" for anything named `xyz:`, which
    made xyz:BRENTOIL — traded by ~26% of scanned wallets — look conclusive.
    """
    subject = "[EZEKIEL] HIGH: Shared Rare HIP-3 Markets (measured)"
    body = (
        f"A wallet shares HIP-3 markets with the target that the rolling rarity\n"
        f"calibration classifies as rare. Rarity is measured against the wallets\n"
        f"this scanner fingerprints, not assumed from the market name.\n\n"
        f"{address_line(candidate, 'Candidate Wallet')}\n"
        f"Rare shared markets: {', '.join(shared_markets[:8])}\n"
        f"Measured rarity: {rarity_description or 'see scan evidence'}\n"
        f"Behavioral similarity: {score:.0%}\n\n"
        f"This wallet also cleared the standard disposition checks (threshold,\n"
        f"percentile gate, persistence, style vetoes) and carries independent\n"
        f"corroboration — a shared market alone never triggers this alert.\n"
    )
    return _send_with_cooldown(f"xyz_sig_{candidate.lower()}", 48, subject, body)


def alert_linkage_match(candidate: str, reasons: list, score: float) -> bool:
    """Fire when L1 clustering (shared funder / address reuse) links a candidate."""
    subject = "[EZEKIEL] CRITICAL: On-Chain Linkage — Shared Funder / Address Reuse"
    reason_lines = "\n".join(f"  - {r}" for r in reasons)
    body = (
        f"On-chain clustering links a behavioral candidate to the target.\n"
        f"Address reuse is the highest-confidence heuristic in chain analysis.\n\n"
        f"{address_line(candidate, 'Candidate Wallet')}\n"
        f"Behavioral similarity: {score:.0%}\n"
        f"Linkage evidence:\n{reason_lines}\n"
    )
    return _send_with_cooldown(f"linkage_{candidate.lower()}", 72, subject, body)


def alert_risk_level(score: float, level: str, factors: list, wallet: str | None) -> bool:
    """Fire when the unified migration risk level rises into ELEVATED/CRITICAL."""
    # risk.py speaks LOW/GUARDED/ELEVATED/CRITICAL; the ROUTER speaks
    # CRITICAL/HIGH/INFO, and the token in this subject is the routing key.
    # Interpolating the risk level straight in produced an ELEVATED subject,
    # which `_severity_of` cannot read — so the alert was gated out of ntfy and
    # out of the GitHub fallback, fell through to email (which has never
    # delivered), and then counted as a health-bearing FAILURE. Measured live
    # 2026-09-12: it fired twice that morning, reached nobody both times, and
    # left the dashboard announcing ALERTING IS DOWN while every CRITICAL that
    # day arrived on ntfy in seconds. The level itself still names itself in
    # the subject, so nothing is lost by mapping the severity.
    severity = "CRITICAL" if level == "CRITICAL" else "HIGH"
    subject = f"[EZEKIEL] {severity}: Migration Risk {level} {score:.0f}/100"
    factor_lines = "\n".join(f"  +{f['points']} {f['label']}" for f in factors[:8])
    body = (
        f"Unified migration risk has risen to {level} ({score:.0f}/100).\n\n"
        f"Contributing signals:\n{factor_lines}\n"
    )
    if wallet:
        body += f"\n{address_line(wallet, 'Strongest lead')}\n"
    body += "\nCheck the Recovery page.\n"
    return _send_with_cooldown(f"risk_{level.lower()}", 12, subject, body)


def _edge_value(edge: dict) -> str:
    """An edge value for an alert body, or "unvalued" when we do not know.

    Never a dollar zero for an unpriced edge. The substrate now keeps
    transfers of tokens we do not price, and rendering an unknown as zero
    would tell the operator the movement was worthless when what we mean is
    that we cannot say - rule 6, in the one place a human actually reads.
    """
    usd = edge.get("amount_usd")
    if usd is None:
        asset = edge.get("asset") or "token"
        return f"{asset} (unvalued)"
    return f"${float(usd):,.2f}"


def alert_transfer_graph_discovery(node: dict, trigger_reasons: list,
                                   edges: list) -> bool:
    """Fire on a meaningful transfer-graph discovery.

    Carries the complete audit trail — full path, every transfer with amount and
    timestamp and reference, the classification and the specific evidence — so the
    conclusion can be checked rather than trusted.
    """
    wallet = node["wallet"]
    cls = node["classification"]
    conf = node["confidence"]

    severity = discovery_severity(cls)
    subject = f"[EZEKIEL] {severity}: {cls.replace('_', ' ').title()} ({conf:.0%} confidence)"

    path = address_path(node.get("path") or [wallet])
    reasons = "\n".join(f"  - {r}" for r in node.get("confidence_reasons", [])) or "  (none)"
    triggers = "\n".join(f"  - {r}" for r in trigger_reasons) or "  (none)"

    edge_lines = [
        f"  {_edge_time(e) or 'unknown time'}  "
        f"{e.get('chain')}/{e.get('asset')}  "
        f"{_edge_value(e)}\n"
        f"      {e.get('src')} -> {e.get('dst')}\n"
        f"      ref: {e.get('ref') or 'n/a'}  via: {e.get('discovery_source')}"
        for e in edges[:15]
    ]
    edges_txt = "\n".join(edge_lines) or "  (no transfer detail)"
    more = f"\n  ... and {len(edges) - 15} further transfer(s)" if len(edges) > 15 else ""

    totals = node.get("totals", {})
    body = (
        f"{address_line(wallet, 'Wallet')}\n"
        f"Classification: {cls}\n"
        f"Linkage confidence: {conf:.0%}\n"
        f"Hops from target: {node.get('depth')}\n"
        f"First seen: {node.get('first_seen')}\n"
        f"Last seen:  {node.get('last_seen')}\n\n"
        f"WHY THIS ALERTED NOW\n{triggers}\n\n"
        f"RELATIONSHIP PATH\n{path}\n\n"
        f"EVIDENCE\n{reasons}\n\n"
        f"FLOWS\n"
        f"  Received from target: ${float(totals.get('received_from_target_usd', 0)):,.2f}\n"
        f"  Sent to target:       ${float(totals.get('sent_to_target_usd', 0)):,.2f}\n"
        f"  Transfers observed:   {totals.get('edge_count', 0)}\n\n"
        f"TRANSFERS\n{edges_txt}{more}\n\n"
    )
    if cls == "CORRELATION_LEAD":
        body += ("NOTE: no transfer between this wallet and the target was observed. The\n"
                 "link is an amount-and-timing match across a gap, which is a lead to\n"
                 "review and much weaker than an observed transfer.\n\n")
    elif cls in ("DIRECT_RECIPIENT", "OPERATIONAL_COUNTERPARTY"):
        body += ("NOTE: a transfer relationship is NOT proof of common ownership. This\n"
                 "wallet is recorded as a lead for review, not identified as the target.\n\n")
    body += "Full graph and paths: Recovery page -> Transfer Graph.\n"

    # Keyed on wallet + classification + confidence band, so a strengthened
    # finding re-alerts while a re-scan of unchanged state does not.
    band = int(conf * 10)
    return _send_with_cooldown(f"tg_{wallet.lower()}_{cls}_{band}", 48, subject, body)


def alert_collection_stale(age_minutes: float | None, threshold_minutes: float) -> bool:
    """Fire when data collection itself has stopped. This is the failure the rest
    of the alerting cannot detect — every other alert requires the collector to
    be running."""
    age_desc = f"{age_minutes:.0f} minutes" if age_minutes is not None else "unknown"
    subject = "[EZEKIEL] CRITICAL: Data Collection Has Stalled"
    body = (
        f"No new data has been collected for {age_desc} "
        f"(alert threshold: {threshold_minutes:.0f} minutes).\n\n"
        f"While collection is down the system cannot detect a migration, and "
        f"Hyperliquid serves only ~2000 recent entries per endpoint, so a long "
        f"enough gap would put older activity beyond reach.\n\n"
        f"Check: GitHub Actions tab -> 'Collect Trading Data' workflow.\n"
        f"Note: this repo's schedule is heavily throttled by GitHub (~14.9 runs/day "
        f"against a 15-minute request), so gaps of a few hours are normal; this "
        f"alert only fires past {threshold_minutes:.0f} minutes.\n"
        f"Common causes: exhausted Actions minutes, revoked workflow write "
        f"permissions, or a job failing before its commit step.\n"
    )
    return _send_with_cooldown("collection_stale", 24, subject, body)


def alert_account_value_drop(current: float, previous: float, drop_pct: float,
                             components: dict | None = None) -> bool:
    """Fire when the WHOLE account falls sharply.

    The breakdown is in the body because the previous version of this alert
    read the perp margin summary alone and announced a "52% drop — possible
    liquidation" on 2026-09-11 when he had moved money from perp to spot and
    bridged $7M to HyperEVM, with total equity flat. Naming where the value
    sits is what separates a liquidation from a transfer at a glance.
    """
    # HIGH, not "WARNING": an unroutable severity reaches no channel while still
    # counting as a failure, so this alert could never have arrived. HIGH rather
    # than CRITICAL because the cause is an inference — the previous version
    # announced a "52% drop — possible liquidation" on 2026-09-11 when he had
    # simply moved money from perp to spot, which is why the breakdown is in the
    # body.
    subject = f"[EZEKIEL] HIGH: Account Value Drop {drop_pct:.0%} — Possible Liquidation"
    breakdown = ""
    if components:
        def _fmt(v):
            return f"${v:,.2f}" if isinstance(v, (int, float)) else "unreadable"
        breakdown = (
            f"\nWhere the value sits now:\n"
            f"  Perp:      {_fmt(components.get('perp'))}\n"
            f"  HIP-3:     {_fmt(components.get('hip3'))}\n"
            f"  Spot USDC: {_fmt(components.get('spot_usdc'))}\n"
            f"  (plus {components.get('spot_other_tokens', 0)} non-USDC spot token(s), "
            f"not valued)\n")
    body = (
        f"The target wallet's total account value has dropped significantly.\n\n"
        f"Previous: ${previous:,.2f}\n"
        f"Current:  ${current:,.2f}\n"
        f"Change:   -{drop_pct:.1%}\n"
        f"{breakdown}\n"
        f"This may indicate a large loss, liquidation, or withdrawal. Money moved\n"
        f"between perp and spot is NOT a drop and no longer fires this alert.\n"
        f"A trader who has been wiped may migrate to a fresh wallet — monitor Recovery page.\n"
    )
    return send_alert(subject, body)
