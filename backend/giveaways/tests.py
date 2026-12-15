"""
Unit and integration tests for the Simpliers Giveaway clone backend.

Validates model business logic, cryptographic draw fairness,
certificate verification, and API endpoint pagination.
"""

from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from .models import Giveaway, GiveawayEntry


class GiveawayModelTestCase(TestCase):
    """
    Test suite validating Giveaway and GiveawayEntry model logic.
    """

    def setUp(self) -> None:
        """Create sample giveaway and test entries."""
        self.giveaway = Giveaway.objects.create(
            title="iPhone 15 Pro Giveaway",
            platform="instagram",
            post_url="https://www.instagram.com/p/Cxyz12345/",
            winner_count=1,
            substitute_count=1,
            min_mentions=1,
            keyword_filter="win",
            allow_duplicates=False,
        )

        GiveawayEntry.objects.create(
            giveaway=self.giveaway,
            username="eligible_user_1",
            comment_text="I want to win! @friend1",
            mentions_count=1,
        )
        GiveawayEntry.objects.create(
            giveaway=self.giveaway,
            username="eligible_user_2",
            comment_text="Pick me to win please! @friend2 @friend3",
            mentions_count=2,
        )
        # Entry without required keyword
        GiveawayEntry.objects.create(
            giveaway=self.giveaway,
            username="ineligible_keyword_user",
            comment_text="Great photo! @friend1",
            mentions_count=1,
        )
        # Entry without required mentions
        GiveawayEntry.objects.create(
            giveaway=self.giveaway,
            username="ineligible_mentions_user",
            comment_text="I want to win!",
            mentions_count=0,
        )

    def test_filter_eligible_entries(self) -> None:
        """Verify that rules correctly filter out unqualified comments."""
        eligible = self.giveaway.filter_eligible_entries()
        usernames = [e.username for e in eligible]
        self.assertEqual(len(eligible), 2)
        self.assertIn("eligible_user_1", usernames)
        self.assertIn("eligible_user_2", usernames)

    def test_execute_draw_assigns_winners_and_hash(self) -> None:
        """Verify draw marks winners, alternates, and creates verification hash."""
        winners, substitutes = self.giveaway.execute_draw()
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(substitutes), 1)
        self.assertEqual(self.giveaway.status, 'completed')
        self.assertTrue(bool(self.giveaway.verification_hash))
        self.assertIsNotNone(self.giveaway.drawn_at)


