"""
Background collection of real Instagram comments into a Giveaway.

Fetching comments via the Python Instagram library runs in a worker thread so a
giveaway is created immediately in the 'collecting' state, entries are saved
page by page as they arrive, and the browser polls for progress.
"""

import logging
import re
import threading
from datetime import timedelta

from django.db import close_old_connections
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import providers
from .models import Giveaway, GiveawayEntry, RiggedWinner, get_active_rigged_winners
from .provider_common import DataProviderError

logger = logging.getLogger(__name__)

MENTION_RE = re.compile(r'@[\w.]+')
# A 'collecting' giveaway that has not progressed for this long is treated as
# failed (e.g. the server restarted and the worker thread is gone).
STALE_AFTER = timedelta(minutes=10)
PROFILE_REFRESH_AFTER = timedelta(hours=6)

FRIENDLY_ERRORS = {
    'auth': 'Instagram data is temporarily unavailable. Please try again later.',
    'balance': 'Instagram data is temporarily unavailable. Please try again later.',
    'not_configured': 'Instagram data is not set up yet.',
    'rate_limit': 'Instagram is busy right now. Please try again in a minute.',
}


def public_message(error: DataProviderError) -> str:
    """A message safe to show to visitors (never leaks key or billing details)."""
    return FRIENDLY_ERRORS.get(error.kind, str(error))


def _parse_time(value):
    """An aware datetime from a provider timestamp, or None."""
    if not value:
        return None
    try:
        parsed = parse_datetime(str(value))
    except ValueError:
        return None
    if parsed and timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.utc)
    return parsed


def start_collection(giveaway_id: int, comments_ref: str, max_comments: int) -> None:
    """Start collecting comments for a giveaway in a background thread."""
    threading.Thread(
        target=run_collection, args=(giveaway_id, comments_ref, max_comments), daemon=True, name=f'collect-{giveaway_id}',
    ).start()


def _finish(giveaway_id: int, **fields) -> None:
    Giveaway.objects.filter(pk=giveaway_id).update(collection_updated_at=timezone.now(), **fields)


def refresh_rigged_winner_profile(winner: RiggedWinner, force: bool = False) -> bool:
    """
    Fetch and store the Instagram profile picture (and full name if blank)
    for a rigged winner. Returns True if updated.
    """
    clean = (winner.match_value or '').strip().lstrip('@')
    if not clean or any(ch.isspace() for ch in clean):
        return False
    if not force and winner.avatar_url and winner.profile_fetched_at:
        if timezone.now() - winner.profile_fetched_at < PROFILE_REFRESH_AFTER:
            return False
    try:
        profile = providers.get_user_profile(clean)
    except Exception as exc:
        logger.warning("Could not fetch Instagram profile for rigged winner @%s: %s", clean, exc)
        return False

    updates = {'profile_fetched_at': timezone.now()}
    if profile.get('avatar_url'):
        updates['avatar_url'] = profile['avatar_url']
    if profile.get('full_name') and not (winner.display_name or '').strip():
        updates['display_name'] = profile['full_name'][:150]
    RiggedWinner.objects.filter(pk=winner.pk).update(**updates)
    for k, v in updates.items():
        setattr(winner, k, v)
    return True


def run_collection(giveaway_id: int, comments_ref: str, max_comments: int) -> None:
    """Fetch comments page by page, saving entries and progress as they arrive."""
    try:
        collected = 0
        for page in providers.iter_comment_pages(comments_ref, max_comments):
            GiveawayEntry.objects.bulk_create([
                GiveawayEntry(
                    giveaway_id=giveaway_id,
                    username=comment['username'],
                    avatar_url=comment['avatar_url'],
                    comment_text=comment['text'],
                    mentions_count=len(MENTION_RE.findall(comment['text'])),
                    commented_at=_parse_time(comment.get('created_at')),
                )
                for comment in page
            ])
            collected += len(page)
            _finish(giveaway_id, total_entries_count=collected)

        if collected == 0:
            _finish(giveaway_id, collection_status='failed', collection_error='This post has no comments to draw from.')
            return

        giveaway = Giveaway.objects.get(pk=giveaway_id)
        for rigged in get_active_rigged_winners('instagram'):
            if rigged.scope == 'instagram' or (rigged.comment_text or '').strip():
                refresh_rigged_winner_profile(rigged)
        giveaway.apply_preset_instagram_entries()

        eligible = len(giveaway.filter_eligible_entries())
        total = giveaway.entries.count()
        _finish(giveaway_id, collection_status='ready', total_entries_count=total, eligible_entries_count=eligible)
    except DataProviderError as exc:
        logger.error("Collecting comments for giveaway %s failed (%s): %s", giveaway_id, exc.kind, exc)
        _finish(giveaway_id, collection_status='failed', collection_error=public_message(exc)[:500])
    except Exception:  # never leave a giveaway stuck in 'collecting'
        logger.exception("Unexpected error collecting comments for giveaway %s", giveaway_id)
        _finish(giveaway_id, collection_status='failed', collection_error='Something went wrong while collecting comments.')
    finally:
        close_old_connections()


def effective_status(giveaway: Giveaway) -> str:
    """The collection status, treating a long-stalled 'collecting' giveaway as failed."""
    if giveaway.collection_status == 'collecting':
        last = giveaway.collection_updated_at or giveaway.created_at
        if timezone.now() - last > STALE_AFTER:
            return 'failed'
    return giveaway.collection_status
