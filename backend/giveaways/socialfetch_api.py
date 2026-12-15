"""
Social Fetch client (https://socialfetch.dev) for Instagram profile, post, and comment data.

New accounts on https://app.socialfetch.dev include 100 free credits (no credit
card required). Auth uses the `x-api-key` header; checking credits is free and
each comments page returns ~15 top-level comments per credit.

Endpoints used (https://api.socialfetch.dev/openapi.json):
  GET /v1/balance                     credits left (free)
  GET /v1/instagram/posts             post details for a canonical URL
  GET /v1/instagram/posts/comments    top-level comments (~15/page, `cursor` paging)
  GET /v1/instagram/profiles/{handle} public profile info (name, avatar URL)
"""

import logging
import time
from typing import Any, Dict, Optional
from urllib.parse import quote

import requests

from .provider_common import (
    POST_URL_RE,
    DataProviderError,
    normalize_post_url,
    not_found_error,
)

logger = logging.getLogger(__name__)

BASE_URL = 'https://api.socialfetch.dev'
REQUEST_TIMEOUT_SECONDS = 45
RETRIES = 3  # for 429 / 503, which the API says are safe to retry


def _error_message(response: requests.Response) -> str:
    try:
        error = response.json().get('error') or {}
        if isinstance(error, dict) and error.get('message'):
            return str(error['message'])
    except ValueError:
        pass
    return (response.text or '')[:200]


def _get(path: str, params: Optional[Dict[str, Any]], access_key: str) -> Dict[str, Any]:
    """GET a Social Fetch endpoint and return parsed JSON, mapping failures to DataProviderError."""
    if not access_key:
        raise DataProviderError('The Social Fetch API key is not set.', kind='not_configured')

    response = None
    for attempt in range(RETRIES + 1):
        try:
            response = requests.get(
                f'{BASE_URL}{path}',
                params=params,
                headers={'x-api-key': access_key},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DataProviderError(f'Could not reach Social Fetch: {exc}', kind='upstream') from exc
        if response.status_code in (429, 503) and attempt < RETRIES:
            time.sleep(1 + attempt)
            continue
        break

    status = response.status_code
    if response.ok:
        try:
            return response.json()
        except ValueError as exc:
            raise DataProviderError('Social Fetch returned an unreadable response.', kind='upstream', status_code=status) from exc

    detail = _error_message(response)
    if status == 401:
        raise DataProviderError(f'Social Fetch rejected the API key. {detail}'.strip(), kind='auth', status_code=status)
    if status == 402:
        raise DataProviderError('The Social Fetch account is out of credits. Top it up to continue.', kind='balance', status_code=status)
    if status == 400:
        raise DataProviderError(f'Social Fetch could not use that request. {detail}'.strip(), kind='invalid_url', status_code=status)
    if status == 404:
        raise not_found_error()
    if status == 429:
        raise DataProviderError('Social Fetch is rate limiting requests. Try again in a moment.', kind='rate_limit', status_code=status)
    raise DataProviderError(f'Social Fetch error ({status}): {detail}'.strip(), kind='upstream', status_code=status)


def check_access_key(access_key: str) -> Dict[str, Any]:
    """Verify an API key using the free balance endpoint."""
    data = _get('/v1/balance', None, access_key).get('data') or {}
    return {'remaining': data.get('balance'), 'unit': 'credits', 'detail': ''}


def get_post(url: str, access_key: str) -> Dict[str, Any]:
    """Fetch public Instagram post metadata, normalized for the giveaway UI."""
    canonical = normalize_post_url(url)
    data = _get('/v1/instagram/posts', {'url': canonical}, access_key).get('data') or {}

    status = data.get('lookupStatus')
    if status == 'restricted':
        raise DataProviderError('This post cannot be read (it may be age-restricted).', kind='not_found')
    if status != 'found' or not data.get('post'):
        raise not_found_error()

    owner = data.get('owner') or {}
    if owner.get('privateAccount'):
        raise DataProviderError('This account is private, so its comments cannot be read.', kind='private')

    post = data['post']
    media = data.get('media') or {}
    metrics = data.get('metrics') or {}
    return {
        'media_id': str(post.get('id') or ''),
        'comments_ref': canonical,  # Social Fetch lists comments by post URL
        'code': post.get('shortcode') or POST_URL_RE.search(canonical).group(1),
        'url': canonical,
        'media_type': media.get('mediaType'),
        'caption': (post.get('caption') or '')[:500],
        'thumbnail_url': media.get('thumbnailUrl') or media.get('displayUrl') or '',
        'owner_username': owner.get('handle', ''),
        'owner_name': owner.get('fullName') or '',
        'published_at': post.get('createdAt') or '',
        'kind': 'clips' if media.get('mediaType') == 'video' else 'feed',
        'owner_avatar_url': owner.get('avatarUrl') or '',
        'comment_count': int(metrics.get('comments') or 0),
        'like_count': int(metrics.get('likes') or 0),
        'comments_disabled': False,
    }


def get_user_profile(username: str, access_key: str = '') -> Dict[str, str]:
    """Fetch public Instagram profile info (full name + avatar URL) by handle."""
    clean = (username or '').strip().lstrip('@')
    if not clean or any(ch.isspace() or ch in '/\\?#' for ch in clean):
        raise DataProviderError('Invalid Instagram username.', kind='invalid_url')

    data = _get(f'/v1/instagram/profiles/{quote(clean, safe="")}', None, access_key).get('data') or {}
    status = data.get('lookupStatus')
    profile = data.get('profile')
    if status in ('not_found', 'restricted') or not isinstance(profile, dict):
        raise DataProviderError(f'Instagram user @{clean} was not found.', kind='not_found')

    return {
        'username': str(profile.get('handle') or clean),
        'full_name': str(profile.get('displayName') or ''),
        'avatar_url': str(profile.get('avatarUrlHd') or profile.get('avatarUrl') or ''),
    }


def iter_comment_pages(post_url: str, max_comments: int, access_key: str):
    """
    Yield lists of normalized top-level comments, one page (~15) at a time,
    until the post is exhausted or `max_comments` have been yielded.
    """
    seen = set()
    yielded = 0
    cursor = None
    while yielded < max_comments:
        params: Dict[str, Any] = {'url': post_url}
        if cursor:
            params['cursor'] = cursor
        data = _get('/v1/instagram/posts/comments', params, access_key).get('data') or {}
        if data.get('lookupStatus') == 'not_found':
            raise not_found_error()

        page = []
        for raw in data.get('comments') or []:
            author = raw.get('author') or {}
            username = author.get('handle')
            comment_id = str(raw.get('id') or '')
            if not username or (comment_id and comment_id in seen):
                continue
            if comment_id:
                seen.add(comment_id)
            page.append({
                'pk': comment_id,
                'username': username,
                'avatar_url': author.get('avatarUrl') or '',
                'text': raw.get('text') or '',
                'created_at': raw.get('createdAt') or '',
            })
        page = page[: max_comments - yielded]
        if page:
            yielded += len(page)
            yield page

        paging = data.get('page') or {}
        cursor = paging.get('nextCursor') if paging.get('hasMore') else None
        if not cursor:
            return
