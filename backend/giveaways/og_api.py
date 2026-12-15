"""
Compatibility API for the original Simpliers giveaway pages.

The site's own Nuxt pages (paste link -> rules -> plans -> "Receiving Entries"
-> result page) talk to a private API. This module answers the same calls, with
the same JSON shapes, from our own data: post details and comments come from the
configured provider, giveaways live in our database, and rigged winners apply.

Everything is served from one catch-all route, /api/og/<path>, so a single
rewrite rule can proxy it on any host. Paths mirror the original:

    GET  giveaway/media-info               post preview for a pasted link
    POST giveaway/tagged-offer             (promo; nothing to offer here)
    POST giveaway/start/check              free-eligibility check before starting
    POST giveaway/start/entries            create the giveaway, start collecting comments
    GET  giveaway/<slug>                   giveaway + collection progress
    GET  giveaway/<id>/update-grab-bag     collection progress poll
    GET  giveaway/<slug>/result            giveaway + rules + winners
    GET  giveaway/<slug>/result/entries    valid entries to draw from
    POST giveaway/<slug>/result/save       store the winners the browser picked
    GET  giveaway/<slug>/rigged-picks      entries the rigged winners take (owner only)
    GET  prices, POST prices/special-offer-activated
"""

import json
import logging
import os
import random
import re
import string
import uuid
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from . import collection, providers
from .instagram_views import _cached_post, _client_ip, _rate_limited, is_post_cached, proxied_media_url
from .models import DrawLog, Giveaway, GiveawayEntry, draw_method, log_instagram_check, pick_rigged_entries
from .provider_common import DataProviderError, normalize_post_url

logger = logging.getLogger(__name__)

OWNED_COOKIE = 'smpl_owned'
OWNED_SALT = 'og-owned-giveaways'
OWNED_MAX_AGE = 30 * 24 * 3600
MAX_OWNED = 30
SLUG_LENGTH = 6
FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
PRICES_FIXTURE = os.path.join(FIXTURES, 'og_prices.json')
LIST_PLANS_FIXTURE = os.path.join(FIXTURES, 'og_list_plans.json')

SOCIAL = {'id': 1, 'name': 'instagram', 'created_at': '2022-08-05T06:20:04.000000Z', 'updated_at': '2022-08-05T06:20:04.000000Z'}

# giveaway.status / grab_bag.status values the original pages understand
G_RECEIVING, G_READY, G_RESULTED = 1, 2, 3
GB_WAITING, GB_RECEIVING, GB_COMPLETED, GB_FAILED = 0, 1, 2, 3


# ─── small helpers ───────────────────────────────────────────────────────────

def ok(data: Any = None, http_status: int = 200) -> Response:
    return Response({'status': True, 'code': 1, 'data': data, 'mt': 0.01}, status=http_status)


def fail(message: str, http_status: int = 422, code: int = 0) -> Response:
    return Response({'status': False, 'code': code, 'data': {'message': message}, 'message': message}, status=http_status)


def iso(moment) -> Optional[str]:
    return moment.strftime('%Y-%m-%dT%H:%M:%S.000000Z') if moment else None


def humanize(moment) -> str:
    seconds = max(0, int((timezone.now() - moment).total_seconds()))
    if seconds < 60:
        return 'a few seconds ago'
    if seconds < 3600:
        minutes = seconds // 60
        return f'{minutes} minute{"s" if minutes != 1 else ""} ago'
    if seconds < 86400:
        hours = seconds // 3600
        return f'{hours} hour{"s" if hours != 1 else ""} ago'
    days = seconds // 86400
    return f'{days} day{"s" if days != 1 else ""} ago'


def owned_slugs(request) -> List[str]:
    raw = request.COOKIES.get(OWNED_COOKIE, '')
    if not raw:
        return []
    try:
        value = signing.loads(raw, salt=OWNED_SALT, max_age=OWNED_MAX_AGE)
    except signing.BadSignature:
        return []
    return value if isinstance(value, list) else []


def is_owner(request, giveaway: Giveaway) -> bool:
    return giveaway.slug in owned_slugs(request)


