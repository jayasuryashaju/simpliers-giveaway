"""
HikerAPI client (https://hikerapi.com) for real Instagram post and comment data.

Reads any public post. Auth is an access key sent in the `x-access-key` header;
billing is per request (one comments request returns ~15 comments).

Endpoints used (see https://api.hikerapi.com/docs):
  GET /sys/balance            requests left on the account (free)
  GET /v2/media/info/by/url   post details for a URL
  GET /v2/media/comments      top-level comments, 15 per page, `page_id` cursor
"""

import logging
import time
from typing import Any, Dict, Optional

import requests

from .provider_common import (
    POST_URL_RE,
    DataProviderError,
    normalize_post_url,
    not_found_error,
)

logger = logging.getLogger(__name__)

BASE_URL = 'https://api.hikerapi.com'
REQUEST_TIMEOUT_SECONDS = 30
RATE_LIMIT_RETRIES = 3


# ─── HTTP ────────────────────────────────────────────────────────────────────

def _error_detail(response: requests.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = body.get('detail') or body.get('error')
            if isinstance(detail, str) and detail:
                return detail
    except ValueError:
        pass
    return (response.text or '')[:200]


def _get(path: str, params: Optional[Dict[str, Any]], access_key: str) -> Any:
    """GET a HikerAPI endpoint and return its parsed JSON, mapping failures to DataProviderError."""
    if not access_key:
        raise DataProviderError('The HikerAPI access key is not set.', kind='not_configured')

    response = None
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            response = requests.get(
                f'{BASE_URL}{path}', params=params, headers={'x-access-key': access_key}, timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DataProviderError(f'Could not reach HikerAPI: {exc}', kind='upstream') from exc
        if response.status_code == 429 and attempt < RATE_LIMIT_RETRIES:
            time.sleep(1 + attempt)  # brief backoff, then retry
            continue
        break

    status = response.status_code
    if response.ok:
        try:
            return response.json()
        except ValueError as exc:
            raise DataProviderError('HikerAPI returned an unreadable response.', kind='upstream', status_code=status) from exc

    detail = _error_detail(response)
    if status in (401, 403):
        raise DataProviderError(f'HikerAPI rejected the access key. {detail}'.strip(), kind='auth', status_code=status)
    if status == 402:
        raise DataProviderError('The HikerAPI account is out of balance. Top it up to continue.', kind='balance', status_code=status)
    if status == 404:
        raise not_found_error()
    if status == 429:
        raise DataProviderError('HikerAPI is rate limiting requests. Try again in a moment.', kind='rate_limit', status_code=status)
    raise DataProviderError(f'HikerAPI error ({status}): {detail}'.strip(), kind='upstream', status_code=status)


def check_access_key(access_key: str) -> Dict[str, Any]:
    """Verify a key using the free balance endpoint."""
    data = _get('/sys/balance', None, access_key)
    amount = data.get('amount')
    detail = f"{float(amount):.2f} {data.get('currency', '')}".strip() if amount is not None else ''
    return {'remaining': data.get('requests'), 'unit': 'requests', 'detail': detail}


# ─── Posts ───────────────────────────────────────────────────────────────────

def _first(*values: Any) -> Any:
    for value in values:
        if value not in (None, '', [], {}):
            return value
    return None


def _pick_media(payload: Any) -> Optional[Dict[str, Any]]:
    """Find the media object inside HikerAPI's (raw Instagram style) response."""
    if isinstance(payload, list):
        return payload[0] if payload and isinstance(payload[0], dict) else None
    if not isinstance(payload, dict):
        return None
    for key in ('items', 'media_or_ad'):
        inner = payload.get(key)
        if inner:
            return _pick_media(inner)
    if isinstance(payload.get('response'), (dict, list)):
        return _pick_media(payload['response'])
    if payload.get('pk') or payload.get('id') or payload.get('code'):
        return payload
    return None


def _first_url(items: Any) -> str:
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0].get('url') or ''
    return ''


def _thumbnail(media: Dict[str, Any]) -> str:
    found = (
        media.get('thumbnail_url')
        or _first_url((media.get('image_versions2') or {}).get('candidates'))
        or _first_url(media.get('image_versions'))
    )
    if found:
        return found
    for child in media.get('carousel_media') or media.get('resources') or []:
        if isinstance(child, dict) and _thumbnail(child):
            return _thumbnail(child)
    return ''


def get_post(url: str, access_key: str) -> Dict[str, Any]:
    """Details for a public post, normalized for the giveaway UI."""
    canonical = normalize_post_url(url)
    media = _pick_media(_get('/v2/media/info/by/url', {'url': canonical, 'safe_int': 'true'}, access_key))
    if not media:
        raise not_found_error()

    media_id = str(_first(media.get('pk'), str(media.get('id') or '').split('_')[0]) or '')
    if not media_id:
        raise DataProviderError('Instagram returned no post id for this link.', kind='upstream')

    caption = media.get('caption')
    caption_text = caption.get('text') if isinstance(caption, dict) else _first(media.get('caption_text'), caption)
    owner = media.get('user') or {}
    return {
        'media_id': media_id,
        'comments_ref': media_id,  # HikerAPI lists comments by media id
        'code': media.get('code') or POST_URL_RE.search(canonical).group(1),
        'url': canonical,
        'media_type': media.get('media_type'),
        'caption': (caption_text or '')[:500],
        'thumbnail_url': _thumbnail(media),
        'owner_username': owner.get('username', ''),
        'owner_name': owner.get('full_name') or '',
        'published_at': str(_first(media.get('taken_at'), media.get('taken_at_ts')) or ''),
        'kind': 'clips' if media.get('media_type') == 2 else 'feed',
        'owner_avatar_url': _first(owner.get('profile_pic_url'), owner.get('profile_pic_url_hd')) or '',
        'comment_count': int(media.get('comment_count') or 0),
        'like_count': int(media.get('like_count') or 0),
        'comments_disabled': bool(media.get('comments_disabled')),
    }


# ─── Comments ────────────────────────────────────────────────────────────────

def _comments_from_page(payload: Any):
    body = payload.get('response', payload) if isinstance(payload, dict) else payload
    if isinstance(body, list):
        return [c for c in body if isinstance(c, dict)]
    if isinstance(body, dict):
        for key in ('comments', 'items'):
            if isinstance(body.get(key), list):
                return [c for c in body[key] if isinstance(c, dict)]
    return []


def _normalize_comment(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    user = raw.get('user') or {}
    username = user.get('username') or raw.get('username')
    if not username:
        return None
    return {
        'pk': str(_first(raw.get('pk'), raw.get('id')) or ''),
        'username': username,
        'avatar_url': _first(user.get('profile_pic_url'), user.get('profile_pic_url_hd')) or '',
        'text': raw.get('text') or '',
        'created_at': str(_first(raw.get('created_at_utc'), raw.get('created_at')) or ''),
    }


def iter_comment_pages(media_id: str, max_comments: int, access_key: str):
    """
    Yield lists of normalized top-level comments, one Instagram page (~15) at
    a time, until the post is exhausted or `max_comments` have been yielded.
    """
    seen = set()
    yielded = 0
    page_id = None
    while yielded < max_comments:
        params: Dict[str, Any] = {'id': media_id, 'safe_int': 'true'}
        if page_id:
            params['page_id'] = page_id
        payload = _get('/v2/media/comments', params, access_key)

        page = []
        for raw in _comments_from_page(payload):
            comment = _normalize_comment(raw)
            if not comment or (comment['pk'] and comment['pk'] in seen):
                continue
            if comment['pk']:
                seen.add(comment['pk'])
            page.append(comment)
        page = page[: max_comments - yielded]
        if page:
            yielded += len(page)
            yield page

        page_id = payload.get('next_page_id') if isinstance(payload, dict) else None
        if not page_id:
            return
