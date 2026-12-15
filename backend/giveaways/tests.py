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


# ─── Instagram data providers (Social Fetch / HikerAPI) ──────────────────────
from unittest import mock

from django.core.cache import cache
from django.test import override_settings

from . import brightdata_api, collection, hiker_api, providers, socialfetch_api
from .models import Giveaway, ProviderSettings
from .provider_common import DataProviderError, normalize_post_url


def _resp(status_code=200, body=None, text=''):
    response = mock.Mock(status_code=status_code, ok=200 <= status_code < 300, text=text)
    response.json.return_value = body if body is not None else {}
    return response


class ProviderCommonTestCase(TestCase):
    def test_post_urls_are_normalised_and_bad_ones_rejected(self):
        for url in ['https://www.instagram.com/p/ABC123xyz/', 'instagram.com/reel/ABC123xyz/?igsh=1', 'https://instagram.com/someuser/p/ABC123xyz/']:
            self.assertEqual(normalize_post_url(url), 'https://www.instagram.com/p/ABC123xyz/')
        for bad in ['', 'https://example.com/p/abc', 'https://www.instagram.com/someuser/']:
            with self.assertRaises(DataProviderError) as ctx:
                normalize_post_url(bad)
            self.assertEqual(ctx.exception.kind, 'invalid_url')


# Shaped like the real responses captured from https://api.socialfetch.dev
SF_POST = {'data': {
    'lookupStatus': 'found',
    'post': {'id': '3986103880880606185', 'shortcode': 'DdRfFxBscvp', 'url': 'https://www.instagram.com/reel/DdRfFxBscvp/', 'caption': 'Ente Boat varoole'},
    'owner': {'platformUserId': '1', 'handle': 'jazzer_fp', 'fullName': 'jazzer clicks', 'verified': False, 'avatarUrl': 'https://cdn.example/a.jpg', 'privateAccount': False},
    'metrics': {'likes': 29371, 'comments': 164, 'playCount': 220110},
    'media': {'mediaType': 'video', 'displayUrl': 'https://cdn.example/display.jpg', 'thumbnailUrl': 'https://cdn.example/thumb.jpg'},
}, 'meta': {'creditsCharged': 1}}


def _sf_comment(cid, handle, text):
    return {'id': cid, 'text': text, 'createdAt': '2026-09-20T10:00:00.000Z', 'likeCount': 0, 'replyCount': None,
            'author': {'handle': handle, 'platformUserId': cid, 'verified': False, 'avatarUrl': f'https://cdn.example/{handle}.jpg'}}