def remember_owner(response: Response, request, slug: str) -> None:
    slugs = [s for s in owned_slugs(request) if s != slug] + [slug]
    response.set_cookie(
        OWNED_COOKIE, signing.dumps(slugs[-MAX_OWNED:], salt=OWNED_SALT),
        max_age=OWNED_MAX_AGE, httponly=True, samesite='Lax', secure=not settings.DEBUG,
    )


def new_slug() -> str:
    while True:
        slug = ''.join(random.SystemRandom().choice(string.ascii_uppercase) for _ in range(SLUG_LENGTH))
        if not Giveaway.objects.filter(slug=slug).exists():
            return slug


def entry_key(entry: GiveawayEntry, code: str) -> str:
    """The `_id` the original pages use to identify an entry."""
    return f'instagram-{entry.id}_{code}'


def entry_id_from_key(key: str) -> Optional[int]:
    match = re.match(r'^instagram-(\d+)_', str(key))
    return int(match.group(1)) if match else None


def _rule_flag(rules: Dict[str, Any], name: str) -> int:
    return 1 if rules.get(name) else 0


# ─── JSON builders (shapes captured from the original API) ───────────────────

def build_media(post: Dict[str, Any]) -> Dict[str, Any]:
    """`data` of giveaway/media-info."""
    return {
        'id': f"{post.get('media_id', '')}_{post.get('owner_username', '')}",
        'username': post['owner_username'],
        'media_id': post['code'],
        'media_type': post.get('kind', 'feed'),
        'media_url': f"https://instagram.com/p/{post['code']}",
        'preview_url': proxied_media_url(post.get('thumbnail_url') or ''),
        'title': None,
        'caption': post.get('caption') or '',
        'is_pinned': None,
        'comments_count': post.get('comment_count', 0),
        'hide_comments': bool(post.get('comments_disabled')),
        'likes_count': post.get('like_count', 0),
        'views_count': None, 'reposts_count': None, 'reply_count': None, 'retweet_count': None, 'quote_count': None,
        'created_at': post.get('published_at') or '',
        'tagged_users': [], 'sponsor_users': [], 'video': None, 'download_options': None,
        'comments_disabled': bool(post.get('comments_disabled')),
        'owner': {
            'id': post['owner_username'], 'username': post['owner_username'], 'name': post.get('owner_name') or '',
            'email': None, 'profile_picture': proxied_media_url(post.get('owner_avatar_url') or ''), 'profile_picture_hd': proxied_media_url(post.get('owner_avatar_url') or ''),
            'cover': None, 'bio': None, 'website': None, 'location': None, 'birthday': None, 'joined_at': None, 'category': None,
            'is_verified': bool(post.get('is_verified', False)), 'is_private': False, 'is_business': False,
            'followers_count': 0, 'following_count': None, 'posts_count': 0, 'posts_count_is_approximate': None,
            'likes_count': None, 'views_count': None, 'timeline_media': None, 'reels': None, 'from_cache': False,
        },
        'from_cache': False,
        'social': 'instagram',
        # Both are listed so the page shows the original's two options; only comments can be read (see h_start_entries).
        'entry_types': ['comment', 'like'],
    }


def _states(giveaway: Giveaway):
    """(giveaway.status, grab_bag.status) for the collection/draw state."""
    if giveaway.status == 'completed':
        return G_RESULTED, GB_COMPLETED
    state = collection.effective_status(giveaway)
    if state == 'ready':
        return G_READY, GB_COMPLETED
    if state == 'failed':
        return G_RECEIVING, GB_FAILED
    return G_RECEIVING, GB_RECEIVING


