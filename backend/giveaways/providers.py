"""
Selects and configures the Python Instagram data provider used for real post and
comment data (`instaloader`). The Instagram session ID is configured from the
admin dashboard; `INSTAGRAM_SESSION_ID` in the environment is only a fallback.

The rest of the app calls the functions here and never touches the provider
module directly.
"""

from typing import Any, Dict, List

from django.conf import settings

from . import instaloader_api
from .provider_common import DEFAULT_MAX_COMMENTS, HARD_MAX_COMMENTS, DataProviderError

DEFAULT_PROVIDER = 'instaloader'

PROVIDERS = {
    'instaloader': {
        'module': instaloader_api,
        'label': 'Instaloader (Python)',
        'env_setting': 'INSTAGRAM_SESSION_ID',
        'field': 'instagram_session_id',
        'unit': 'session',
        'comments_per_unit': 1,
        'site': 'https://www.instagram.com',
    },
}


def _row():
    from .models import ProviderSettings
    return ProviderSettings.objects.filter(pk=1).first()


def active_name() -> str:
    row = _row()
    return row.provider if row and row.provider in PROVIDERS else DEFAULT_PROVIDER


def key_info(name: str) -> Dict[str, str]:
    """The credential for a provider and where it comes from. Dashboard wins over environment."""
    spec = PROVIDERS[name]
    row = _row()
    saved = (getattr(row, spec['field'], '') if row else '').strip()
    env_value = (getattr(settings, spec['env_setting'], '') or '').strip()
    if saved:
        return {'key': saved, 'source': 'database'}
    if env_value:
        return {'key': env_value, 'source': 'environment'}
    return {'key': '', 'source': 'unset'}


def max_comments() -> int:
    row = _row()
    value = row.max_comments if row else DEFAULT_MAX_COMMENTS
    return max(1, min(HARD_MAX_COMMENTS, value))


def _active():
    name = active_name()
    return PROVIDERS[name]['module'], key_info(name)['key']


def is_configured() -> bool:
    return bool(key_info(active_name())['key'])


def providers_overview() -> List[Dict[str, Any]]:
    """Every provider with its session status (never the secret itself), for the dashboard."""
    active = active_name()
    result = []
    for name, spec in PROVIDERS.items():
        info = key_info(name)
        key = info['key']
        result.append({
            'id': name,
            'label': spec['label'],
            'unit': spec['unit'],
            'comments_per_unit': spec['comments_per_unit'],
            'site': spec['site'],
            'active': name == active,
            'configured': bool(key),
            'key_source': info['source'],
            'key_hint': ('•' * 4 + key[-4:]) if len(key) >= 8 else ('•' * 4 if key else ''),
        })
    return result


# ─── Calls through the active provider ───────────────────────────────────────

def get_post(url: str) -> Dict[str, Any]:
    module, key = _active()
    return module.get_post(url, key)


def get_user_profile(username: str) -> Dict[str, str]:
    module, key = _active()
    return module.get_user_profile(username, key)


def iter_comment_pages(comments_ref: str, max_comments: int):
    module, key = _active()
    return module.iter_comment_pages(comments_ref, max_comments, key)


def check_key(provider: str, access_key: str = '') -> Dict[str, Any]:
    """Check a session ID (the typed one, else the saved one) for the provider."""
    if provider not in PROVIDERS:
        raise DataProviderError('Unknown provider.', kind='invalid_url')
    key = (access_key or '').strip() or key_info(provider)['key']
    if not key:
        raise DataProviderError('Enter an Instagram session ID first.', kind='not_configured')
    return PROVIDERS[provider]['module'].check_access_key(key)