class SocialFetchClientTestCase(TestCase):
    KEY = 'sfk_test_key'

    def test_get_post_normalises_the_response_and_sends_the_key_header(self):
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(200, SF_POST)) as get:
            post = socialfetch_api.get_post('https://www.instagram.com/p/DdRfFxBscvp/?igsh=x', self.KEY)
        self.assertEqual(get.call_args.kwargs['headers'], {'x-api-key': self.KEY})
        self.assertEqual(get.call_args.kwargs['params'], {'url': 'https://www.instagram.com/p/DdRfFxBscvp/'})
        self.assertEqual((post['owner_username'], post['comment_count'], post['like_count']), ('jazzer_fp', 164, 29371))
        self.assertEqual((post['thumbnail_url'], post['comments_ref']), ('https://cdn.example/thumb.jpg', 'https://www.instagram.com/p/DdRfFxBscvp/'))

    def test_missing_private_and_restricted_posts(self):
        for body, kind in [({'data': {'lookupStatus': 'not_found'}}, 'not_found'), ({'data': {'lookupStatus': 'restricted'}}, 'not_found')]:
            with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(200, body)):
                with self.assertRaises(DataProviderError) as ctx:
                    socialfetch_api.get_post('https://www.instagram.com/p/x/', self.KEY)
            self.assertEqual(ctx.exception.kind, kind)
        private = {'data': {**SF_POST['data'], 'owner': {**SF_POST['data']['owner'], 'privateAccount': True}}}
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(200, private)):
            with self.assertRaises(DataProviderError) as ctx:
                socialfetch_api.get_post('https://www.instagram.com/p/x/', self.KEY)
        self.assertEqual(ctx.exception.kind, 'private')

    def test_http_errors_map_to_kinds(self):
        cases = {401: 'auth', 402: 'balance', 400: 'invalid_url', 404: 'not_found', 500: 'upstream', 502: 'upstream'}
        for code, kind in cases.items():
            body = {'error': {'code': 'x', 'message': 'details here', 'checkoutUrl': 'https://pay'}}
            with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(code, body)):
                with self.assertRaises(DataProviderError) as ctx:
                    socialfetch_api.get_post('https://www.instagram.com/p/x/', self.KEY)
            self.assertEqual(ctx.exception.kind, kind, code)

    def test_503_and_429_are_retried(self):
        responses = [_resp(503), _resp(429), _resp(200, SF_POST)]
        with mock.patch('giveaways.socialfetch_api.requests.get', side_effect=responses), mock.patch('giveaways.socialfetch_api.time.sleep'):
            self.assertEqual(socialfetch_api.get_post('https://www.instagram.com/p/x/', self.KEY)['code'], 'DdRfFxBscvp')

    def test_missing_key_is_reported(self):
        with self.assertRaises(DataProviderError) as ctx:
            socialfetch_api.check_access_key('')
        self.assertEqual(ctx.exception.kind, 'not_configured')

    def test_balance_check(self):
        body = {'data': {'balance': 100, 'payg': 100}, 'meta': {'creditsCharged': 0}}
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(200, body)):
            self.assertEqual(socialfetch_api.check_access_key(self.KEY), {'remaining': 100, 'unit': 'credits', 'detail': ''})

    def test_comments_are_paged_by_cursor_deduplicated_and_capped(self):
        pages = [
            _resp(200, {'data': {'lookupStatus': 'found', 'comments': [_sf_comment('1', 'a', 'hi'), _sf_comment('2', 'b', 'yo')], 'page': {'nextCursor': 'C2', 'hasMore': True}}}),
            _resp(200, {'data': {'lookupStatus': 'found', 'comments': [_sf_comment('2', 'b', 'yo'), _sf_comment('3', 'c', 'hey @x')], 'page': {'nextCursor': 'C3', 'hasMore': True}}}),
            _resp(200, {'data': {'lookupStatus': 'found', 'comments': [_sf_comment('4', 'd', 'late')], 'page': {'nextCursor': None, 'hasMore': False}}}),
        ]
        with mock.patch('giveaways.socialfetch_api.requests.get', side_effect=pages) as get:
            comments = [c for page in socialfetch_api.iter_comment_pages('https://www.instagram.com/p/x/', 3, self.KEY) for c in page]
        self.assertEqual([c['username'] for c in comments], ['a', 'b', 'c'])  # duplicate skipped, capped at 3
        self.assertEqual(comments[0]['avatar_url'], 'https://cdn.example/a.jpg')
        self.assertEqual(get.call_args_list[1].kwargs['params']['cursor'], 'C2')
        self.assertEqual(get.call_count, 2)  # stopped as soon as the cap was reached

    def test_comments_stop_when_there_is_no_more(self):
        page = _resp(200, {'data': {'lookupStatus': 'found', 'comments': [_sf_comment('1', 'a', 'x')], 'page': {'nextCursor': 'ignored', 'hasMore': False}}})
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=page) as get:
            list(socialfetch_api.iter_comment_pages('https://www.instagram.com/p/x/', 100, self.KEY))
        self.assertEqual(get.call_count, 1)


HIKER_POST = {'items': [{
    'pk': '3162273595027945978', 'code': 'ABC123xyz', 'media_type': 1, 'comment_count': 3, 'like_count': 40,
    'caption': {'text': 'Win a prize! Tag two friends'}, 'user': {'username': 'brand_page', 'profile_pic_url': 'https://cdn.example/brand.jpg'},
    'image_versions2': {'candidates': [{'url': 'https://cdn.example/photo.jpg'}]},
}]}