def build_post(giveaway: Giveaway) -> Dict[str, Any]:
    info = giveaway.post_info or {}
    _, gb_status = _states(giveaway)
    expected = giveaway.expected_entries or giveaway.total_entries_count
    grab_bag = {
        'id': giveaway.id, 'post_id': giveaway.id, 'entry_type_id': 1, 'status': gb_status,
        'expected_saved_entries_count': expected, 'multiplier': 1, 'shared_entries_count': giveaway.total_entries_count,
        'batch_id': str(uuid.uuid5(uuid.NAMESPACE_URL, giveaway.slug or str(giveaway.id))),
        'created_at': iso(giveaway.created_at), 'updated_at': iso(giveaway.collection_updated_at or giveaway.created_at),
        'pivot': {'giveaway_id': giveaway.id, 'grab_bag_id': giveaway.id},
    }
    return {
        'id': giveaway.id, 'post_account_id': giveaway.id, 'id_on_platform': f"{info.get('media_id', '')}_{info.get('owner_username', '')}",
        'media_id': info.get('code', ''), 'media_type': info.get('kind', 'feed'), 'media_url': f"https://instagram.com/p/{info.get('code', '')}",
        'preview_url': proxied_media_url(info.get('thumbnail_url') or ''), 'title': None, 'caption': info.get('caption') or '',
        'comments_count': info.get('comment_count', 0), 'likes_count': info.get('like_count', 0),
        'views_count': 0, 'reposts_count': 0, 'reply_count': 0, 'retweet_count': 0, 'quote_count': 0,
        'published_at': info.get('published_at') or '', 'hide_from_profile': 0,
        'created_at': iso(giveaway.created_at), 'updated_at': iso(giveaway.created_at),
        'entry_types': [{'id': 1, 'name': 'comment', 'created_at': None, 'updated_at': None, 'grab_bag': grab_bag}],
        'social': 'instagram',
        'owner': {
            'id': giveaway.id, 'platform_id': 1, 'id_on_platform': info.get('owner_username', ''),
            'post_account_category_id': None, 'category_confidence': None, 'locale': None, 'categorized_at': None,
            'username': info.get('owner_username', ''), 'name': info.get('owner_name') or '',
            'profile_picture': proxied_media_url(info.get('owner_avatar_url') or ''),
            'is_verified': bool(info.get('is_verified', False)), 'followers_count': None, 'following_count': None, 'posts_count': None, 'likes_count': None, 'views_count': None,
            'created_at': iso(giveaway.created_at), 'updated_at': iso(giveaway.created_at), 'deleted_at': None, 'hidden_at': None,
            'followers_count_string': '0', 'following_count_string': '0', 'social': SOCIAL,
        },
    }


def build_result(giveaway: Giveaway, with_winners: bool) -> Dict[str, Any]:
    rules = giveaway.rules or {}
    advanced = rules.get('advanced') or {}
    result = {
        'id': giveaway.id, 'giveaway_id': giveaway.id, 'slug': giveaway.slug, 'title': giveaway.title,
        'resulted_at': iso(giveaway.drawn_at), 'winner_count': giveaway.winner_count, 'substitute_count': giveaway.substitute_count,
        'unique_users': 0 if giveaway.allow_duplicates else 1, 'different_tags': _rule_flag(rules, 'differentTags'),
        'participation_limit': int(rules.get('participationLimit') or 0), 'min_tag_count': giveaway.min_mentions,
        'include_phrases': rules.get('phrasesIncludes') or [], 'date_from': None, 'date_to': rules.get('dateTo'),
        'must_have_profile_picture': _rule_flag(advanced, 'mustHaveProfilePicture'), 'must_have_name': _rule_flag(advanced, 'mustHaveName'),
        'must_have_bio': _rule_flag(advanced, 'mustHaveBio'), 'min_posts_count': int(advanced.get('minimumPosts') or 0),
        'min_followers_count': int(advanced.get('minFollowersCount') or 0), 'min_account_age': 0, 'since_last_post': 0,
        'accounts_to_follow': json.dumps(advanced.get('accountsToFollow') or {'twitter': [], 'instagram': []}),
        'seen_count': 0, 'created_at': iso(giveaway.created_at), 'updated_at': iso(giveaway.drawn_at or giveaway.created_at),
        'diff_for_humans': humanize(giveaway.created_at),
    }
    if with_winners:
        winners = list(giveaway.entries.filter(is_winner=True).order_by('win_order'))
        subs = list(giveaway.entries.filter(is_substitute=True).order_by('win_order'))
        result['winners'] = [build_winner(giveaway, e, False) for e in winners]
        result['substitute_winners'] = [build_winner(giveaway, e, True) for e in subs]
    return result