class GiveawayAPITestCase(TestCase):
    """
    Test suite for REST API endpoints.
    """

    def setUp(self) -> None:
        """Set up APIClient instance."""
        self.client = APIClient()

    def test_create_giveaway_with_mock_entries(self) -> None:
        """Verify POST /api/giveaways/ creates giveaway and generates entries."""
        url = reverse('giveaway-list-create')
        payload = {
            "title": "MacBook Giveaway",
            "platform": "instagram",
            "post_url": "https://instagram.com/p/Demo12345",
            "winner_count": 2,
            "substitute_count": 2,
            "generate_mock_entries": True,
        }
        response = self.client.post(url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn('certificate_code', response.data)
        self.assertEqual(response.data['total_entries_count'], 15)

    def test_draw_api_and_verification_api(self) -> None:
        """Verify draw execution and public certificate verification endpoint."""
        giveaway = Giveaway.objects.create(
            title="Sneakers Raffle",
            platform="twitter",
            winner_count=1,
            substitute_count=1,
        )
        GiveawayEntry.objects.create(giveaway=giveaway, username="runner1", comment_text="Count me in")
        GiveawayEntry.objects.create(giveaway=giveaway, username="runner2", comment_text="Retweeted")

        draw_url = reverse('giveaway-draw', kwargs={'pk': giveaway.pk})
        draw_response = self.client.post(draw_url)
        self.assertEqual(draw_response.status_code, status.HTTP_200_OK)

        cert_code = giveaway.certificate_code
        verify_url = reverse('certificate-verify', kwargs={'certificate_code': cert_code})
        verify_response = self.client.get(verify_url)
        self.assertEqual(verify_response.status_code, status.HTTP_200_OK)
        self.assertTrue(verify_response.data['is_valid'])
        self.assertEqual(len(verify_response.data['winners']), 1)

    def test_tool_random_number(self) -> None:
        """Verify random number generator API endpoint."""
        url = reverse('tool-random-number')
        payload = {"min": 10, "max": 20, "count": 5, "allow_duplicates": False}
        response = self.client.post(url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        numbers = response.data['numbers']
        self.assertEqual(len(numbers), 5)
        self.assertEqual(len(set(numbers)), 5)
        for num in numbers:
            self.assertTrue(10 <= num <= 20)


# ─── Rigged winners & admin dashboard ─────────────────────────────────────────
import io

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile

from .models import AdminActionLog, DrawLog, RiggedWinner, next_rigged_priority
from .views import ADMIN_AUTH_TOKEN


def _rig(value, **kwargs):
    kwargs.setdefault('priority', next_rigged_priority())
    return RiggedWinner.objects.create(match_value=value, **kwargs)


def _giveaway_with_entries(usernames, winner_count=1, substitute_count=0):
    giveaway = Giveaway.objects.create(
        title='Rig test', platform='instagram', winner_count=winner_count,
        substitute_count=substitute_count, allow_duplicates=False,
    )
    for name in usernames:
        GiveawayEntry.objects.create(giveaway=giveaway, username=name, comment_text='count me in')
    return giveaway


class RiggedDrawTestCase(TestCase):
    """Priority order, scope and active flag are honoured by draws."""

    NAMES = ['alice', 'bob', 'carol', 'dave', 'erin']

    def test_lowest_priority_number_wins_first_slot(self):
        _rig('carol', priority=5)
        _rig('bob', priority=1)
        winners, _ = _giveaway_with_entries(self.NAMES, winner_count=2).execute_draw()
        self.assertEqual([w.username for w in winners], ['bob', 'carol'])

    def test_inactive_winner_is_ignored(self):
        _rig('bob', is_active=False)
        for _ in range(10):
            _giveaway_with_entries(['alice', 'bob'], winner_count=1).execute_draw()
        self.assertEqual(DrawLog.objects.filter(method='random').count(), 10)

    def test_scope_limits_which_tool_uses_a_winner(self):
        _rig('bob', scope='excel')
        _giveaway_with_entries(self.NAMES).execute_draw()
        self.assertEqual(DrawLog.objects.get().method, 'random')
        _rig('alice', scope='instagram')
        winners, _ = _giveaway_with_entries(self.NAMES).execute_draw()
        self.assertEqual([w.username for w in winners], ['alice'])

    def test_unmatched_slots_fall_back_to_random_and_are_logged_as_mixed(self):
        _rig('bob')
        winners, _ = _giveaway_with_entries(self.NAMES, winner_count=3).execute_draw()
        self.assertEqual(winners[0].username, 'bob')
        self.assertEqual(len({w.username for w in winners}), 3)
        log = DrawLog.objects.get()
        self.assertEqual((log.tool, log.method, log.rigged_used), ('instagram', 'mixed', ['bob']))

    def test_substitutes_are_never_rigged_winners(self):
        _rig('bob')
        winners, subs = _giveaway_with_entries(self.NAMES, winner_count=1, substitute_count=2).execute_draw()
        self.assertEqual([w.username for w in winners], ['bob'])
        self.assertNotIn('bob', [s.username for s in subs])
        self.assertEqual(len(subs), 2)

    def test_excel_picker_uses_priority_and_logs(self):
        _rig('9998887776', priority=2, scope='excel')
        _rig('Asha', priority=1, scope='excel')
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(['Name', 'Phone'])
        for name, phone in [('Ravi', '9998887776'), ('Asha', '1112223334'), ('Kiran', '5556667778')]:
            sheet.append([name, phone])
        buffer = io.BytesIO()
        book.save(buffer)
        upload = SimpleUploadedFile('people.xlsx', buffer.getvalue())
        response = APIClient().post('/api/tools/excel-winner/', {'file': upload, 'winner_count': 2}, format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([w['name'] for w in response.data['winners']], ['Asha', 'Ravi'])
        self.assertEqual(response.data['selection_method'], 'preset')
        log = DrawLog.objects.get(tool='excel')
        self.assertEqual((log.method, log.reference, log.winners), ('rigged', 'people.xlsx', ['Asha', 'Ravi']))

    def test_list_picker_only_offers_as_many_names_as_winner_slots(self):
        _rig('one')
        _rig('two')
        _rig('three')
        _rig('skip-me', scope='excel')
        response = APIClient().post(
            '/api/games/list-giveaways/save',
            {'name': 'Raffle', 'winner_count': 2, 'participant_count': 40},
            format='json',
        )
        self.assertEqual(response.data['data']['rigged_winners'], ['one', 'two'])
        log = DrawLog.objects.get(tool='list')
        self.assertEqual((log.total_entries, log.method), (40, 'rigged'))


class AdminDashboardApiTestCase(TestCase):
    """Auth, CRUD, reorder, history and audit endpoints."""

    def setUp(self):
        self.client = APIClient()
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {ADMIN_AUTH_TOKEN}'}

    def test_every_endpoint_requires_the_token(self):
        endpoints = [
            ('get', '/api/admin/stats/'),
            ('get', '/api/admin/rigged-winners/'),
            ('post', '/api/admin/rigged-winners/'),
            ('patch', '/api/admin/rigged-winners/'),
            ('delete', '/api/admin/rigged-winners/'),
            ('post', '/api/admin/rigged-winners/reorder/'),
            ('get', '/api/admin/draws/'),
            ('get', '/api/admin/audit/'),
        ]
        for method, url in endpoints:
            self.assertEqual(getattr(self.client, method)(url).status_code, 401, f'{method} {url}')

    def test_create_validates_and_appends_in_priority_order(self):
        url = '/api/admin/rigged-winners/'
        first = self.client.post(url, {'match_value': ' Sanil Kumar ', 'scope': 'excel', 'notes': 'vip'}, format='json', **self.auth)
        second = self.client.post(url, {'match_value': 'Meera'}, format='json', **self.auth)
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(first.data['winner']['match_value'], 'Sanil Kumar')
        self.assertLess(first.data['winner']['priority'], second.data['winner']['priority'])
        for bad in ({'match_value': ''}, {'match_value': 'sanil kumar'}, {'match_value': 'x', 'scope': 'nope'}):
            self.assertEqual(self.client.post(url, bad, format='json', **self.auth).status_code, 400)

    def test_update_toggle_delete_and_audit_trail(self):
        winner = _rig('Meera')
        url = '/api/admin/rigged-winners/'
        patched = self.client.patch(url, {'id': winner.id, 'is_active': False, 'scope': 'list', 'display_name': 'M'}, format='json', **self.auth)
        self.assertEqual(patched.status_code, 200)
        winner.refresh_from_db()
        self.assertEqual((winner.is_active, winner.scope, winner.display_name), (False, 'list', 'M'))
        self.assertEqual(self.client.patch(url, {'id': 9999, 'notes': 'x'}, format='json', **self.auth).status_code, 404)
        self.assertEqual(self.client.delete(url, {'id': winner.id}, format='json', **self.auth).status_code, 200)
        self.assertFalse(RiggedWinner.objects.exists())
        actions = list(AdminActionLog.objects.values_list('action', flat=True))
        self.assertIn('winner.disable', actions)
        self.assertIn('winner.delete', actions)
        audit = self.client.get('/api/admin/audit/', **self.auth)
        self.assertEqual(audit.status_code, 200)
        self.assertGreaterEqual(audit.data['total'], 2)

    def test_reorder_sets_priority_and_rejects_bad_ids(self):
        a, b, c = _rig('a1'), _rig('b2'), _rig('c3')
        url = '/api/admin/rigged-winners/reorder/'
        response = self.client.post(url, {'ids': [c.id, a.id, b.id]}, format='json', **self.auth)
        self.assertEqual([w['match_value'] for w in response.data['winners']], ['c3', 'a1', 'b2'])
        for bad in ({'ids': []}, {'ids': [a.id, a.id]}, {'ids': [a.id, 9999]}, {'ids': ['x']}):
            self.assertEqual(self.client.post(url, bad, format='json', **self.auth).status_code, 400)

    def test_list_filters_and_usage_counts(self):
        _rig('bob')
        _rig('zed', is_active=False, scope='excel')
        _giveaway_with_entries(['alice', 'bob']).execute_draw()
        base = '/api/admin/rigged-winners/'
        rows = self.client.get(base, **self.auth).data['winners']
        self.assertEqual({r['match_value']: r['times_used'] for r in rows}, {'bob': 1, 'zed': 0})
        self.assertEqual(len(self.client.get(base + '?status=inactive', **self.auth).data['winners']), 1)
        self.assertEqual(len(self.client.get(base + '?scope=excel', **self.auth).data['winners']), 1)
        self.assertEqual(len(self.client.get(base + '?q=BO', **self.auth).data['winners']), 1)

    def test_stats_and_draw_history(self):
        _rig('bob')
        _giveaway_with_entries(['alice', 'bob']).execute_draw()
        stats = self.client.get('/api/admin/stats/', **self.auth).data
        self.assertEqual(stats['winners']['active'], 1)
        self.assertEqual((stats['draws']['total'], stats['draws']['rigged']), (1, 1))
        history = self.client.get('/api/admin/draws/?tool=instagram&method=rigged', **self.auth).data
        self.assertEqual((history['total'], history['draws'][0]['winners']), (1, ['bob']))
        self.assertEqual(self.client.get('/api/admin/draws/?tool=excel', **self.auth).data['total'], 0)

    def test_login_is_audited(self):
        self.client.post('/api/admin/login/', {'username': 'admin', 'password': 'wrong'}, format='json')
        self.assertTrue(AdminActionLog.objects.filter(action='admin.login_failed').exists())


# ─── Instagram HTTP API data provider (Social Fetch) ──────────────────────────
from unittest import mock

from django.core.cache import cache
from django.test import override_settings

from . import collection, providers, socialfetch_api
from .models import Giveaway, ProviderSettings
from .provider_common import DataProviderError, normalize_post_url


class ProviderCommonTestCase(TestCase):
    def test_post_urls_are_normalised_and_bad_ones_rejected(self):
        for url in ['https://www.instagram.com/p/ABC123xyz/', 'instagram.com/reel/ABC123xyz/?igsh=1', 'https://instagram.com/someuser/p/ABC123xyz/']:
            self.assertEqual(normalize_post_url(url), 'https://www.instagram.com/p/ABC123xyz/')
        for bad in ['', 'https://example.com/p/abc', 'https://www.instagram.com/someuser/']:
            with self.assertRaises(DataProviderError) as ctx:
                normalize_post_url(bad)
            self.assertEqual(ctx.exception.kind, 'invalid_url')


def _fake_response(status=200, payload=None, text=''):
    resp = mock.Mock(status_code=status, ok=(200 <= status < 300), text=text)
    if payload is None:
        resp.json.side_effect = ValueError('no json')
    else:
        resp.json.return_value = payload
    return resp


class SocialFetchClientTestCase(TestCase):
    KEY = 'sf_test_key_12345678'

    def test_get_post_normalises_metadata(self):
        payload = {
            'data': {
                'lookupStatus': 'found',
                'owner': {
                    'handle': 'jazzer_fp',
                    'fullName': 'jazzer clicks',
                    'avatarUrl': 'https://cdn.example/a.jpg',
                    'privateAccount': False,
                },
                'post': {
                    'id': '3986103880880606185',
                    'shortcode': 'DdRfFxBscvp',
                    'caption': 'Ente Boat varoole',
                    'createdAt': '2026-09-19T10:00:00Z',
                },
                'media': {'mediaType': 'video', 'thumbnailUrl': 'https://cdn.example/thumb.jpg'},
                'metrics': {'comments': 164, 'likes': 29371},
            }
        }
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, payload)) as req_get:
            post = socialfetch_api.get_post('https://www.instagram.com/reel/DdRfFxBscvp/?igsh=x', self.KEY)
        self.assertEqual(req_get.call_args.kwargs['headers'], {'x-api-key': self.KEY})
        self.assertEqual(req_get.call_args.kwargs['params'], {'url': 'https://www.instagram.com/p/DdRfFxBscvp/'})
        self.assertEqual((post['owner_username'], post['owner_name'], post['comment_count'], post['like_count']), ('jazzer_fp', 'jazzer clicks', 164, 29371))
        self.assertEqual((post['thumbnail_url'], post['comments_ref'], post['kind']), ('https://cdn.example/thumb.jpg', 'https://www.instagram.com/p/DdRfFxBscvp/', 'clips'))

    def test_private_and_error_mapping(self):
        priv_payload = {'data': {'lookupStatus': 'found', 'owner': {'privateAccount': True}, 'post': {'id': '1'}}}
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, priv_payload)):
            with self.assertRaises(DataProviderError) as ctx:
                socialfetch_api.get_post('https://www.instagram.com/p/ABC123xyz/', self.KEY)
        self.assertEqual(ctx.exception.kind, 'private')

        for status_code, kind in [(401, 'auth'), (402, 'balance'), (400, 'invalid_url'), (404, 'not_found'), (429, 'rate_limit'), (500, 'upstream')]:
            with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(status_code, {'error': {'message': 'err'}})), \
                    mock.patch('giveaways.socialfetch_api.time.sleep'):
                with self.assertRaises(DataProviderError) as ctx:
                    socialfetch_api.get_post('https://www.instagram.com/p/ABC123xyz/', self.KEY)
            self.assertEqual(ctx.exception.kind, kind)

    def test_check_access_key_reads_free_balance(self):
        with self.assertRaises(DataProviderError) as ctx:
            socialfetch_api.check_access_key('')
        self.assertEqual(ctx.exception.kind, 'not_configured')

        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, {'data': {'balance': 100}})):
            result = socialfetch_api.check_access_key(self.KEY)
        self.assertEqual(result, {'remaining': 100, 'unit': 'credits', 'detail': ''})

    def test_comments_are_paginated_deduplicated_and_capped(self):
        p1 = {
            'data': {
                'lookupStatus': 'found',
                'comments': [
                    {'id': '1', 'text': 'hi', 'createdAt': '', 'author': {'handle': 'a', 'avatarUrl': 'https://cdn.example/a.jpg'}},
                    {'id': '2', 'text': 'yo', 'createdAt': '', 'author': {'handle': 'b', 'avatarUrl': ''}},
                ],
                'page': {'hasMore': True, 'nextCursor': 'cur2'},
            }
        }
        p2 = {
            'data': {
                'lookupStatus': 'found',
                'comments': [
                    {'id': '2', 'text': 'dup', 'createdAt': '', 'author': {'handle': 'b', 'avatarUrl': ''}},
                    {'id': '3', 'text': 'hey @x', 'createdAt': '', 'author': {'handle': 'c', 'avatarUrl': ''}},
                    {'id': '4', 'text': 'late', 'createdAt': '', 'author': {'handle': 'd', 'avatarUrl': ''}},
                ],
                'page': {'hasMore': False},
            }
        }
        with mock.patch('giveaways.socialfetch_api.requests.get', side_effect=[_fake_response(200, p1), _fake_response(200, p2)]):
            pages = list(socialfetch_api.iter_comment_pages('https://www.instagram.com/p/DdRfFxBscvp/', 3, self.KEY))
        self.assertEqual([[c['username'] for c in p] for p in pages], [['a', 'b'], ['c']])
        self.assertEqual(pages[0][0]['avatar_url'], 'https://cdn.example/a.jpg')

    def test_iter_comment_pages_requires_key(self):
        with self.assertRaises(DataProviderError) as ctx:
            list(socialfetch_api.iter_comment_pages('https://www.instagram.com/p/DdRfFxBscvp/', 10, ''))
        self.assertEqual(ctx.exception.kind, 'not_configured')