class HikerClientTestCase(TestCase):
    KEY = 'hk-test-key'

    def test_get_post_normalises_the_response_and_sends_the_key_header(self):
        with mock.patch('giveaways.hiker_api.requests.get', return_value=_resp(200, HIKER_POST)) as get:
            post = hiker_api.get_post('https://www.instagram.com/p/ABC123xyz/', self.KEY)
        self.assertEqual(get.call_args.kwargs['headers'], {'x-access-key': self.KEY})
        self.assertEqual((post['comments_ref'], post['owner_username'], post['comment_count']), ('3162273595027945978', 'brand_page', 3))

    def test_http_errors_map_to_kinds(self):
        for code, kind in {401: 'auth', 403: 'auth', 402: 'balance', 404: 'not_found', 500: 'upstream'}.items():
            with mock.patch('giveaways.hiker_api.requests.get', return_value=_resp(code, {'detail': 'x'})):
                with self.assertRaises(DataProviderError) as ctx:
                    hiker_api.get_post('https://www.instagram.com/p/ABC123xyz/', self.KEY)
            self.assertEqual(ctx.exception.kind, kind, code)

    def test_balance_and_comment_paging(self):
        with mock.patch('giveaways.hiker_api.requests.get', return_value=_resp(200, {'requests': 12, 'amount': 3.5, 'currency': 'USD'})):
            self.assertEqual(hiker_api.check_access_key(self.KEY), {'remaining': 12, 'unit': 'requests', 'detail': '3.50 USD'})
        user = {'username': 'a', 'profile_pic_url': ''}
        pages = [_resp(200, {'response': {'comments': [{'pk': '1', 'text': 'hi', 'user': user}]}, 'next_page_id': 'P2'}),
                 _resp(200, {'response': {'comments': [{'pk': '2', 'text': 'yo', 'user': {'username': 'b'}}]}, 'next_page_id': None})]
        with mock.patch('giveaways.hiker_api.requests.get', side_effect=pages) as get:
            comments = [c for page in hiker_api.iter_comment_pages('999', 10, self.KEY) for c in page]
        self.assertEqual([c['username'] for c in comments], ['a', 'b'])
        self.assertEqual(get.call_args_list[1].kwargs['params']['page_id'], 'P2')


BD_POST = {
    'url': 'https://www.instagram.com/reel/ABC123xyz/', 'user_posted': 'brand_page', 'description': 'Win a phone!', 'num_comments': 3,
    'likes': 40, 'content_type': 'Reel', 'shortcode': 'ABC123xyz', 'post_id': '999', 'date_posted': '2026-09-19T10:00:00.000Z',
    'thumbnail': 'https://cdn.example/t.jpg', 'profile_image_link': 'https://cdn.example/a.jpg',
}


def _bd_comment(cid, user, text):
    return {'comment_id': cid, 'comment_user': user, 'comment': text, 'comment_date': '2026-09-20T10:00:00.000Z', 'likes_number': 0}


