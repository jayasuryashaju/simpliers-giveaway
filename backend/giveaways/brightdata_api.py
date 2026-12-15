"""
Bright Data client (https://brightdata.com) for real Instagram post and comment data,
using its pre-built Instagram scrapers (Web Scraper API).

Auth is an API key sent as `Authorization: Bearer <key>`. Both scrapers take a URL:

  POST /datasets/v3/scrape    posts (gd_lk5ns7kz21pck8jpis): one post, answered in one call
  POST /datasets/v3/trigger   comments (gd_ltppn085pokosxh13): a job, then
  GET  /datasets/v3/progress/<snapshot_id>   poll until status is `ready`
  GET  /datasets/v3/snapshot/<snapshot_id>   download every collected comment at once

Docs: https://docs.brightdata.com/products/scrapers/instagram/send-first-request

Unlike the other providers this one has no per-page cursor: a comments job
returns all comments together when it finishes, so this adapter yields empty
"heartbeat" pages while it waits (which keeps the giveaway from looking
stalled) and then the comments in slices. Billing is per record (per comment),
and the API key cannot read the account balance.
"""

import logging
import time
from typing import Any, Dict, List, Optional

import requests

from .provider_common import (
    POST_URL_RE,
    DataProviderError,
    normalize_post_url,
    not_found_error,
)

logger = logging.getLogger(__name__)

BASE_URL = 'https://api.brightdata.com'
POSTS_DATASET = 'gd_lk5ns7kz21pck8jpis'
COMMENTS_DATASET = 'gd_ltppn085pokosxh13'

REQUEST_TIMEOUT_SECONDS = 100  # /scrape itself waits up to 60s before answering 202
POLL_INTERVAL_SECONDS = 3
MAX_WAIT_SECONDS = 10 * 60
RETRIES = 3
PAGE_SIZE = 30


# ─── HTTP ────────────────────────────────────────────────────────────────────

def _detail(response: requests.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict):
            for key in ('error', 'message', 'detail'):
                if isinstance(body.get(key), str) and body[key]:
                    return body[key]
    except ValueError:
        pass
    return (response.text or '').strip()[:200]


def _request(method: str, path: str, access_key: str, params: Optional[Dict[str, Any]] = None,
             body: Any = None, timeout: int = REQUEST_TIMEOUT_SECONDS) -> requests.Response:
    """Call Bright Data and return the response, mapping failures to DataProviderError."""
    if not access_key:
        raise DataProviderError('The Bright Data API key is not set.', kind='not_configured')

    response = None
    for attempt in range(RETRIES + 1):
        try:
            response = requests.request(
                method, f'{BASE_URL}{path}', params=params, json=body, timeout=timeout,
                headers={'Authorization': f'Bearer {access_key}', 'Content-Type': 'application/json'},
            )
        except requests.RequestException as exc:
            raise DataProviderError(f'Could not reach Bright Data: {exc}', kind='upstream') from exc
        if response.status_code == 429 and attempt < RETRIES:
            time.sleep(2 + attempt * 2)
            continue
        break

    status = response.status_code
    if status in (200, 202):
        return response

    detail = _detail(response)
    lowered = detail.lower()
    if status == 400 and 'not active' in lowered:
        raise DataProviderError(
            'The Bright Data account is not active yet. Finish activating it in the Bright Data control panel '
            '(billing or verification), then try again.', kind='balance', status_code=status)
    if status in (401, 403):
        raise DataProviderError(f'Bright Data rejected the API key or it lacks Scraper API permission. {detail}'.strip(), kind='auth', status_code=status)
    if status == 402:
        raise DataProviderError('The Bright Data account is out of funds. Top it up to continue.', kind='balance', status_code=status)
    if status == 404:
        raise not_found_error()
    if status == 429:
        raise DataProviderError('Bright Data is rate limiting requests. Try again in a moment.', kind='rate_limit', status_code=status)
    raise DataProviderError(f'Bright Data error ({status}): {detail}'.strip(), kind='upstream', status_code=status)


def check_access_key(access_key: str) -> Dict[str, Any]:
    """
    Verify the key with a free call. Bright Data does not report a balance to this
    kind of key, and an inactive account only shows up on a real scrape.
    """
    _request('GET', '/zone/get_active_zones', access_key, timeout=30)
    return {
        'remaining': None, 'unit': 'records',
        'detail': "Bright Data does not report a balance. If draws fail with 'account is not active', finish activating the account.",
    }


# ─── snapshots ───────────────────────────────────────────────────────────────

def _records(response: requests.Response) -> List[Dict[str, Any]]:
    try:
        data = response.json()
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get('data') or data.get('records') or [data]
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _download_snapshot(snapshot_id: str, access_key: str) -> List[Dict[str, Any]]:
    """Download a finished snapshot (retrying while it is still being assembled, HTTP 202)."""
    for _ in range(20):
        response = _request('GET', f'/datasets/v3/snapshot/{snapshot_id}', access_key, params={'format': 'json'})
        if response.status_code == 200:
            return _records(response)
        time.sleep(POLL_INTERVAL_SECONDS)
    raise DataProviderError('Bright Data took too long to prepare the results.', kind='upstream')