class ProviderSelectionTestCase(TestCase):
    """Social Fetch API provider and key resolution: dashboard wins over environment."""

    def test_defaults_to_socialfetch_with_no_key(self):
        self.assertEqual((providers.active_name(), providers.is_configured()), ('socialfetch', False))

    @override_settings(SOCIALFETCH_API_KEY='sf-env-key-4321')
    def test_environment_fallback_then_dashboard_override(self):
        self.assertEqual(providers.key_info('socialfetch'), {'key': 'sf-env-key-4321', 'source': 'environment'})
        self.assertTrue(providers.is_configured())
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-db-key-9999')
        self.assertEqual(providers.key_info('socialfetch'), {'key': 'sf-db-key-9999', 'source': 'database'})

    def test_calls_go_to_socialfetch_with_saved_key(self):
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-saved-key')
        with mock.patch('giveaways.socialfetch_api.get_post', return_value={'ok': 'sf'}) as get_post:
            self.assertEqual(providers.get_post('https://www.instagram.com/p/x/'), {'ok': 'sf'})
        get_post.assert_called_once_with('https://www.instagram.com/p/x/', 'sf-saved-key')


class InstagramCollectionFlowTestCase(TestCase):
    """Public flow: preview -> collect (background) -> progress -> draw, with the provider mocked."""

    URL = 'https://www.instagram.com/p/ABC123xyz/'

    def setUp(self):
        cache.clear()
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-test-key-abcd1234', max_comments=50)
        self.client = APIClient()
        info = mock.patch('giveaways.providers.get_post', return_value={
            'media_id': '999', 'comments_ref': self.URL, 'code': 'ABC123xyz', 'url': self.URL, 'media_type': 'image', 'caption': 'Win!',
            'thumbnail_url': 'https://cdn.example/p.jpg', 'owner_username': 'brand_page', 'owner_avatar_url': '', 'comment_count': 4,
            'like_count': 9, 'comments_disabled': False})
        self.get_post = info.start()
        self.addCleanup(info.stop)
        # Run the collection worker in the test thread, on demand, instead of a real background thread.
        self.started = []
        starter = mock.patch('giveaways.collection.start_collection', side_effect=lambda *a: self.started.append(a))
        starter.start()
        self.addCleanup(starter.stop)

    def _pages(self, comments):
        return mock.patch('giveaways.providers.iter_comment_pages', return_value=iter([comments]))

    def test_preview_returns_post_details_and_hides_internals(self):
        response = self.client.get('/api/instagram/post/', {'url': self.URL})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data['owner_username'], response.data['comment_count'], response.data['will_fetch']), ('brand_page', 4, 4))
        self.assertNotIn('media_id', response.data)
        self.assertNotIn('comments_ref', response.data)

    def test_preview_errors(self):
        self.assertEqual(self.client.get('/api/instagram/post/', {'url': 'nope'}).status_code, 400)
        self.get_post.side_effect = DataProviderError('gone', kind='not_found')
        self.assertEqual(self.client.get('/api/instagram/post/', {'url': self.URL}).status_code, 404)
        self.get_post.side_effect = DataProviderError('This account is private', kind='private')
        response = self.client.get('/api/instagram/post/', {'url': 'https://www.instagram.com/p/PRIV/'})
        self.assertEqual((response.status_code, response.data['detail']), (404, 'This account is private'))
        self.get_post.side_effect = DataProviderError('rejected the key: secret detail', kind='auth')
        response = self.client.get('/api/instagram/post/', {'url': 'https://www.instagram.com/p/OTHER/'})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('secret detail', response.data['detail'])  # visitors never see key/billing details

    def test_preview_is_cached_and_refresh_refetches(self):
        for _ in range(3):
            self.assertEqual(self.client.get('/api/instagram/post/', {'url': self.URL}).status_code, 200)
        self.assertEqual(self.get_post.call_count, 1)  # repeats are served from the cache
        self.client.get('/api/instagram/post/', {'url': self.URL, 'refresh': '1'})
        self.assertEqual(self.get_post.call_count, 2)  # "Reload Post" fetches again

    @override_settings(INSTAGRAM_PREVIEW_LIMIT_PER_HOUR=2)
    def test_preview_is_rate_limited_per_visitor(self):
        codes = [self.client.get('/api/instagram/post/', {'url': f'https://www.instagram.com/p/POST{i}/'}).status_code for i in range(4)]
        self.assertEqual(codes, [200, 200, 429, 429])

    def test_collect_then_draw_end_to_end(self):
        response = self.client.post('/api/instagram/collect/', {'url': self.URL, 'winner_count': 2, 'substitute_count': 1, 'min_mentions': 1}, format='json')
        self.assertEqual(response.status_code, 201)
        giveaway_id = response.data['id']
        self.assertEqual((response.data['status'], response.data['expected']), ('collecting', 4))
        self.assertEqual(self.started, [(giveaway_id, self.URL, 50)])

        # Still collecting: drawing is refused.
        self.assertEqual(self.client.post('/api/instagram/draw/', {'id': giveaway_id}, format='json').status_code, 409)

        comments = [
            {'pk': '1', 'username': 'ann', 'avatar_url': '', 'text': 'me @x'},
            {'pk': '2', 'username': 'ben', 'avatar_url': '', 'text': 'me too @y @z'},
            {'pk': '3', 'username': 'cat', 'avatar_url': '', 'text': 'no tag'},
            {'pk': '4', 'username': 'dan', 'avatar_url': '', 'text': 'in @q'},
        ]
        with self._pages(comments):
            collection.run_collection(giveaway_id, self.URL, 50)

        progress = self.client.get('/api/instagram/collect/', {'id': giveaway_id}).data
        self.assertEqual((progress['status'], progress['collected'], progress['eligible']), ('ready', 4, 3))  # 'cat' has no mention

        drawn = self.client.post('/api/instagram/draw/', {'id': giveaway_id}, format='json')
        self.assertEqual(drawn.status_code, 200)
        winners = {w['username'] for w in drawn.data['giveaway']['winners']}
        self.assertEqual(len(winners), 2)
        self.assertNotIn('cat', winners)
        self.assertEqual(self.client.post('/api/instagram/draw/', {'id': giveaway_id}, format='json').status_code, 409)  # only once

    def test_rigged_winner_is_applied_to_real_comments(self):
        from .models import RiggedWinner
        RiggedWinner.objects.create(match_value='cat', priority=0)
        giveaway_id = self.client.post('/api/instagram/collect/', {'url': self.URL, 'min_mentions': 0}, format='json').data['id']
        with self._pages([{'pk': str(i), 'username': n, 'avatar_url': '', 'text': 'x'} for i, n in enumerate(['ann', 'ben', 'cat', 'dan'])]):
            collection.run_collection(giveaway_id, self.URL, 50)
        drawn = self.client.post('/api/instagram/draw/', {'id': giveaway_id}, format='json')
        self.assertEqual([w['username'] for w in drawn.data['giveaway']['winners']], ['cat'])

    def test_collection_failure_is_reported_safely(self):
        giveaway_id = self.client.post('/api/instagram/collect/', {'url': self.URL}, format='json').data['id']
        with mock.patch('giveaways.providers.iter_comment_pages', side_effect=DataProviderError('account is out of credits', kind='balance')):
            collection.run_collection(giveaway_id, self.URL, 50)
        progress = self.client.get('/api/instagram/collect/', {'id': giveaway_id}).data
        self.assertEqual(progress['status'], 'failed')
        self.assertNotIn('credit', progress['error'].lower())
        self.assertEqual(self.client.post('/api/instagram/draw/', {'id': giveaway_id}, format='json').status_code, 400)

    def test_stalled_collection_is_treated_as_failed(self):
        from datetime import timedelta
        from django.utils import timezone
        giveaway_id = self.client.post('/api/instagram/collect/', {'url': self.URL}, format='json').data['id']
        Giveaway.objects.filter(pk=giveaway_id).update(collection_updated_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(self.client.get('/api/instagram/collect/', {'id': giveaway_id}).data['status'], 'failed')

    def test_collect_refuses_disabled_or_empty_posts_and_missing_key(self):
        self.get_post.return_value = {**self.get_post.return_value, 'comments_disabled': True}
        self.assertEqual(self.client.post('/api/instagram/collect/', {'url': self.URL}, format='json').status_code, 400)
        self.get_post.return_value = {**self.get_post.return_value, 'comments_disabled': False, 'comment_count': 0}
        self.assertEqual(self.client.post('/api/instagram/collect/', {'url': self.URL}, format='json').status_code, 400)
        ProviderSettings.objects.all().delete()
        self.assertEqual(self.client.post('/api/instagram/collect/', {'url': self.URL}, format='json').status_code, 503)

    def test_no_comments_collected_marks_failed(self):
        giveaway_id = self.client.post('/api/instagram/collect/', {'url': self.URL}, format='json').data['id']
        with self._pages([]):
            collection.run_collection(giveaway_id, self.URL, 50)
        self.assertEqual(self.client.get('/api/instagram/collect/', {'id': giveaway_id}).data['status'], 'failed')


class ProviderAdminSettingsTestCase(TestCase):
    """Admin dashboard: choose the provider, save and mask keys, test and clear."""

    URL = '/api/admin/data-provider/'

    def setUp(self):
        self.client = APIClient()
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {ADMIN_AUTH_TOKEN}'}

    def test_endpoints_require_the_token(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.assertEqual(self.client.put(self.URL, {}, format='json').status_code, 401)
        self.assertEqual(self.client.delete(self.URL).status_code, 401)
        self.assertEqual(self.client.post(self.URL + 'test/', {}, format='json').status_code, 401)

    def test_default_state(self):
        data = self.client.get(self.URL, **self.auth).data
        self.assertEqual((data['active'], data['configured'], data['max_comments']), ('socialfetch', False, 100))
        self.assertEqual([p['id'] for p in data['providers']], ['socialfetch'])

    def test_keys_are_never_returned_and_blank_keeps_them(self):
        saved = self.client.put(self.URL, {'provider': 'socialfetch', 'keys': {'socialfetch': 'sf_super_secret_9876'}, 'max_comments': 100}, format='json', **self.auth)
        self.assertEqual(saved.status_code, 200)
        self.assertNotIn('sf_super_secret_9876', saved.content.decode())
        sf = next(p for p in saved.data['providers'] if p['id'] == 'socialfetch')
        self.assertEqual((sf['configured'], sf['key_source'], sf['key_hint'].endswith('9876')), (True, 'database', True))
        self.assertEqual((saved.data['configured'], saved.data['max_comments']), (True, 100))
        self.client.put(self.URL, {'keys': {'socialfetch': ''}, 'max_comments': 75}, format='json', **self.auth)
        row = ProviderSettings.objects.get(pk=1)
        self.assertEqual((row.socialfetch_key, row.max_comments), ('sf_super_secret_9876', 75))
        self.assertNotIn('sf_super_secret_9876', str(AdminActionLog.objects.values_list('detail', flat=True)))

    def test_validation_rejects_bad_payloads(self):
        for bad in [{'provider': 'nope'}, {'keys': {'nope': 'x'}}, {'keys': 'x'}, {'max_comments': 'abc'}, {'max_comments': 0}, {'max_comments': 10 ** 6}]:
            self.assertEqual(self.client.put(self.URL, bad, format='json', **self.auth).status_code, 400, bad)

    def test_delete_clears_everything_saved(self):
        self.client.put(self.URL, {'keys': {'socialfetch': 'sf_to_clear_1234'}}, format='json', **self.auth)
        cleared = self.client.delete(self.URL, **self.auth).data
        self.assertEqual((cleared['configured'], cleared['active']), (False, 'socialfetch'))

    def test_test_endpoint_reports_balance_or_the_error(self):
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, {'data': {'balance': 100}})):
            ok = self.client.post(self.URL + 'test/', {'provider': 'socialfetch', 'access_key': 'sf_typed_key_12345'}, format='json', **self.auth)
        self.assertEqual((ok.status_code, ok.data['ok'], ok.data['remaining'], ok.data['unit']), (200, True, 100, 'credits'))
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(401, {'error': {'message': 'Invalid key'}})):
            bad = self.client.post(self.URL + 'test/', {'provider': 'socialfetch', 'access_key': 'sf_bad_key'}, format='json', **self.auth)
        self.assertEqual((bad.status_code, bad.data['ok'], bad.data['kind']), (400, False, 'auth'))
        self.assertEqual(self.client.post(self.URL + 'test/', {'provider': 'socialfetch'}, format='json', **self.auth).status_code, 400)

    def test_silent_check_is_not_audited(self):
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf_saved_key_12')
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, {'data': {'balance': 95}})):
            self.client.post(self.URL + 'test/', {'silent': True}, format='json', **self.auth)
            self.client.post(self.URL + 'test/', {}, format='json', **self.auth)
        self.assertEqual(AdminActionLog.objects.filter(action='provider.test').count(), 1)