class BrightDataClientTestCase(TestCase):
    """Bright Data scrapers: sync post lookup, async comment jobs, error mapping (network mocked)."""

    KEY = '416777b9-test-key'
    URL = 'https://www.instagram.com/p/ABC123xyz/'

    def _patch(self, responses):
        return mock.patch('giveaways.brightdata_api.requests.request', side_effect=responses)

    def test_key_check_uses_a_free_call_and_reports_no_balance(self):
        with self._patch([_resp(200, [])]) as call:
            result = brightdata_api.check_access_key(self.KEY)
        self.assertEqual(call.call_args.args[:2], ('GET', 'https://api.brightdata.com/zone/get_active_zones'))
        self.assertEqual(call.call_args.kwargs['headers']['Authorization'], f'Bearer {self.KEY}')
        self.assertEqual((result['remaining'], result['unit']), (None, 'records'))

    def test_http_errors_map_to_kinds(self):
        cases = [(401, 'Invalid credentials', 'auth'), (403, 'no permission', 'auth'), (402, '', 'balance'),
                 (400, 'Customer is not active', 'balance'), (404, '', 'not_found'), (500, 'boom', 'upstream'), (400, 'bad input', 'upstream')]
        for code, text, kind in cases:
            with self._patch([_resp(code, None, text=text)]):
                with self.assertRaises(DataProviderError) as ctx:
                    brightdata_api.get_post(self.URL, self.KEY)
            self.assertEqual(ctx.exception.kind, kind, (code, text))

    def test_inactive_account_message_is_clear(self):
        with self._patch([_resp(400, None, text='Customer is not active')]):
            with self.assertRaises(DataProviderError) as ctx:
                brightdata_api.get_post(self.URL, self.KEY)
        self.assertIn('not active', str(ctx.exception))

    def test_rate_limit_is_retried(self):
        with self._patch([_resp(429), _resp(200, [BD_POST])]), mock.patch('giveaways.brightdata_api.time.sleep'):
            self.assertEqual(brightdata_api.get_post(self.URL, self.KEY)['code'], 'ABC123xyz')

    def test_get_post_is_normalised(self):
        with self._patch([_resp(200, [BD_POST])]) as call:
            post = brightdata_api.get_post(self.URL + '?igsh=x', self.KEY)
        self.assertEqual(call.call_args.kwargs['params'], {'dataset_id': 'gd_lk5ns7kz21pck8jpis', 'format': 'json'})
        self.assertEqual(call.call_args.kwargs['json'], [{'url': self.URL}])
        self.assertEqual((post['owner_username'], post['comment_count'], post['like_count'], post['kind']), ('brand_page', 3, 40, 'clips'))
        self.assertEqual((post['thumbnail_url'], post['comments_ref'], post['media_id']), ('https://cdn.example/t.jpg', self.URL, '999'))

    def test_error_records_and_private_accounts(self):
        for record, kind in [({'error': 'crawl failed', 'error_code': 'crawl_failed'}, 'not_found'), ({**BD_POST, 'is_private': True}, 'private')]:
            with self._patch([_resp(200, [record])]):
                with self.assertRaises(DataProviderError) as ctx:
                    brightdata_api.get_post(self.URL, self.KEY)
            self.assertEqual(ctx.exception.kind, kind)
        with self._patch([_resp(200, [])]):
            with self.assertRaises(DataProviderError):
                brightdata_api.get_post(self.URL, self.KEY)

    def test_slow_post_scrape_finishes_through_a_snapshot(self):
        responses = [_resp(202, {'snapshot_id': 'sd_1'}), _resp(200, {'status': 'running'}), _resp(200, {'status': 'ready'}), _resp(200, [BD_POST])]
        with self._patch(responses) as call, mock.patch('giveaways.brightdata_api.time.sleep'):
            post = brightdata_api.get_post(self.URL, self.KEY)
        self.assertEqual(post['owner_username'], 'brand_page')
        self.assertIn('/datasets/v3/progress/sd_1', call.call_args_list[1].args[1])
        self.assertIn('/datasets/v3/snapshot/sd_1', call.call_args_list[3].args[1])

    def test_comments_job_waits_with_heartbeats_then_yields_slices(self):
        records = [_bd_comment('1', 'a', 'hi'), _bd_comment('2', 'b', 'yo @x'), _bd_comment('2', 'b', 'dup'), {'error': 'x'},
                   {'comment_id': '9', 'comment': 'no user'}, _bd_comment('3', 'c', 'hey'), _bd_comment('4', 'd', 'late')]
        responses = [_resp(200, {'snapshot_id': 'sd_9'}), _resp(200, {'status': 'starting'}), _resp(200, {'status': 'running'}),
                     _resp(200, {'status': 'ready'}), _resp(200, records)]
        with self._patch(responses) as call, mock.patch('giveaways.brightdata_api.time.sleep'), mock.patch.object(brightdata_api, 'PAGE_SIZE', 2):
            pages = list(brightdata_api.iter_comment_pages(self.URL, 3, self.KEY))
        self.assertEqual(pages[:2], [[], []])  # one heartbeat per poll while the job runs
        self.assertEqual([[c['username'] for c in page] for page in pages[2:]], [['a', 'b'], ['c']])  # duplicate/error/no-user skipped, capped at 3
        trigger = call.call_args_list[0]
        self.assertEqual(trigger.kwargs['params'], {'dataset_id': 'gd_ltppn085pokosxh13', 'format': 'json', 'include_errors': 'true'})
        self.assertEqual(trigger.kwargs['json'], {'input': [{'url': self.URL}], 'limit_per_input': 3})

    def test_failed_jobs_and_a_missing_snapshot_id_raise(self):
        for responses in ([_resp(200, {'snapshot_id': 's'}), _resp(200, {'status': 'failed'})], [_resp(200, {})]):
            with self._patch(responses), mock.patch('giveaways.brightdata_api.time.sleep'):
                with self.assertRaises(DataProviderError):
                    list(brightdata_api.iter_comment_pages(self.URL, 10, self.KEY))

    def test_collection_keeps_the_giveaway_alive_while_bright_data_works(self):
        ProviderSettings.objects.create(pk=1, provider='brightdata', brightdata_key=self.KEY, max_comments=50)
        giveaway = Giveaway.objects.create(title='t', platform='instagram', collection_status='collecting', expected_entries=2)
        responses = [_resp(200, {'snapshot_id': 's'}), _resp(200, {'status': 'running'}), _resp(200, {'status': 'ready'}),
                     _resp(200, [_bd_comment('1', 'ann', 'hi'), _bd_comment('2', 'ben', 'yo')])]
        with self._patch(responses), mock.patch('giveaways.brightdata_api.time.sleep'):
            collection.run_collection(giveaway.id, self.URL, 50)
        giveaway.refresh_from_db()
        self.assertEqual((giveaway.collection_status, giveaway.total_entries_count), ('ready', 2))
        self.assertEqual(sorted(giveaway.entries.values_list('username', flat=True)), ['ann', 'ben'])