def _wait_for_snapshot(snapshot_id: str, access_key: str, max_wait: int = MAX_WAIT_SECONDS):
    """Yield once per poll while the job runs; return when it is ready, raise if it fails."""
    deadline = time.monotonic() + max_wait
    while True:
        status = (_request('GET', f'/datasets/v3/progress/{snapshot_id}', access_key, timeout=30).json() or {}).get('status')
        if status == 'ready':
            return
        if status in ('failed', 'canceled'):
            raise DataProviderError(f'Bright Data could not collect this post ({status}).', kind='upstream')
        if time.monotonic() > deadline:
            raise DataProviderError('Bright Data took too long to collect the comments.', kind='upstream')
        yield
        time.sleep(POLL_INTERVAL_SECONDS)


# ─── posts ───────────────────────────────────────────────────────────────────

def _first(*values: Any) -> Any:
    for value in values:
        if value not in (None, '', [], {}):
            return value
    return None


def get_post(url: str, access_key: str) -> Dict[str, Any]:
    """Details for a public post, normalized for the giveaway UI."""
    canonical = normalize_post_url(url)
    response = _request(
        'POST', '/datasets/v3/scrape', access_key,
        params={'dataset_id': POSTS_DATASET, 'format': 'json'}, body=[{'url': canonical}],
    )
    if response.status_code == 202:  # the scrape ran past the 1-minute limit: finish it as a snapshot
        snapshot_id = (response.json() or {}).get('snapshot_id')
        if not snapshot_id:
            raise DataProviderError('Bright Data did not return the post.', kind='upstream')
        for _ in _wait_for_snapshot(snapshot_id, access_key, max_wait=150):
            pass
        records = _download_snapshot(snapshot_id, access_key)
    else:
        records = _records(response)

    record = records[0] if records else None
    if not record or record.get('error') or record.get('error_code'):
        raise not_found_error()
    if record.get('is_private'):
        raise DataProviderError('This account is private, so its comments cannot be read.', kind='private')

    code = record.get('shortcode') or POST_URL_RE.search(canonical).group(1)
    photos = record.get('photos') if isinstance(record.get('photos'), list) else []
    content_type = str(record.get('content_type') or '').lower()
    return {
        'media_id': str(_first(record.get('post_id'), code)),
        'comments_ref': canonical,  # Bright Data collects comments by URL
        'code': code,
        'url': canonical,
        'media_type': record.get('content_type'),
        'caption': (record.get('description') or '')[:500],
        'thumbnail_url': _first(record.get('thumbnail'), photos[0] if photos else None, record.get('display_url')) or '',
        'owner_username': record.get('user_posted') or '',
        'owner_name': record.get('full_name') or '',
        'owner_avatar_url': record.get('profile_image_link') or '',
        'published_at': record.get('date_posted') or '',
        'kind': 'clips' if content_type in ('video', 'reel', 'clips') or '/reel/' in str(record.get('url') or '') else 'feed',
        'comment_count': int(record.get('num_comments') or 0),
        'like_count': int(record.get('likes') or 0),
        'comments_disabled': False,
    }


# ─── comments ────────────────────────────────────────────────────────────────

def iter_comment_pages(post_url: str, max_comments: int, access_key: str):
    """
    Start a comments job, wait for it (yielding empty lists so the giveaway keeps
    showing activity), then yield the comments in slices, up to `max_comments`.
    """
    response = _request(
        'POST', '/datasets/v3/trigger', access_key,
        params={'dataset_id': COMMENTS_DATASET, 'format': 'json', 'include_errors': 'true'},
        body={'input': [{'url': post_url}], 'limit_per_input': max_comments},
    )
    snapshot_id = (response.json() or {}).get('snapshot_id')
    if not snapshot_id:
        raise DataProviderError('Bright Data did not start the comments job.', kind='upstream')

    for _ in _wait_for_snapshot(snapshot_id, access_key):
        yield []

    seen = set()
    comments = []
    for record in _download_snapshot(snapshot_id, access_key):
        username = record.get('comment_user')
        if not username or record.get('error'):
            continue
        comment_id = str(record.get('comment_id') or '')
        if comment_id and comment_id in seen:
            continue
        if comment_id:
            seen.add(comment_id)
        comments.append({
            'pk': comment_id, 'username': username, 'avatar_url': '',  # this scraper does not return profile pictures
            'text': record.get('comment') or '', 'created_at': record.get('comment_date') or '',
        })
    comments = comments[:max_comments]
    for start in range(0, len(comments), PAGE_SIZE):
        yield comments[start:start + PAGE_SIZE]