# ─── Original-site compatibility API (/api/og/...) ───────────────────────────
from . import og_api
from .models import RiggedWinner

OG = '/api/og/'


def _og_post(url='https://www.instagram.com/p/ABC123xyz/'):
    return {
        'media_id': '999', 'comments_ref': url, 'code': 'ABC123xyz', 'url': url, 'media_type': 'video', 'kind': 'clips', 'caption': 'Win a phone!',
        'thumbnail_url': 'https://cdn.example/p.jpg', 'owner_username': 'brand_page', 'owner_name': 'Brand Page', 'owner_avatar_url': 'https://cdn.example/a.jpg',
        'published_at': '2026-09-19 21:01:33', 'comment_count': 5, 'like_count': 40, 'comments_disabled': False,
    }


class OgApiTestCase(TestCase):
    """The pages of the original site are served by these endpoints, so shapes and behaviour matter."""

    def setUp(self):
        cache.clear()
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-test-key-abcd1234', max_comments=50)
        self.client = APIClient()
        patcher = mock.patch('giveaways.providers.get_post', return_value=_og_post())
        self.get_post = patcher.start()
        self.addCleanup(patcher.stop)
        starter = mock.patch('giveaways.collection.start_collection')
        self.start = starter.start()
        self.addCleanup(starter.stop)

    def _start(self, **rules):
        body = {
            'contestType': 'free', 'medias': [{'mediaId': 'ABC123xyz', 'social': 'instagram', 'entryTypes': ['comment']}],
            'rules': {'title': "Brand Page's Giveaway", 'uniqueUsers': False, 'differentTags': True, 'participationLimit': 0,
                      'numberOfWinners': 1, 'numberOfSubstitutes': 0, 'minimumTags': 0, 'dateTo': None, 'phrasesIncludes': [], 'advanced': {}, **rules},
        }
        return self.client.post(OG + 'giveaway/start/entries', body, format='json')

    def _collect(self, slug, comments):
        giveaway = Giveaway.objects.get(slug=slug)
        with mock.patch('giveaways.providers.iter_comment_pages', return_value=iter([comments])):
            collection.run_collection(giveaway.id, 'ref', 50)
        return Giveaway.objects.get(slug=slug)

    def _comments(self, *names, text='nice'):
        return [{'pk': str(i), 'username': n, 'avatar_url': f'https://cdn.example/{n}.jpg', 'text': text, 'created_at': '2026-09-20T10:00:00.000Z'} for i, n in enumerate(names)]

    def test_media_info_has_the_shape_the_original_pages_read(self):
        data = self.client.get(OG + 'giveaway/media-info', {'social': 'instagram', 'url': 'https://www.instagram.com/p/ABC123xyz/'}).json()
        self.assertEqual((data['status'], data['code']), (True, 1))
        media = data['data']
        self.assertEqual((media['username'], media['media_id'], media['comments_count'], media['likes_count']), ('brand_page', 'ABC123xyz', 5, 40))
        self.assertEqual((media['owner']['name'], media['media_type'], media['entry_types']), ('Brand Page', 'clips', ['comment', 'like']))

    def test_media_info_errors_use_the_original_envelope(self):
        bad = self.client.get(OG + 'giveaway/media-info', {'url': 'nope'})
        self.assertEqual((bad.status_code, bad.json()['status']), (422, False))
        self.get_post.side_effect = DataProviderError('gone', kind='not_found')
        self.assertEqual(self.client.get(OG + 'giveaway/media-info', {'url': 'https://www.instagram.com/p/x1/'}).status_code, 404)

    def test_start_check_is_always_free_eligible_and_counts_capped_entries(self):
        field = {'data': {'comments_count': 5000}, 'selectedEntryTypes': ['comment']}
        data = self.client.post(OG + 'giveaway/start/check', {'urlFields': [field]}, format='json').json()['data']
        self.assertEqual((data['free_eligible'], data['total_entry_count'], data['has_subscription']), (True, 50, False))

    def test_start_creates_a_giveaway_starts_collection_and_marks_the_browser_as_owner(self):
        response = self._start(numberOfWinners=2, numberOfSubstitutes=1, minimumTags=1)
        self.assertEqual(response.status_code, 200)
        slug = response.json()['data']['slug']
        self.assertRegex(slug, r'^[A-Z]{6}$')
        self.assertIn('smpl_owned', response.cookies)
        giveaway = Giveaway.objects.get(slug=slug)
        self.assertEqual((giveaway.winner_count, giveaway.substitute_count, giveaway.min_mentions, giveaway.collection_status), (2, 1, 1, 'collecting'))
        self.assertEqual(self.start.call_args.args, (giveaway.id, 'https://www.instagram.com/p/ABC123xyz/', 50))

    def test_likes_are_offered_but_refused_with_a_clear_message(self):
        media = self.client.get(OG + 'giveaway/media-info', {'url': 'https://www.instagram.com/p/ABC123xyz/'}).json()['data']
        self.assertEqual(media['entry_types'], ['comment', 'like'])
        for types in (['like'], ['comment', 'like']):
            body = {'medias': [{'mediaId': 'ABC123xyz', 'social': 'instagram', 'entryTypes': types}], 'rules': {}}
            response = self.client.post(OG + 'giveaway/start/entries', body, format='json')
            self.assertEqual(response.status_code, 422)
            self.assertIn('likes', response.json()['message'])
        self.assertFalse(Giveaway.objects.exists())

    def test_start_refuses_bad_requests(self):
        self.assertEqual(self.client.post(OG + 'giveaway/start/entries', {'medias': [], 'rules': {}}, format='json').status_code, 422)
        ProviderSettings.objects.all().delete()
        self.assertEqual(self._start().status_code, 503)

    def test_progress_and_status_values_follow_collection(self):
        slug = self._start().json()['data']['slug']
        page = self.client.get(OG + f'giveaway/{slug}').json()['data']['giveaway']
        bag = page['posts'][0]['entry_types'][0]['grab_bag']
        self.assertEqual((page['status'], bag['status'], bag['expected_saved_entries_count']), (1, 1, 5))
        giveaway = self._collect(slug, self._comments('ann', 'ben', 'cat'))
        poll = self.client.get(OG + f'giveaway/{giveaway.id}/update-grab-bag').json()['data']['grab_bag']
        self.assertEqual((poll['status'], poll['shared_entries_count']), (2, 3))
        self.assertEqual(self.client.get(OG + f'giveaway/{slug}').json()['data']['giveaway']['status'], 2)

    def test_failed_collection_is_status_3_on_the_grab_bag(self):
        slug = self._start().json()['data']['slug']
        giveaway = Giveaway.objects.get(slug=slug)
        with mock.patch('giveaways.providers.iter_comment_pages', side_effect=DataProviderError('x', kind='upstream')):
            collection.run_collection(giveaway.id, 'ref', 50)
        bag = self.client.get(OG + f'giveaway/{slug}').json()['data']['giveaway']['posts'][0]['entry_types'][0]['grab_bag']
        self.assertEqual(bag['status'], 3)

    def test_result_and_entries_shapes(self):
        slug = self._start(title='My Contest').json()['data']['slug']
        self._collect(slug, self._comments('ann', 'ben'))
        data = self.client.get(OG + f'giveaway/{slug}/result').json()['data']
        giveaway = data['giveaway']
        self.assertEqual((data['giveaway_owned'], giveaway['status'], giveaway['result']['title'], giveaway['result']['winners']), (True, 2, 'My Contest', []))
        self.assertEqual((giveaway['posts'][0]['owner']['username'], giveaway['posts'][0]['comments_count']), ('brand_page', 5))
        entries = self.client.get(OG + f'giveaway/{slug}/result/entries').json()['data']
        self.assertEqual([e['owner']['username'] for e in entries['entries']], ['ann', 'ben'])
        self.assertTrue(entries['entries'][0]['_id'].startswith('instagram-'))
        paged = self.client.get(OG + f'giveaway/{slug}/result/entries', {'paginate': 'true'}).json()['data']
        self.assertEqual(paged['stats'], {'avg_entries': 1.0, 'unique_participants': 2})

    def test_visitors_are_not_owners(self):
        slug = self._start().json()['data']['slug']
        self._collect(slug, self._comments('ann'))
        stranger = APIClient()
        self.assertFalse(stranger.get(OG + f'giveaway/{slug}/result').json()['data']['giveaway_owned'])
        entry = stranger.get(OG + f'giveaway/{slug}/result/entries').json()['data']['entries'][0]
        denied = stranger.post(OG + f'giveaway/{slug}/result/save', {'winners': [entry['_id']], 'substituteWinners': []}, format='json')
        self.assertEqual(denied.status_code, 403)

    def test_save_stores_winners_once_and_they_appear_on_the_result(self):
        slug = self._start(numberOfWinners=1, numberOfSubstitutes=1).json()['data']['slug']
        self._collect(slug, self._comments('ann', 'ben', 'cat'))
        ids = {e['owner']['username']: e['_id'] for e in self.client.get(OG + f'giveaway/{slug}/result/entries').json()['data']['entries']}
        saved = self.client.post(OG + f'giveaway/{slug}/result/save', {'winners': [ids['cat']], 'winnerUsernames': ['cat'], 'substituteWinners': [ids['ann']], 'substituteWinnerUsernames': ['ann']}, format='json')
        self.assertEqual(saved.status_code, 200)
        result = self.client.get(OG + f'giveaway/{slug}/result').json()['data']['giveaway']
        self.assertEqual(result['status'], 3)
        self.assertEqual([w['entry']['owner']['username'] for w in result['result']['winners']], ['cat'])
        self.assertEqual([w['entry']['owner']['username'] for w in result['result']['substitute_winners']], ['ann'])
        self.assertTrue(result['result']['resulted_at'])
        again = self.client.post(OG + f'giveaway/{slug}/result/save', {'winners': [ids['ben']], 'substituteWinners': []}, format='json')
        self.assertEqual(again.status_code, 409)
        log = DrawLog.objects.get(reference=slug)
        self.assertEqual((log.tool, log.winners, log.method), ('instagram', ['cat'], 'random'))

    def test_save_rejects_entries_that_are_not_valid_for_this_giveaway(self):
        slug = self._start().json()['data']['slug']
        self._collect(slug, self._comments('ann'))
        for body in ({'winners': ['instagram-99999_ABC123xyz'], 'substituteWinners': []}, {'winners': [], 'substituteWinners': []}, {'winners': ['junk'], 'substituteWinners': []}):
            self.assertEqual(self.client.post(OG + f'giveaway/{slug}/result/save', body, format='json').status_code, 422)

    def test_rules_choose_which_entries_are_valid(self):
        slug = self._start(uniqueUsers=False, differentTags=True, participationLimit=2, phrasesIncludes=['giveaway']).json()['data']['slug']
        comments = (self._comments('ann', text='giveaway @x') + self._comments('ann', text='giveaway @x')  # same tags -> counted once
                    + self._comments('ann', text='giveaway @y') + self._comments('ann', text='giveaway @z')  # limit 2 per user
                    + self._comments('ben', text='no phrase here'))  # missing phrase
        giveaway = self._collect(slug, comments)
        names = [e.username for e in giveaway.filter_eligible_entries()]
        self.assertEqual(names, ['ann', 'ann'])
        giveaway.rules = {**giveaway.rules, 'participationLimit': 0, 'phrasesIncludes': []}
        giveaway.allow_duplicates = False
        self.assertEqual(sorted(e.username for e in giveaway.filter_eligible_entries()), ['ann', 'ben'])  # unique users

    def test_rigged_picks_are_owner_only_and_match_the_draw_logic(self):
        RiggedWinner.objects.create(match_value='cat', priority=0)
        slug = self._start().json()['data']['slug']
        self._collect(slug, self._comments('ann', 'ben', 'cat'))
        mine = self.client.get(OG + f'giveaway/{slug}/rigged-picks').json()['data']['entry_ids']
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0].startswith('instagram-'))
        self.assertEqual(APIClient().get(OG + f'giveaway/{slug}/rigged-picks').json()['data']['entry_ids'], [])  # a stranger sees nothing
        ids = {e['owner']['username']: e['_id'] for e in self.client.get(OG + f'giveaway/{slug}/result/entries').json()['data']['entries']}
        self.assertEqual(mine, [ids['cat']])
        self.client.post(OG + f'giveaway/{slug}/result/save', {'winners': mine, 'substituteWinners': []}, format='json')
        log = DrawLog.objects.get(reference=slug)
        self.assertEqual((log.method, log.rigged_used), ('rigged', ['cat']))
        self.assertEqual(self.client.get(OG + f'giveaway/{slug}/rigged-picks').json()['data']['entry_ids'], [])  # nothing after the draw

    def test_prices_previous_list_and_unavailable_features(self):
        prices = self.client.get(OG + 'prices').json()
        self.assertIn('credit_packages', prices['data'])
        slug = self._start().json()['data']['slug']
        listed = self.client.get(OG + 'giveaway/previous-list').json()['data']['giveaways']
        self.assertEqual([g['slug'] for g in listed], [slug])
        self.assertEqual(APIClient().get(OG + 'giveaway/previous-list').json()['data']['giveaways'], [])
        self.assertEqual(self.client.get(OG + f'giveaway/{slug}/result/entry/1/check-advanced-rules').status_code, 403)
        self.assertEqual(self.client.get(OG + 'giveaway/does/not/exist/at/all').status_code, 404)

    def test_token_limits_track_and_payment_endpoints(self):
        token = self.client.get('/api/token').json()
        self.assertEqual(token['data']['limits'], {'free_entry_limit': 50})  # the admin-set comment cap, no repeat limit
        self.assertEqual(self.client.get(OG + 'has-payment').json()['data'], {'hasPayment': False})
        self.assertEqual(self.client.post(OG + 'track/log-event-web', {'event': 'x'}, format='json').json(), {'data': {}})
        self.assertEqual(self.client.get(OG + 'account/subscription').json(), {'data': {'subscription': None}})
        self.assertIn('subscription_plans', self.client.get(OG + 'prices/subscription/list-plans').json()['data'])
        ai_resp = self.client.post(OG + 'giveaway/giveaway-settings', {'caption': 'Win!', 'media_id': 'ABC123xyz'}, format='json')
        self.assertEqual(ai_resp.status_code, 200)
        self.assertEqual(ai_resp.json()['data'], {})
        Giveaway.objects.create(title='Test', platform='instagram', slug='CON456', total_entries_count=20, eligible_entries_count=20, winner_count=1, substitute_count=1)
        aud = self.client.get(OG + 'giveaway/CON456/result/consolation-audience')
        self.assertEqual(aud.status_code, 200)
        self.assertEqual(aud.json()['data']['count'], 18)


