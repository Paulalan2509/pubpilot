"""Look of the app: the pub's theme, light/dark switch, brand colours."""

from django.urls import reverse

from core.models import AuditEvent, Pub

from .tests import WebBase


class ThemeTests(WebBase):

    def test_default_theme_is_hybride(self):
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(r, 'data-theme="hybride"')
        self.assertContains(r, 'web/themes.css')

    def test_owner_changes_theme_for_everyone(self):
        c = self.login(self.owner)
        r = c.post(reverse('web:settings_theme'), {'theme': 'marche'})
        self.assertEqual(r.status_code, 302)
        self.pub.refresh_from_db()
        self.assertEqual(self.pub.theme, 'marche')
        self.assertTrue(AuditEvent.objects.filter(
            pub=self.pub, action='pub.theme_changed').exists())
        page = self.login(self.cashier).get(reverse('web:dashboard'))
        self.assertContains(page, 'data-theme="marche"')

    def test_unknown_theme_is_refused(self):
        c = self.login(self.owner)
        r = c.post(reverse('web:settings_theme'), {'theme': 'neon'})
        self.assertEqual(r.status_code, 400)
        self.pub.refresh_from_db()
        self.assertEqual(self.pub.theme, 'hybride')

    def test_only_owner_can_change_theme(self):
        for user in (self.manager, self.employee, self.cashier):
            r = self.login(user).post(
                reverse('web:settings_theme'), {'theme': 'marche'})
            self.assertIn(r.status_code, (302, 403, 404))
        self.pub.refresh_from_db()
        self.assertEqual(self.pub.theme, 'hybride')

    def test_other_pub_keeps_its_own_theme(self):
        self.login(self.owner).post(
            reverse('web:settings_theme'), {'theme': 'marche'})
        self.other_pub.refresh_from_db()
        self.assertEqual(self.other_pub.theme, 'hybride')

    def test_settings_page_shows_both_themes_and_mode_buttons(self):
        r = self.login(self.owner).get(reverse('web:settings'))
        self.assertContains(r, 'Hybride')
        self.assertContains(r, 'Le Marché')
        self.assertContains(r, 'data-mode-set="dark"')

    def test_default_colours_do_not_override_the_theme(self):
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertNotContains(r, 'brand-custom')

    def test_custom_colours_override_the_theme(self):
        Pub.objects.filter(pk=self.pub.pk).update(
            brand_accent='#ff7a59', brand_dark='#1a1a2e')
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(r, 'class="brand-custom"')
        self.assertContains(r, 'html.brand-custom[data-theme]')
        self.assertContains(r, '--gold:#ff7a59')

    def test_login_page_is_themed(self):
        from django.test import Client
        r = Client().get(reverse('web:login'))
        self.assertContains(r, 'data-theme="hybride"')


class ShellTests(WebBase):

    def test_mode_toggle_is_next_to_the_bell(self):
        r = self.login(self.owner).get(reverse('web:dashboard'))
        html = r.content.decode()
        self.assertIn('data-mode-toggle', html)
        self.assertLess(html.index('data-mode-toggle'),
                        html.index('aria-label="Notifications'))
        self.assertContains(r, 'web/theme.js')

    def test_login_page_has_its_own_design_and_toggle(self):
        from django.test import Client
        r = Client().get(reverse('web:login'))
        self.assertContains(r, 'Bon retour')
        self.assertContains(r, 'data-mode-toggle')
        self.assertContains(r, 'Se connecter')


class DashboardLookTests(WebBase):

    def test_owner_sees_todo_for_a_count_waiting_for_approval(self):
        from inventory.models import StockCount
        StockCount.objects.create(
            pub=self.pub, status=StockCount.Status.SUBMITTED)
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(r, 'Inventaire à valider')

    def test_hourly_chart_shows_once_there_is_a_sale(self):
        from django.utils import timezone
        from sales.models import Sale
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertNotContains(r, 'Ventes par heure')
        sale = self.bill(items=1)
        Sale.objects.filter(pk=sale.pk).update(
            status=Sale.Status.COMPLETED, completed_at=timezone.now())
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(r, 'Ventes par heure')

    def test_hourly_series_is_closed_to_outsiders(self):
        from django.core.exceptions import ValidationError
        from dashboard.services import hourly_sales_series
        self.assertTrue(
            hourly_sales_series(pub_id=self.pub.pk, user=self.owner))
        with self.assertRaises(ValidationError):
            hourly_sales_series(pub_id=self.pub.pk, user=self.outsider)