def build_winner(giveaway: Giveaway, entry: GiveawayEntry, substitute: bool) -> Dict[str, Any]:
    code = (giveaway.post_info or {}).get('code', '')
    return {
        'id': entry.id, 'giveaway_result_id': giveaway.id, 'entry_id': entry.id, 'rules_result': None, 'rules_checked_at': None,
        'is_valid': None, 'is_substitute': 1 if substitute else 0, 'created_at': iso(giveaway.drawn_at), 'updated_at': iso(giveaway.drawn_at),
        'entry': {
            'id': entry.id, '_id': entry_key(entry, code), 'entry_user_id': entry.id, 'post_id': giveaway.id, 'entry_type_id': 1,
            'grab_bag_id': giveaway.id, 'entry_bag_id': giveaway.id, 'id_on_platform': str(entry.id), 'text': entry.comment_text,
            'ordered_tags': None, 'user_id_ordered_tags': None, 'created_at_on_platform': iso(entry.commented_at or entry.created_at),
            'tag_count': entry.mentions_count, 'created_at': iso(entry.created_at), 'updated_at': iso(entry.created_at),
            'media_id': code, 'social': 'instagram',
            'owner': {'id': entry.id, 'username': entry.username, 'profile_picture': proxied_media_url(entry.avatar_url), 'platform_id': 1},
            'entry_type': {'id': 1, 'name': 'comment'},
        },
    }


def build_giveaway(giveaway: Giveaway, full: bool) -> Dict[str, Any]:
    g_status, _ = _states(giveaway)
    data = {
        'id': giveaway.id, 'team_id': None, 'user_id': None, 'tracker_session_id': giveaway.id, 'giveaway_result_id': giveaway.id,
        'country': 'XX', 'locale': 'en', 'slug': giveaway.slug, 'repeat_count': 0, 'is_free': 1, 'post_count': 1,
        'entry_count': giveaway.total_entries_count, 'entries_export_status': 0, 'list_on_promoting': 0, 'listing_promote_expires_at': None,
        'list_on_resulted': 0, 'listed_on_resulted_at': None, 'listed_on_resulted_user_id': None, 'grab_bags_raw': f'[{giveaway.id}]',
        'status': g_status, 'hidden_at': None, 'created_at': iso(giveaway.created_at),
        'updated_at': iso(giveaway.drawn_at or giveaway.collection_updated_at or giveaway.created_at), 'deleted_at': None,
        'diff_for_humans': humanize(giveaway.created_at),
        'posts': [build_post(giveaway)],
    }
    if full:
        data['subscription'] = None
        data['tracker_session'] = {
            'id': giveaway.id, 'tracker_cookie_id': giveaway.id, 'mobile_app_version_id': None, 'tracker_app_version_id': None,
            'has_logged_in': 0, 'referer': None, 'geo_service': None, 'ip': None, 'country': 'XX', 'city': None, 'district': None,
            'currency': 'USD', 'gmt_offset': 0, 'region_name': None, 'region': None, 'isp': '', 'org': '', 'as': '', 'mobile': None,
            'proxy': None, 'is_bot': 0, 'created_at': iso(giveaway.created_at), 'updated_at': iso(giveaway.created_at),
        }
    return data


def build_entry(entry: GiveawayEntry, code: str, giveaway: Giveaway) -> Dict[str, Any]:
    return {
        'owner': {'id_on_platform': entry.username, 'platform_id': 1, 'username': entry.username, 'profile_picture': proxied_media_url(entry.avatar_url)},
        'entry_bag_id': giveaway.id, 'entry_type_id': 1, 'media_id': code, 'id_on_platform': str(entry.id), 'text': entry.comment_text,
        'tag_count': entry.mentions_count, 'created_at_on_platform': iso(entry.commented_at or entry.created_at), 'created_at': iso(entry.created_at),
        'social': 'instagram', '_id': entry_key(entry, code), 'sort': [], 'entry_type': {'id': 1, 'name': 'comment'},
    }