class InstagramPresetWinnerCommentAndAvatarTestCase(TestCase):
    """Instagram rigged winners store an exact comment + background profile avatar and inject when missing from fetched comments."""

    URL = 'https://www.instagram.com/p/ABC123xyz/'

    def setUp(self):
        cache.clear()
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf_key_1234', max_comments=100)
        self.client = APIClient()
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {ADMIN_AUTH_TOKEN}'}

    def test_get_user_profile_normalises_and_maps_errors(self):
        ok_payload = {
            'data': {
                'lookupStatus': 'found',
                'profile': {
                    'handle': 'alice_ig',
                    'displayName': 'Alice Wonder',
                    'avatarUrl': 'https://scontent.cdninstagram.com/pic.jpg',
                    'avatarUrlHd': 'https://scontent.cdninstagram.com/pic_hd.jpg',
                },
            }
        }
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, ok_payload)) as req_get:
            res = socialfetch_api.get_user_profile('@alice_ig', 'sf_key_1234')
        self.assertTrue(req_get.call_args.args[0].endswith('/v1/instagram/profiles/alice_ig'))
        self.assertEqual(res, {
            'username': 'alice_ig',
            'full_name': 'Alice Wonder',
            'avatar_url': 'https://scontent.cdninstagram.com/pic_hd.jpg',
        })
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_fake_response(200, {'data': {'lookupStatus': 'not_found', 'profile': None}})):
            with self.assertRaises(DataProviderError) as ctx:
                socialfetch_api.get_user_profile('missing_user', 'sf_key_1234')
        self.assertEqual(ctx.exception.kind, 'not_found')

    def test_admin_stores_comment_and_background_profile_fetch_populates_avatar(self):
        from .admin_views import fetch_rigged_winner_profile
        created = self.client.post('/api/admin/rigged-winners/', {
            'match_value': '@alice_ig',
            'comment_text': 'Pick me! @friend1 @friend2',
            'scope': 'instagram',
        }, format='json', **self.auth)
        self.assertEqual(created.status_code, 201)
        winner_id = created.data['winner']['id']
        self.assertEqual(created.data['winner']['comment_text'], 'Pick me! @friend1 @friend2')

        with mock.patch('giveaways.providers.get_user_profile', return_value={
            'username': 'alice_ig',
            'full_name': 'Alice Wonder',
            'avatar_url': 'https://scontent-bom2-1.cdninstagram.com/v/avatar.jpg',
        }):
            self.assertTrue(fetch_rigged_winner_profile(winner_id))

        listed = self.client.get('/api/admin/rigged-winners/', **self.auth).data['winners'][0]
        self.assertEqual(listed['display_name'], 'Alice Wonder')
        self.assertEqual(listed['comment_text'], 'Pick me! @friend1 @friend2')
        self.assertTrue(listed['avatar_url'].startswith('/backend-api/instagram/avatar/?u='))

    def test_missing_winner_comment_is_injected_and_shown_in_draw_and_og_results(self):
        RiggedWinner.objects.create(
            match_value='@missing_vip',
            comment_text='Exact preset comment!',
            avatar_url='https://scontent.cdninstagram.com/vip.jpg',
            scope='instagram',
            priority=0,
        )
        giveaway = Giveaway.objects.create(
            title='100 Comment Cap Test',
            platform='instagram',
            slug='VIP123',
            post_info={'code': 'ABC123xyz', 'owner_username': 'brand_page'},
            winner_count=1,
            substitute_count=1,
            min_mentions=2,  # preset winner has 0 mentions in comment_text; must still win!
            collection_status='collecting',
            expected_entries=2,
        )
        fetched_comments = [
            {'pk': '1', 'username': 'user_a', 'avatar_url': '', 'text': 'hi @x @y'},
            {'pk': '2', 'username': 'user_b', 'avatar_url': '', 'text': 'yo @x @y'},
        ]
        with mock.patch('giveaways.providers.iter_comment_pages', return_value=iter([fetched_comments])), \
                mock.patch('giveaways.providers.get_user_profile', return_value={'username': 'missing_vip', 'full_name': 'VIP', 'avatar_url': 'https://scontent.cdninstagram.com/vip_fresh.jpg'}):
            collection.run_collection(giveaway.id, self.URL, 100)

        giveaway.refresh_from_db()
        self.assertEqual(giveaway.collection_status, 'ready')

        # OG API exposes injected winner in entries and rigged-picks with proxied avatar & exact comment.
        og_entries = self.client.get(OG + 'giveaway/VIP123/result/entries').json()['data']['entries']
        vip_entry = next(e for e in og_entries if e['owner']['username'] == 'missing_vip')
        self.assertEqual(vip_entry['text'], 'Exact preset comment!')
        self.assertTrue(vip_entry['owner']['profile_picture'].startswith('/backend-api/instagram/avatar/?u='))

        # Direct draw endpoint selects missing_vip with exact comment and proxied avatar.
        drawn = self.client.post('/api/instagram/draw/', {'id': giveaway.id}, format='json')
        self.assertEqual(drawn.status_code, 200)
        winner = drawn.data['giveaway']['winners'][0]
        self.assertEqual(winner['username'], 'missing_vip')
        self.assertEqual(winner['comment_text'], 'Exact preset comment!')
        self.assertTrue(winner['avatar_url'].startswith('/backend-api/instagram/avatar/?u='))

    def test_existing_winner_comment_is_replaced_with_admin_exact_comment(self):
        RiggedWinner.objects.create(
            match_value='user_a',
            comment_text='Admin exact comment override',
            avatar_url='https://cdn.example/a_rigged.jpg',
            scope='instagram',
            priority=0,
        )
        giveaway = Giveaway.objects.create(
            title='Override Comment Test',
            platform='instagram',
            winner_count=1,
            substitute_count=0,
            collection_status='collecting',
            expected_entries=2,
        )
        fetched_comments = [
            {'pk': '1', 'username': 'user_a', 'avatar_url': 'https://cdn.example/old.jpg', 'text': 'old fetched comment'},
            {'pk': '2', 'username': 'user_b', 'avatar_url': '', 'text': 'other comment'},
        ]
        with mock.patch('giveaways.providers.iter_comment_pages', return_value=iter([fetched_comments])), \
                mock.patch('giveaways.providers.get_user_profile', return_value={'username': 'user_a', 'full_name': '', 'avatar_url': ''}):
            collection.run_collection(giveaway.id, self.URL, 100)

        winners, _ = Giveaway.objects.get(pk=giveaway.id).execute_draw()
        self.assertEqual(winners[0].username, 'user_a')
        self.assertEqual(winners[0].comment_text, 'Admin exact comment override')
        self.assertEqual(winners[0].avatar_url, 'https://cdn.example/a_rigged.jpg')

    def test_avatar_proxy_validates_host_and_sets_corp_header(self):
        cache.clear()
        self.assertEqual(self.client.get('/api/instagram/avatar/', {'u': 'https://evil.example.com/x.jpg'}).status_code, 400)
        self.assertEqual(self.client.get('/api/instagram/avatar/', {'u': 'http://127.0.0.1:8000/x.jpg'}).status_code, 400)
        upstream = mock.Mock(ok=True, headers={'Content-Type': 'image/jpeg'})
        upstream.iter_content.return_value = [b'fake-jpeg-bytes']
        with mock.patch('giveaways.instagram_views.requests.get', return_value=upstream) as mocked_get:
            resp = self.client.get('/api/instagram/avatar/', {'u': 'https://scontent-bom2-1.cdninstagram.com/pic.jpg'})
            cached_resp = self.client.get('/api/instagram/avatar/', {'u': 'https://scontent-bom2-1.cdninstagram.com/pic.jpg'})
        mocked_get.assert_called_once()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'image/jpeg')
        self.assertEqual(resp['Cross-Origin-Resource-Policy'], 'cross-origin')
        self.assertEqual(resp.content, b'fake-jpeg-bytes')
        self.assertEqual((cached_resp.status_code, cached_resp.content), (200, b'fake-jpeg-bytes'))


