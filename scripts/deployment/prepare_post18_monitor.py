"""Apply to verified post17 monitor bytes BEFORE adding the next image pin and signing."""

from hashlib import sha256

POST17 = "27b1469249c780f366ab6b19e08542cedb70a8fd187943c76fcd38bcbe3b5653"


def prepare_monitor(source: bytes) -> bytes:
    if sha256(source).hexdigest() != POST17:
        raise ValueError("Expected the signed post17 monitor")
    # Reuse the exact event/aggregate registry, not cancellation semantics.
    start = source.index(b"    mapping = {", source.index(b"def expected_policy_cancellation"))
    registry = source[start:source.index(b"    if row[", start)]
    check = b"""
def explicit_private_refusal(row):
""" + registry + b"""
    mapping.update(CALENDAR_REMINDER="schedule", ALERT_DAILY_SUMMARY="alert_scope",
                   SCHOOL_HOMEWORK="school", POWER_OUTAGE_UPCOMING="power",
                   POWER_RESTORATION_UPCOMING="power", POWER_SCHEDULE_CHANGED="power")
    return (row["error"] == "telegram_recipient_refused"
            and mapping.get(row["event"]) == row["aggregate"]
            and row["dead"] and row["dispatch_started"] and row["attempts"] == 1
            and not row["delivered"] and not row["indeterminate"])


"""
    anchor = b"def identity_error_deltas("
    result = source.replace(anchor, check + anchor)
    anchor = b'        attempts += row["attempts"]'
    result = result.replace(anchor, b"""        if old is None and explicit_private_refusal(row):
            # One known negative response. Keep it in raw totals and in the audit.
            continue
""" + anchor)
    anchor = b"CASE WHEN last_error_code='school_holiday'"
    result = result.replace(anchor, b"""CASE WHEN last_error_code='telegram_recipient_refused'
        AND (claimed_at IS NOT NULL OR dispatch_started_at > dead_at
             OR ((payload ? 'telegram_chat_id' OR aggregate_type = 'alert_scope'
                  OR event_type IN ('LESSON_REMINDER','RETURN_TO_ACTIVE_LESSON'))
                 AND COALESCE(payload->>'telegram_chat_id','') !~ '^[1-9][0-9]*$'))
        THEN 'invalid_refusal' WHEN last_error_code='school_holiday'""")
    compile(result, "monitor.py", "exec")
    return result
