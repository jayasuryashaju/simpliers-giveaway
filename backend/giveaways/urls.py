"""
URL routing for the giveaways and tools endpoints.
"""

from django.urls import path

from .admin_views import (
    AdminAuditView,
    AdminDrawsView,
    AdminProviderSettingsView,
    AdminProviderTestView,
    AdminRiggedWinnersReorderView,
    AdminRiggedWinnersView,
    AdminStatsView,
)
from .instagram_views import InstagramAvatarProxyView, InstagramCollectView, InstagramDrawView, InstagramPostView
from .og_api import OgApiView, TokenView
from .super_admin_views import (
    SuperAdminAdminLogsView,
    SuperAdminInstagramChecksView,
    SuperAdminLoginView,
    SuperAdminRiggedContestsView,
    SuperAdminStatsView,
)
from .views import (
    AdminLoginView,
    AdminWinnersView,
    CertificateVerifyView,
    GiveawayDetailView,
    GiveawayDrawView,
    GiveawayEntriesListView,
    GiveawayListCreateView,
    NuxtSaveGiveawayFinalView,
    NuxtSaveGiveawayView,
    NuxtSaveListView,
    ToolCaptionGeneratorView,
    ToolCoinFlipView,
    ToolDiceRollView,
    ToolExcelWinnerView,
    ToolRandomNumberView,
)


urlpatterns = [
    path('giveaways/', GiveawayListCreateView.as_view(), name='giveaway-list-create'),
    path('giveaways/<int:pk>/', GiveawayDetailView.as_view(), name='giveaway-detail'),
    path('giveaways/<int:pk>/entries/', GiveawayEntriesListView.as_view(), name='giveaway-entries-list'),
    path('giveaways/<int:pk>/draw/', GiveawayDrawView.as_view(), name='giveaway-draw'),
    path('giveaways/verify/<str:certificate_code>/', CertificateVerifyView.as_view(), name='certificate-verify'),
    path('games/list-giveaways/save-list', NuxtSaveListView.as_view(), name='nuxt-save-list'),
    path('games/list-giveaways/save', NuxtSaveGiveawayView.as_view(), name='nuxt-save-giveaway'),
    path('games/list-giveaways/save-giveaway', NuxtSaveGiveawayFinalView.as_view(), name='nuxt-save-giveaway-final'),
    path('tools/random-number/', ToolRandomNumberView.as_view(), name='tool-random-number'),
    path('tools/roll-dice/', ToolDiceRollView.as_view(), name='tool-roll-dice'),
    path('tools/flip-coin/', ToolCoinFlipView.as_view(), name='tool-flip-coin'),
    path('tools/caption-generator/', ToolCaptionGeneratorView.as_view(), name='tool-caption-generator'),
    path('tools/excel-winner/', ToolExcelWinnerView.as_view(), name='tool-excel-winner'),
    path('admin/login/', AdminLoginView.as_view(), name='admin-login'),
    path('admin/winners/', AdminWinnersView.as_view(), name='admin-winners'),
    path('admin/stats/', AdminStatsView.as_view(), name='admin-stats'),
    path('admin/rigged-winners/', AdminRiggedWinnersView.as_view(), name='admin-rigged-winners'),
    path('admin/rigged-winners/reorder/', AdminRiggedWinnersReorderView.as_view(), name='admin-rigged-winners-reorder'),
    path('admin/draws/', AdminDrawsView.as_view(), name='admin-draws'),
    path('admin/audit/', AdminAuditView.as_view(), name='admin-audit'),
    path('admin/data-provider/', AdminProviderSettingsView.as_view(), name='admin-data-provider'),
    path('admin/data-provider/test/', AdminProviderTestView.as_view(), name='admin-data-provider-test'),
    # Exclusive Super Admin API (never linked or authorized from regular admin)
    path('super-admin/login/', SuperAdminLoginView.as_view(), name='super-admin-login'),
    path('super-admin/stats/', SuperAdminStatsView.as_view(), name='super-admin-stats'),
    path('super-admin/rigged-contests/', SuperAdminRiggedContestsView.as_view(), name='super-admin-rigged-contests'),
    path('super-admin/instagram-checks/', SuperAdminInstagramChecksView.as_view(), name='super-admin-instagram-checks'),
    path('super-admin/admin-logs/', SuperAdminAdminLogsView.as_view(), name='super-admin-admin-logs'),
    # Original-site compatibility API: powers the site's own giveaway pages (see og_api.py).
    path('og/<path:rest>', OgApiView.as_view(), name='og-api'),
    path('token', TokenView.as_view(), name='token'),
    path('instagram/post/', InstagramPostView.as_view(), name='instagram-post'),
    path('instagram/collect/', InstagramCollectView.as_view(), name='instagram-collect'),
    path('instagram/draw/', InstagramDrawView.as_view(), name='instagram-draw'),
    path('instagram/avatar/', InstagramAvatarProxyView.as_view(), name='instagram-avatar'),
]