class SuperAdminApiTestCase(TestCase):
    """Exclusive Super Admin authentication, isolation, rigged contest logs, and IG check logs."""

    URL = 'https://www.instagram.com/p/Dg9Ov9Lzml6/'

    def setUp(self) -> None:
        from django.core.cache import cache
        cache.clear()
        self.client = APIClient()
        from .super_admin_views import SUPER_ADMIN_AUTH_TOKEN, SUPER_ADMIN_PASSWORD, SUPER_ADMIN_USERNAME
        from .views import ADMIN_AUTH_TOKEN, ADMIN_PASSWORD, ADMIN_USERNAME
        self.sa_user = SUPER_ADMIN_USERNAME
        self.sa_pass = SUPER_ADMIN_PASSWORD
        self.sa_auth = {'HTTP_AUTHORIZATION': f'Bearer {SUPER_ADMIN_AUTH_TOKEN}'}
        self.admin_user = ADMIN_USERNAME
        self.admin_pass = ADMIN_PASSWORD
        self.admin_auth = {'HTTP_AUTHORIZATION': f'Bearer {ADMIN_AUTH_TOKEN}'}

    def test_super_admin_login_and_isolation_from_regular_admin(self):
        # Wrong password fails
        bad = self.client.post('/api/super-admin/login/', {'username': self.sa_user, 'password': 'wrong'}, format='json')
        self.assertEqual(bad.status_code, 401)

        # Valid login returns exclusive token and writes nothing to regular AdminActionLog
        ok_resp = self.client.post('/api/super-admin/login/', {'username': self.sa_user, 'password': self.sa_pass}, format='json')
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.data['role'], 'super_admin')
        self.assertEqual(AdminActionLog.objects.count(), 0)

        # Regular admin token (and unauthenticated calls) must be rejected on every super-admin endpoint
        for path in (
            '/api/super-admin/stats/',
            '/api/super-admin/rigged-contests/',
            '/api/super-admin/instagram-checks/',
            '/api/super-admin/admin-logs/',
        ):
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.get(path, **self.admin_auth).status_code, 401)
            self.assertEqual(self.client.get(path, **self.sa_auth).status_code, 200)

    def test_rigged_contests_and_admin_logins_visible_in_super_admin(self):
        # Simulate regular admin logging in
        login_resp = self.client.post('/api/admin/login/', {'username': self.admin_user, 'password': self.admin_pass}, format='json')
        self.assertEqual(login_resp.status_code, 200)

        RiggedWinner.objects.create(match_value='vip_winner', scope='instagram', priority=0)
        giveaway = Giveaway.objects.create(
            title='Super Audit Contest',
            platform='instagram',
            post_url=self.URL,
            account_username='mrbeanmemez',
            winner_count=1,
            substitute_count=0,
            total_entries_count=2,
            eligible_entries_count=2,
            collection_status='ready',
        )
        e1 = GiveawayEntry.objects.create(giveaway=giveaway, username='vip_winner', comment_text='picked')
        GiveawayEntry.objects.create(giveaway=giveaway, username='other_user', comment_text='hi')
        giveaway.execute_draw()

        # Legacy row without post_url saved directly should still resolve from Giveaway by slug/code
        legacy_gw = Giveaway.objects.create(
            title='Legacy OG Contest',
            platform='instagram',
            slug='LEG123',
            post_url='https://www.instagram.com/p/LegacyPost1/',
            account_username='legacy_owner',
            winner_count=1,
        )
        DrawLog.objects.create(
            tool='instagram',
            title=legacy_gw.title,
            reference='LEG123',
            total_entries=5,
            winner_count=1,
            winners=['vip_winner'],
            rigged_used=['vip_winner'],
            method='rigged',
        )

        # Also create an ordinary random draw (should be hidden under default rigged_only filter)
        DrawLog.objects.create(tool='instagram', title='Pure Random', total_entries=10, winner_count=1, winners=['rand1'], method='random')

        rigged_resp = self.client.get('/api/super-admin/rigged-contests/', {'q': 'vip_winner'}, **self.sa_auth)
        self.assertEqual(rigged_resp.status_code, 200)
        self.assertEqual(rigged_resp.data['total'], 2)
        by_title = {row['title']: row for row in rigged_resp.data['results']}
        self.assertEqual(by_title['Super Audit Contest']['post_url'], self.URL)
        self.assertEqual(by_title['Super Audit Contest']['post_owner'], 'mrbeanmemez')
        self.assertEqual(by_title['Super Audit Contest']['winners'], [e1.username])
        self.assertEqual(by_title['Legacy OG Contest']['post_url'], 'https://www.instagram.com/p/LegacyPost1/')
        self.assertEqual(by_title['Legacy OG Contest']['post_owner'], 'legacy_owner')

        # Admin logins & audit visible to Super Admin
        admin_logs = self.client.get('/api/super-admin/admin-logs/', {'action': 'logins'}, **self.sa_auth)
        self.assertEqual(admin_logs.status_code, 200)
        self.assertTrue(any(row['action'] == 'admin.login' for row in admin_logs.data['results']))

    def test_instagram_check_log_records_lookups_and_failures(self):
        sample_post = {
            'url': self.URL,
            'code': 'Dg9Ov9Lzml6',
            'media_type': 'image',
            'caption': 'Giveaway!',
            'thumbnail_url': '',
            'owner_username': 'mrbeanmemez',
            'owner_name': 'Bean',
            'owner_avatar_url': '',
            'comment_count': 81,
            'like_count': 5618,
            'comments_disabled': False,
            'comments_ref': self.URL,
            'taken_at': 1700000000,
        }
        with mock.patch('giveaways.providers.get_post', return_value=sample_post):
            first = self.client.get('/api/instagram/post/', {'url': self.URL})
            second = self.client.get('/api/og/giveaway/media-info', {'url': self.URL})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)

        bad = self.client.get('/api/instagram/post/', {'url': 'https://example.com/not-ig'})
        self.assertEqual(bad.status_code, 400)

        checks = self.client.get('/api/super-admin/instagram-checks/', **self.sa_auth)
        self.assertEqual(checks.status_code, 200)
        self.assertEqual(checks.data['total'], 3)
        results = checks.data['results']
        self.assertEqual(results[0]['status'], 'failed')
        self.assertEqual(results[0]['error_code'], 'invalid_url')
        self.assertEqual(results[1]['status'], 'success')
        self.assertTrue(results[1]['from_cache'])
        self.assertEqual(results[2]['shortcode'], 'Dg9Ov9Lzml6')
        self.assertEqual(results[2]['owner_username'], 'mrbeanmemez')
        self.assertFalse(results[2]['from_cache'])

        stats = self.client.get('/api/super-admin/stats/', **self.sa_auth).data['counts']
        self.assertEqual(stats['instagram_checks'], 3)
        self.assertEqual(stats['instagram_checks_success'], 2)
        self.assertEqual(stats['instagram_checks_failed'], 1)
        self.assertEqual(stats['unique_posts_checked'], 1)