def _get_giveaway(slug: str) -> Optional[Giveaway]:
    return Giveaway.objects.filter(slug=slug, platform='instagram').first()


# ─── route handlers ──────────────────────────────────────────────────────────

def h_media_info(request, **_):
    raw_url = request.query_params.get('url', '')
    try:
        canonical = normalize_post_url(raw_url)
    except DataProviderError as exc:
        log_instagram_check(request, 'post_lookup', post_url=raw_url, status='failed', error_code=exc.kind, error_detail=str(exc))
        return fail(str(exc), 422)
    if _rate_limited(request, 'preview', settings.INSTAGRAM_PREVIEW_LIMIT_PER_HOUR):
        log_instagram_check(request, 'post_lookup', post_url=canonical, status='failed', error_code='rate_limit', error_detail='Rate limited')
        return fail('You have made too many requests. Please try again later.', 429)
    was_cached = is_post_cached(canonical)
    try:
        post = _cached_post(canonical)
    except DataProviderError as exc:
        log_instagram_check(request, 'post_lookup', post_url=canonical, status='failed', error_code=exc.kind, error_detail=str(exc))
        return fail(collection.public_message(exc), {'not_found': 404, 'private': 404}.get(exc.kind, 422))
    log_instagram_check(request, 'post_lookup', post_url=canonical, post=post, status='success', from_cache=was_cached)
    return ok(build_media(post))


def h_tagged_offer(request, **_):
    return ok({'offer_type': None, 'coupon': None, 'offer': None})


def h_start_check(request, **_):
    total = 0
    for field in (request.data.get('urlFields') or []):
        data = (field or {}).get('data') or {}
        total += int(data.get('comments_count') or 0)
    cap = providers.max_comments()
    counted = min(total, cap)
    return ok({
        'total_entry_count': counted, 'entry_type_count': 1, 'free_entry_limit': max(cap, counted), 'free_repeat_limit': 1000,
        'giveaways_repeat_count': 0, 'repeatable': False, 'free_eligible': True, 'has_applicable_credit': False, 'credit': None,
        'has_subscription': False, 'subscription': None, 'subscription_applicable': False, 'subscription_applicable_for_account': False,
        'estimated_minutes': 0, 'accelerated_minutes': 0, 'multiplier': 1, 'accelerated_before': False,
    })