class ProviderSelectionTestCase(TestCase):
    """Which provider and key is used: dashboard values win over environment variables."""

    def test_defaults_to_social_fetch_with_no_key(self):
        self.assertEqual((providers.active_name(), providers.is_configured()), ('socialfetch', False))

    @override_settings(BRIGHTDATA_API_KEY='env-bd-key-4321')
    def test_bright_data_is_selectable_and_reads_its_environment_key(self):
        ProviderSettings.objects.create(pk=1, provider='brightdata')
        self.assertEqual((providers.active_name(), providers.is_configured()), ('brightdata', True))
        self.assertEqual(providers.key_info('brightdata'), {'key': 'env-bd-key-4321', 'source': 'environment'})
        overview = {p['id']: p for p in providers.providers_overview()}
        self.assertEqual((overview['brightdata']['comments_per_unit'], overview['brightdata']['unit']), (1, 'record'))

    @override_settings(SOCIALFETCH_API_KEY='env-sf-key-1234', HIKERAPI_ACCESS_KEY='env-hk-key-5678')
    def test_environment_fallback_then_dashboard_override(self):
        self.assertEqual(providers.key_info('socialfetch'), {'key': 'env-sf-key-1234', 'source': 'environment'})
        ProviderSettings.objects.create(pk=1, provider='hikerapi', socialfetch_key='db-sf-key-9999', hikerapi_key='')
        self.assertEqual(providers.active_name(), 'hikerapi')
        self.assertEqual(providers.key_info('socialfetch'), {'key': 'db-sf-key-9999', 'source': 'database'})
        self.assertEqual(providers.key_info('hikerapi'), {'key': 'env-hk-key-5678', 'source': 'environment'})

    def test_calls_go_to_the_active_provider_with_its_own_key(self):
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-key', hikerapi_key='hk-key')
        with mock.patch('giveaways.socialfetch_api.get_post', return_value={'ok': 'sf'}) as sf, mock.patch('giveaways.hiker_api.get_post', return_value={'ok': 'hk'}) as hk:
            self.assertEqual(providers.get_post('https://www.instagram.com/p/x/'), {'ok': 'sf'})
            ProviderSettings.objects.filter(pk=1).update(provider='hikerapi')
            self.assertEqual(providers.get_post('https://www.instagram.com/p/x/'), {'ok': 'hk'})
        sf.assert_called_once_with('https://www.instagram.com/p/x/', 'sf-key')
        hk.assert_called_once_with('https://www.instagram.com/p/x/', 'hk-key')


