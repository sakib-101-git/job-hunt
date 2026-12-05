"""The notification outbox (brief §6.9): one pending row per new match at or
above the user's minimum score.

`notifications` is unique per (user, job fingerprint), so a job seen on two
boards, or matched again by an overlapping run, is queued once. Seeded jobs
(a source's first run) and users who paused, blocked the bot or deleted their
data get no rows.

A user's backfill (brief §6.10) lasts until `backfill_top_n` notifications
have been queued for them. Until then each run queues only their best new
matches, up to what is left of that number, seeded jobs included, whether the
user's backfill job or a scheduled run scores them. The rest stay stored as
matches and are never queued, so a new user is not flooded. Matches below the
user's minimum score are never queued and so never end the backfill: a first
run that finds only weak matches, or the facts of a source's first (seeded)
jobs arriving over several runs, still reaches the user.
"""

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime

from jobhunt.db import Database, Statement, timestamp
from jobhunt.score.matching import NewMatch

_QUEUE = """
INSERT INTO notifications (match_id, user_id, job_id, fingerprint, created_at)
SELECT m.id, m.user_id, m.job_id, j.fingerprint, ?1
FROM matches m
JOIN jobs j ON j.id = m.job_id
JOIN users u ON u.id = m.user_id
JOIN user_prefs p ON p.user_id = m.user_id
WHERE m.id = ?2
  AND u.status = 'active'
  AND m.score >= p.min_score
  AND (?3 OR COALESCE(json_extract(j.gates_json, '$.seeded'), 0) = 0)
ON CONFLICT DO NOTHING
RETURNING id
"""


async def backfill_left(
    db: Database, top_n: int, user_ids: Collection[int] | None = None
) -> dict[int, int]:
    """Users still in their backfill: {user id: notifications left to queue}."""
    rows = await db.query(
        "SELECT p.user_id,"
        " (SELECT COUNT(*) FROM notifications n WHERE n.user_id = p.user_id) AS queued"
        " FROM user_prefs p"
    )
    left = {int(str(row["user_id"])): top_n - int(str(row["queued"])) for row in rows}
    wanted = set(left) if user_ids is None else set(user_ids)
    return {user: n for user, n in left.items() if n > 0 and user in wanted}


def split_backfill(
    matches: Sequence[NewMatch], left: Mapping[int, int]
) -> tuple[list[NewMatch], list[NewMatch]]:
    """(regular matches, the best `left[user]` of each backfill user's)."""
    regular = [m for m in matches if m.user_id not in left]
    backfill: list[NewMatch] = []
    for user_id in sorted(left):
        mine = [m for m in matches if m.user_id == user_id]
        backfill += sorted(mine, key=lambda m: (-m.score, m.match_id))[: left[user_id]]
    return regular, backfill


async def enqueue(
    db: Database, matches: Sequence[NewMatch], now: datetime, *, include_seeded: bool = False
) -> Counter[str]:
    if not matches:
        return Counter()
    stamp, seeded = timestamp(now), int(include_seeded)
    results = await db.batch([Statement(_QUEUE, (stamp, m.match_id, seeded)) for m in matches])
    queued = sum(1 for result in results if result.rows)
    return Counter({"queued": queued, "not queued": len(matches) - queued})


async def queue_matches(
    db: Database,
    matches: Sequence[NewMatch],
    left: Mapping[int, int],
    now: datetime,
) -> Counter[str]:
    """Queue new matches: the regular ones, then each backfill user's best."""
    regular, backfill = split_backfill(matches, left)
    counts = await enqueue(db, regular, now)
    backfilled = await enqueue(db, backfill, now, include_seeded=True)
    counts.update(backfilled)
    if backfilled["queued"]:
        counts["queued (backfill)"] = backfilled["queued"]
    beyond = len(matches) - len(regular) - len(backfill)
    if beyond:
        counts["not queued: beyond backfill"] += beyond
    return counts