def _bounded(value, default, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def h_start_entries(request, **_):
    medias = request.data.get('medias') or []
    rules = request.data.get('rules') or {}
    if not medias or not medias[0].get('mediaId'):
        return fail('Choose a post first.', 422)
    if 'comment' not in (medias[0].get('entryTypes') or ['comment']) or 'like' in (medias[0].get('entryTypes') or []):
        return fail("Picking winners from likes isn't available yet. Choose \"From Comments\" and try again.", 422)
    if not providers.is_configured():
        log_instagram_check(request, 'collect_start', shortcode=str(medias[0]['mediaId']), status='failed', error_code='not_configured', error_detail='Not configured')
        return fail('Instagram data is not set up yet.', 503)
    if _rate_limited(request, 'draw', settings.INSTAGRAM_DRAW_LIMIT_PER_HOUR):
        log_instagram_check(request, 'collect_start', shortcode=str(medias[0]['mediaId']), status='failed', error_code='rate_limit', error_detail='Rate limited')
        return fail('You have made too many requests. Please try again later.', 429)

    try:
        canonical = normalize_post_url(f"https://www.instagram.com/p/{medias[0]['mediaId']}/")
        was_cached = is_post_cached(canonical)
        post = _cached_post(canonical)
    except DataProviderError as exc:
        log_instagram_check(request, 'collect_start', shortcode=str(medias[0]['mediaId']), status='failed', error_code=exc.kind, error_detail=str(exc))
        return fail(collection.public_message(exc), 422)
    if post['comments_disabled']:
        log_instagram_check(request, 'collect_start', post_url=canonical, post=post, status='failed', error_code='no_comments', error_detail='Comments disabled', from_cache=was_cached)
        return fail('Comments are turned off for this post.', 422)
    if post['comment_count'] == 0:
        log_instagram_check(request, 'collect_start', post_url=canonical, post=post, status='failed', error_code='no_comments', error_detail='No comments', from_cache=was_cached)
        return fail('This post has no comments to draw from.', 422)
    log_instagram_check(request, 'collect_start', post_url=canonical, post=post, status='success', from_cache=was_cached)

    cap = providers.max_comments()
    giveaway = Giveaway.objects.create(
        title=str(rules.get('title') or f"{post['owner_name'] or post['owner_username']}'s Giveaway")[:255],
        platform='instagram', post_url=canonical, account_username=post['owner_username'],
        winner_count=_bounded(rules.get('numberOfWinners'), 1, 1, 50),
        substitute_count=_bounded(rules.get('numberOfSubstitutes'), 0, 0, 20),
        min_mentions=_bounded(rules.get('minimumTags'), 0, 0, 10),
        allow_duplicates=not bool(rules.get('uniqueUsers')),
        slug=new_slug(), post_info={k: v for k, v in post.items() if k not in ('comments_ref',)},
        rules={
            'title': rules.get('title'), 'differentTags': bool(rules.get('differentTags')),
            'participationLimit': _bounded(rules.get('participationLimit'), 0, 0, 1000),
            'phrasesIncludes': [str(p)[:100] for p in (rules.get('phrasesIncludes') or [])][:20],
            'dateTo': rules.get('dateTo'), 'advanced': rules.get('advanced') or {},
        },
        collection_status='collecting', expected_entries=min(post['comment_count'], cap), collection_updated_at=timezone.now(),
    )
    collection.start_collection(giveaway.id, post['comments_ref'], cap)
    response = ok({'slug': giveaway.slug})
    remember_owner(response, request, giveaway.slug)
    return response


def h_giveaway(request, slug, **_):
    giveaway = _get_giveaway(slug)
    if not giveaway:
        return fail('Giveaway not found.', 404)
    data = {'giveaway': build_giveaway(giveaway, False), 'notifier_email': ''}
    data['giveaway']['result'] = build_result(giveaway, False)
    return ok(data)


def h_update_grab_bag(request, gid, **_):
    giveaway = Giveaway.objects.filter(pk=gid, platform='instagram').first()
    if not giveaway:
        return fail('Not found.', 404)
    _, gb_status = _states(giveaway)
    return ok({'grab_bag': {'id': giveaway.id, 'status': gb_status, 'shared_entries_count': giveaway.total_entries_count}})


def h_result(request, slug, **_):
    giveaway = _get_giveaway(slug)
    if not giveaway:
        return fail('Giveaway not found.', 404)
    body = build_giveaway(giveaway, True)
    body['result'] = build_result(giveaway, True)
    return ok({'giveaway': body, 'entries_multiplied': False, 'giveaway_owned': is_owner(request, giveaway), 'from_cache': False})


def h_result_entries(request, slug, **_):
    giveaway = _get_giveaway(slug)
    if not giveaway:
        return fail('Giveaway not found.', 404)
    code = (giveaway.post_info or {}).get('code', '')
    eligible = giveaway.filter_eligible_entries()
    entries = [build_entry(e, code, giveaway) for e in eligible]
    if request.query_params.get('paginate'):
        unique = len({e.username.lower() for e in eligible})
        return ok({
            'entries': entries, 'scroll_id': None,
            'stats': {'avg_entries': round(len(eligible) / unique, 2) if unique else 0, 'unique_participants': unique},
        })
    return ok({'entries': entries, 'excessive_users': []})


def h_rigged_picks(request, slug, **_):
    """Entry ids the rigged winners take, for the owner's browser to reveal. Nothing once drawn or for other visitors."""
    giveaway = _get_giveaway(slug)
    if not giveaway or not is_owner(request, giveaway) or giveaway.status == 'completed':
        return ok({'entry_ids': []})
    code = (giveaway.post_info or {}).get('code', '')
    picks, _ = pick_rigged_entries(giveaway.filter_eligible_entries(), giveaway.winner_count)
    return ok({'entry_ids': [entry_key(e, code) for e in picks]})


def h_result_save(request, slug, **_):
    giveaway = _get_giveaway(slug)
    if not giveaway:
        return fail('Giveaway not found.', 404)
    if not is_owner(request, giveaway):
        return fail('Only the person who started this giveaway can draw it.', 403)
    if giveaway.status == 'completed':
        return fail('This giveaway has already been drawn.', 409)
    if collection.effective_status(giveaway) != 'ready':
        return fail('Comments are still being collected.', 409)

    def resolve(keys) -> Optional[List[GiveawayEntry]]:
        ids = [entry_id_from_key(k) for k in (keys or [])]
        if any(i is None for i in ids):
            return None
        found = {e.id: e for e in giveaway.entries.filter(pk__in=ids)}
        return [found[i] for i in ids] if len(found) == len(set(ids)) else None

    winners = resolve(request.data.get('winners'))
    substitutes = resolve(request.data.get('substituteWinners'))
    eligible_ids = {e.id for e in giveaway.filter_eligible_entries()}
    if winners is None or substitutes is None or any(e.id not in eligible_ids for e in winners + substitutes):
        return fail('Those winners are not valid entries of this giveaway.', 422)
    if not winners or len(winners) > giveaway.winner_count or len(substitutes) > giveaway.substitute_count:
        return fail('The number of winners does not match the giveaway rules.', 422)

    picks, rigged_values = pick_rigged_entries(giveaway.filter_eligible_entries(), giveaway.winner_count)
    rigged_used = [value for entry, value in zip(picks, rigged_values) if entry.id in {w.id for w in winners}]

    with transaction.atomic():
        giveaway.entries.update(is_winner=False, is_substitute=False, win_order=None)
        for order, entry in enumerate(winners, start=1):
            GiveawayEntry.objects.filter(pk=entry.id).update(is_winner=True, is_substitute=False, win_order=order)
        for order, entry in enumerate(substitutes, start=1):
            GiveawayEntry.objects.filter(pk=entry.id).update(is_winner=False, is_substitute=True, win_order=order)
        giveaway.status = 'completed'
        giveaway.drawn_at = timezone.now()
        giveaway.eligible_entries_count = len(eligible_ids)
        giveaway.verification_hash = giveaway._generate_verification_hash(winners, substitutes)
        giveaway.save(update_fields=['status', 'drawn_at', 'eligible_entries_count', 'verification_hash'])
        DrawLog.objects.create(
            tool='instagram', title=giveaway.title, reference=giveaway.slug,
            post_url=giveaway.post_url or '', post_owner=giveaway.account_username or '',
            total_entries=giveaway.total_entries_count, winner_count=giveaway.winner_count,
            winners=[w.username for w in winners], rigged_used=rigged_used,
            method=draw_method(len(rigged_used), len(winners)),
        )
    code = (giveaway.post_info or {}).get('code', '')
    return ok({'message': 'Result saved successfully', 'result': {entry_key(e, code): e.id for e in winners + substitutes}})


def h_notify(request, slug, **_):
    return ok({'message': 'ok'})


def h_prices(request, **_):
    with open(PRICES_FIXTURE, encoding='utf-8') as handle:
        return Response(json.load(handle))


def h_list_plans(request, **_):
    with open(LIST_PLANS_FIXTURE, encoding='utf-8') as handle:
        return Response(json.load(handle))


def h_no_subscription(request, **_):
    return Response({'data': {'subscription': None}})


def h_track(request, **_):
    """Analytics/telemetry calls: accepted and ignored."""
    return Response({'data': {}})


def h_has_payment(request, **_):
    return ok({'hasPayment': False})


def h_special_offer(request, **_):
    return ok(None)


def h_giveaway_settings(request, **_):
    """AI rule suggestion from caption: return empty object so client skips cleanly."""
    return ok({})


def h_consolation_audience(request, slug, **_):
    """Non-winner count shown on the result page's follow-up pill."""
    giveaway = _get_giveaway(slug)
    if not giveaway:
        return fail('Giveaway not found.', 404)
    taken = giveaway.winner_count + giveaway.substitute_count
    count = max(0, (giveaway.eligible_entries_count or giveaway.total_entries_count) - taken)
    return ok({'count': count})


def h_save_to_listed(request, slug, **_):
    return ok({'message': 'ok'})


def h_previous_list(request, **_):
    """Giveaways this browser started, newest first."""
    slugs = owned_slugs(request)
    rows = list(Giveaway.objects.filter(slug__in=slugs, platform='instagram').order_by('-created_at')[:20])
    return ok({'giveaways': [{
        'id': g.id, 'slug': g.slug, 'title': g.title, 'created_at': iso(g.created_at), 'status': _states(g)[0],
        'diff_for_humans': humanize(g.created_at),
    } for g in rows]})


def h_unavailable(request, **_):
    return fail('This feature is not available.', 403)


SLUG = r'(?P<slug>[A-Za-z0-9]+)'
ROUTES = [
    ('GET', r'giveaway/media-info', h_media_info),
    ('POST', r'giveaway/giveaway-settings', h_giveaway_settings),
    ('GET', r'giveaway/previous-list', h_previous_list),
    ('POST', r'giveaway/tagged-offer', h_tagged_offer),
    ('POST', r'giveaway/start/check', h_start_check),
    ('POST', r'giveaway/start/entries', h_start_entries),
    ('GET', rf'giveaway/{SLUG}/result/consolation-audience', h_consolation_audience),
    ('GET', rf'giveaway/{SLUG}/result/entries', h_result_entries),
    ('GET', rf'giveaway/{SLUG}/result', h_result),
    ('POST', rf'giveaway/{SLUG}/result/save-to-listed', h_save_to_listed),
    ('POST', rf'giveaway/{SLUG}/result/save', h_result_save),
    ('GET', rf'giveaway/{SLUG}/rigged-picks', h_rigged_picks),
    ('POST', rf'giveaway/{SLUG}/notify', h_notify),
    ('GET', r'giveaway/(?P<gid>\d+)/update-grab-bag', h_update_grab_bag),
    ('GET', rf'giveaway/{SLUG}', h_giveaway),
    ('GET', r'prices', h_prices),
    ('GET', r'has-payment', h_has_payment),
    ('GET', r'prices/subscription/list-plans', h_list_plans),
    ('*', r'account/subscription', h_no_subscription),
    ('*', r'track(/[a-z-]+)?', h_track),
    ('POST', r'prices/special-offer-activated', h_special_offer),
]
ROUTES = [(method, re.compile(f'^{pattern}$'), handler) for method, pattern, handler in ROUTES]


class TokenView(APIView):
    """
    GET /api/token - the page's session bootstrap. There are no accounts here, so
    the token is a placeholder; the useful part is the free limits the pages show
    ("Up to N comments ... are free"), which come from the admin-set comment cap.
    """

    def get(self, request):
        return Response({
            'tracker-token': 'local-dev-token',
            'data': {'session': {'id': 10482910}, 'limits': {'free_entry_limit': providers.max_comments()}, 'user': None},
        })


class OgApiView(APIView):
    """Catch-all for the original site's API paths (see the module docstring)."""

    def _route(self, request, rest: str) -> Response:
        path = rest.strip('/')
        for method, pattern, handler in ROUTES:
            match = pattern.match(path)
            if match and method in (request.method, '*'):
                return handler(request, **match.groupdict())
        # Editing rules or checking advanced rules on the result page needs credit on the original.
        if request.method in ('GET', 'POST') and re.match(r'^giveaway/[A-Za-z0-9]+/result/(rules|entry|set-participation-limit)|^giveaway/(restart|get-following|giveaway-settings)', path):
            return h_unavailable(request)
        return fail('Not found.', 404, code=404)

    def get(self, request, rest: str = ''):
        return self._route(request, rest)

    def post(self, request, rest: str = ''):
        return self._route(request, rest)

    put = patch = delete = post