class InstagramCollectionFlowTestCase(TestCase):
    """Public flow: preview -> collect (background) -> progress -> draw, with the provider mocked."""

    URL = 'https://www.instagram.com/p/ABC123xyz/'

    def setUp(self):
        cache.clear()
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-key-abcd1234', max_comments=50)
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
        self.assertEqual((data['active'], data['configured'], data['max_comments']), ('socialfetch', False, 1000))
        self.assertEqual([p['id'] for p in data['providers']], ['socialfetch', 'hikerapi', 'brightdata'])

    def test_keys_are_never_returned_and_blank_keeps_them(self):
        saved = self.client.put(self.URL, {'provider': 'socialfetch', 'keys': {'socialfetch': 'sfk_super_secret_9876'}, 'max_comments': 500}, format='json', **self.auth)
        self.assertEqual(saved.status_code, 200)
        self.assertNotIn('sfk_super_secret_9876', saved.content.decode())
        sf = next(p for p in saved.data['providers'] if p['id'] == 'socialfetch')
        self.assertEqual((sf['configured'], sf['key_source'], sf['key_hint'].endswith('9876')), (True, 'database', True))
        self.assertEqual((saved.data['configured'], saved.data['max_comments']), (True, 500))
        self.client.put(self.URL, {'keys': {'socialfetch': ''}, 'max_comments': 800}, format='json', **self.auth)
        row = ProviderSettings.objects.get(pk=1)
        self.assertEqual((row.socialfetch_key, row.max_comments), ('sfk_super_secret_9876', 800))
        self.assertNotIn('sfk_super_secret_9876', str(AdminActionLog.objects.values_list('detail', flat=True)))

    def test_switching_provider_and_validation(self):
        self.client.put(self.URL, {'provider': 'hikerapi', 'keys': {'hikerapi': 'hk-key-1234567'}}, format='json', **self.auth)
        self.assertEqual(providers.active_name(), 'hikerapi')
        for bad in [{'provider': 'nope'}, {'keys': {'nope': 'x'}}, {'keys': 'x'}, {'max_comments': 'abc'}, {'max_comments': 0}, {'max_comments': 10 ** 6}]:
            self.assertEqual(self.client.put(self.URL, bad, format='json', **self.auth).status_code, 400, bad)

    def test_delete_clears_everything_saved(self):
        self.client.put(self.URL, {'keys': {'socialfetch': 'sfk_to_clear_1234'}}, format='json', **self.auth)
        cleared = self.client.delete(self.URL, **self.auth).data
        self.assertEqual((cleared['configured'], cleared['active']), (False, 'socialfetch'))

    def test_test_endpoint_reports_balance_or_the_error(self):
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(200, {'data': {'balance': 100}})) as get:
            ok = self.client.post(self.URL + 'test/', {'provider': 'socialfetch', 'access_key': 'typed-key-12345'}, format='json', **self.auth)
        self.assertEqual((ok.status_code, ok.data['ok'], ok.data['remaining'], ok.data['unit']), (200, True, 100, 'credits'))
        self.assertEqual(get.call_args.kwargs['headers'], {'x-api-key': 'typed-key-12345'})
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(401, {'error': {'message': 'bad key'}})):
            bad = self.client.post(self.URL + 'test/', {'provider': 'socialfetch', 'access_key': 'wrong-key'}, format='json', **self.auth)
        self.assertEqual((bad.status_code, bad.data['ok'], bad.data['kind']), (400, False, 'auth'))
        self.assertEqual(self.client.post(self.URL + 'test/', {'provider': 'socialfetch'}, format='json', **self.auth).status_code, 400)  # no key anywhere

    def test_silent_check_is_not_audited(self):
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sfk_saved_key_12')
        with mock.patch('giveaways.socialfetch_api.requests.get', return_value=_resp(200, {'data': {'balance': 5}})):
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
        ProviderSettings.objects.create(pk=1, provider='socialfetch', socialfetch_key='sf-key-abcd1234', max_comments=50)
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
