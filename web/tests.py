from decimal import Decimal
from uuid import uuid4

from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from accounts.models import PubMembership, User
from sales.models import Payment, Sale
from sales.services import add_sale_item, open_sale
from sales.tests import SalesTestBase

from . import lockout
from .templatetags.ui import fcfa, qty


class WebBase(SalesTestBase):

    def setUp(self):
        super().setUp()
        cache.clear()
        self.client = Client()

    def login(self, user, pub=None):
        client = Client()
        client.force_login(user)
        session = client.session
        session['pub_id'] = (pub or self.pub).pk
        session.save()
        return client

    def htmx(self, client, url, data=None):
        return client.post(url, data or {}, HTTP_HX_REQUEST='true')

    def bill(self, user=None, items=2):
        sale = open_sale(pub_id=self.pub.pk, user=user or self.employee,
                         table_name='T1')
        for _ in range(items):
            add_sale_item(sale_id=sale.pk, product_unit_id=self.beer_bottle.pk,
                          quantity='1', user=user or self.employee)
        sale.refresh_from_db()
        return sale

    def url(self, name, sale, *extra):
        return reverse(f'web:{name}', args=[sale.pk, *extra])


class FormattingTests(WebBase):

    def test_fcfa(self):
        self.assertEqual(fcfa(Decimal('12500')), '12 500 FCFA')
        self.assertEqual(fcfa(Decimal('500.00')), '500 FCFA')
        self.assertEqual(fcfa(Decimal('1250.50')), '1 250,50 FCFA')
        self.assertEqual(fcfa(0), '0 FCFA')
        self.assertEqual(fcfa('abc'), '')

    def test_qty(self):
        self.assertEqual(qty(Decimal('3.000')), '3')
        self.assertEqual(qty(Decimal('1.500')), '1,5')


class SignInTests(WebBase):

    def setUp(self):
        super().setUp()
        self.employee.set_password('secret-pass-1')
        self.employee.save()

    def attempt(self, password, username=None):
        return self.client.post(reverse('web:login'), {
            'username': username or self.employee.username,
            'password': password,
        })

    def test_pages_need_sign_in(self):
        for name in ('web:sale_list', 'web:pub_switch'):
            with self.subTest(name=name):
                r = self.client.get(reverse(name))
                self.assertEqual(r.status_code, 302)
                self.assertIn(reverse('web:login'), r['Location'])

    def test_login_page_renders_in_french(self):
        r = self.client.get(reverse('web:login'))
        self.assertContains(r, 'Se connecter')
        self.assertContains(r, 'Mot de passe')

    def test_good_password_signs_in(self):
        r = self.attempt('secret-pass-1')
        self.assertRedirects(r, reverse('web:pub_switch'),
                             fetch_redirect_response=False)
        self.assertIn('_auth_user_id', self.client.session)

    def test_wrong_password_is_refused(self):
        r = self.attempt('nope')
        self.assertContains(r, 'mot de passe')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_locked_after_five_failures_even_with_right_password(self):
        for _ in range(lockout.MAX_ATTEMPTS):
            self.attempt('nope')
        r = self.attempt('secret-pass-1')
        self.assertEqual(r.status_code, 429)
        self.assertContains(r, 'Trop de tentatives', status_code=429)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_lock_is_per_username(self):
        for _ in range(lockout.MAX_ATTEMPTS):
            self.attempt('nope')
        self.manager.set_password('manager-pass-1')
        self.manager.save()
        r = self.attempt('manager-pass-1', username=self.manager.username)
        self.assertEqual(r.status_code, 302)

    def test_success_resets_the_counter(self):
        for _ in range(lockout.MAX_ATTEMPTS - 1):
            self.attempt('nope')
        self.assertEqual(self.attempt('secret-pass-1').status_code, 302)
        self.client.post(reverse('web:logout'))
        for _ in range(lockout.MAX_ATTEMPTS - 1):
            self.attempt('nope')
        self.assertEqual(self.attempt('secret-pass-1').status_code, 302)

    def test_logout_needs_post(self):
        c = self.login(self.employee)
        self.assertEqual(c.get(reverse('web:logout')).status_code, 405)
        r = c.post(reverse('web:logout'))
        self.assertRedirects(r, reverse('web:login'),
                             fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', c.session)


class PubSwitchTests(WebBase):

    def test_single_pub_is_picked_automatically(self):
        c = Client()
        c.force_login(self.employee)
        r = c.get(reverse('web:pub_switch'))
        self.assertRedirects(r, reverse('web:sale_list'),
                             fetch_redirect_response=False)
        self.assertEqual(c.session['pub_id'], self.pub.pk)

    def test_two_pubs_show_a_choice_and_switching_works(self):
        PubMembership.objects.create(
            pub=self.other_pub, user=self.manager,
            role=PubMembership.Role.EMPLOYEE)
        c = Client()
        c.force_login(self.manager)
        r = c.get(reverse('web:pub_switch'))
        self.assertContains(r, self.pub.name)
        self.assertContains(r, self.other_pub.name)
        c.post(reverse('web:pub_switch'), {'pub_id': self.other_pub.pk})
        self.assertEqual(c.session['pub_id'], self.other_pub.pk)

    def test_cannot_pick_a_pub_you_do_not_belong_to(self):
        c = Client()
        c.force_login(self.employee)
        r = c.post(reverse('web:pub_switch'), {'pub_id': self.other_pub.pk})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('pub_id', c.session)

    def test_inactive_membership_cannot_be_used(self):
        c = Client()
        c.force_login(self.inactive)
        r = c.post(reverse('web:pub_switch'), {'pub_id': self.pub.pk})
        self.assertEqual(r.status_code, 403)

    def test_user_with_no_pub_sees_a_message(self):
        c = Client()
        c.force_login(self.outsider)
        r = c.get(reverse('web:pub_switch'))
        self.assertContains(r, "aucun pub")

    def test_removed_membership_kicks_out_of_a_stale_session(self):
        c = self.login(self.employee)
        PubMembership.objects.filter(
            user=self.employee, pub=self.pub).update(is_active=False)
        r = c.get(reverse('web:sale_list'))
        self.assertRedirects(r, reverse('web:pub_switch'),
                             fetch_redirect_response=False)
        self.assertNotIn('pub_id', c.session)

    def test_header_shows_user_and_role(self):
        r = self.login(self.manager).get(reverse('web:sale_list'))
        self.assertContains(r, self.manager.username)
        self.assertContains(r, 'Gérant')


class SaleListTests(WebBase):

    def test_lists_only_this_pubs_open_bills(self):
        mine = self.bill()
        PubMembership.objects.filter(user=self.other_owner)  # exists
        theirs = open_sale(pub_id=self.other_pub.pk, user=self.other_owner,
                           table_name='OTHER-PUB-TABLE')
        r = self.login(self.employee).get(reverse('web:sale_list'))
        self.assertContains(r, f'Note n°{mine.number}')
        self.assertNotContains(r, 'OTHER-PUB-TABLE')

    def test_new_sale_opens_a_bill_once_even_if_tapped_twice(self):
        c = self.login(self.employee)
        key = str(uuid4())
        a = c.post(reverse('web:sale_new'), {'table_name': 'T9', 'key': key})
        b = c.post(reverse('web:sale_new'), {'table_name': 'T9', 'key': key})
        self.assertEqual(Sale.objects.filter(pub=self.pub).count(), 1)
        self.assertEqual(a['Location'], b['Location'])

    def test_new_sale_requires_post(self):
        c = self.login(self.employee)
        self.assertEqual(c.get(reverse('web:sale_new')).status_code, 405)


class SaleScreenTests(WebBase):

    def setUp(self):
        super().setUp()
        self.c = self.login(self.cashier)

    def test_detail_shows_product_tiles_and_prices(self):
        sale = self.bill(items=0)
        r = self.c.get(self.url('sale_detail', sale))
        self.assertContains(r, 'Test Beer')
        self.assertContains(r, '1 000 FCFA')
        self.assertContains(r, 'hx-post')

    def test_tiles_show_stock_left_low_and_out(self):
        sale = self.bill(items=0)
        r = self.c.get(self.url('sale_detail', sale))
        self.assertContains(r, '20 en stock')
        self.balance.quantity = 4
        self.balance.save()
        self.beer.reorder_level = 10
        self.beer.save()
        r = self.c.get(self.url('sale_detail', sale))
        self.assertContains(r, 'Plus que 4')
        self.balance.quantity = 0
        self.balance.save()
        r = self.c.get(self.url('sale_detail', sale))
        self.assertContains(r, 'Épuisé')

    def test_tapping_a_tile_adds_a_line_and_returns_only_the_panel(self):
        sale = self.bill(items=0)
        r = self.htmx(self.c, self.url('sale_add_item', sale), {
            'product_unit_id': self.beer_bottle.pk, 'quantity': '1'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="bill"')
        self.assertContains(r, 'id="bar"')        # out-of-band total bar
        self.assertNotContains(r, '<html')
        self.assertEqual(sale.items.count(), 1)

    def test_remove_a_line(self):
        sale = self.bill(items=1)
        item = sale.items.get()
        r = self.htmx(self.c, self.url('sale_remove_item', sale, item.pk))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sale.items.count(), 0)

    def test_cannot_remove_a_line_through_another_bill(self):
        a, b = self.bill(items=1), self.bill(items=1)
        r = self.htmx(self.c, self.url('sale_remove_item', a, b.items.get().pk))
        self.assertEqual(r.status_code, 404)
        self.assertEqual(b.items.count(), 1)

    def test_service_errors_are_shown_not_crashed(self):
        sale = self.bill(items=0)
        r = self.htmx(self.c, self.url('sale_add_item', sale), {
            'product_unit_id': self.beer_bottle.pk, 'quantity': '1.5'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'class="alert"')
        self.assertEqual(sale.items.count(), 0)

    def test_cash_payment_with_change(self):
        sale = self.bill(items=2)    # 2000
        r = self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '2000', 'amount_received': '5000',
            'key': str(uuid4())})
        self.assertContains(r, 'Clôturer la note')
        p = Payment.objects.get(sale=sale)
        self.assertEqual((p.amount, p.change_given),
                         (Decimal('2000.00'), Decimal('3000.00')))

    def test_double_tap_on_pay_records_one_payment(self):
        sale = self.bill(items=2)
        data = {'method': 'CASH', 'amount': '2000', 'key': str(uuid4())}
        self.htmx(self.c, self.url('sale_pay', sale), data)
        self.htmx(self.c, self.url('sale_pay', sale), data)
        self.assertEqual(Payment.objects.filter(sale=sale).count(), 1)

    def test_mobile_money_needs_a_reference_and_keeps_the_form(self):
        sale = self.bill(items=2)
        r = self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'MTN_MOMO', 'amount': '2000', 'key': str(uuid4())})
        self.assertContains(r, 'class="alert"')
        self.assertContains(r, 'value="MTN_MOMO" checked')
        self.assertEqual(Payment.objects.count(), 0)
        ok = self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'MTN_MOMO', 'amount': '2000', 'reference': 'MP123',
            'key': str(uuid4())})
        self.assertNotContains(ok, 'class="alert"')
        self.assertEqual(Payment.objects.filter(method='MTN_MOMO').count(), 1)

    def test_cannot_close_an_unpaid_bill(self):
        sale = self.bill(items=2)
        r = self.htmx(self.c, self.url('sale_complete', sale))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'class="alert"')
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.OPEN)

    def test_close_a_paid_bill_redirects_to_the_receipt(self):
        sale = self.bill(items=2)
        self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '2000', 'key': str(uuid4())})
        r = self.htmx(self.c, self.url('sale_complete', sale))
        self.assertEqual(r.status_code, 204)
        self.assertEqual(r['HX-Redirect'], self.url('sale_receipt', sale))
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.COMPLETED)

    def test_a_closed_bill_opens_as_a_receipt(self):
        sale = self.bill(items=1)
        self.pay(sale)
        from sales.services import complete_sale
        complete_sale(sale_id=sale.pk, user=self.cashier)
        r = self.c.get(self.url('sale_detail', sale))
        self.assertRedirects(r, self.url('sale_receipt', sale),
                             fetch_redirect_response=False)

    def test_lines_cannot_be_removed_after_payment(self):
        sale = self.bill(items=2)
        self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '1000', 'key': str(uuid4())})
        r = self.c.get(self.url('sale_detail', sale))
        self.assertNotContains(r, 'sale_remove_item')
        self.assertNotContains(r, 'aria-label="Retirer')


class IsolationAndSecurityTests(WebBase):

    def test_other_pubs_bill_is_a_404_on_every_screen(self):
        theirs = open_sale(pub_id=self.other_pub.pk, user=self.other_owner)
        c = self.login(self.employee)
        for name in ('sale_detail', 'sale_receipt'):
            with self.subTest(name=name):
                self.assertEqual(c.get(self.url(name, theirs)).status_code, 404)
        for name in ('sale_add_item', 'sale_pay', 'sale_complete', 'sale_void'):
            with self.subTest(name=name):
                self.assertEqual(
                    c.post(self.url(name, theirs), {}).status_code, 404)

    def test_posts_without_a_csrf_token_are_refused(self):
        sale = self.bill()
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.employee)
        session = c.session
        session['pub_id'] = self.pub.pk
        session.save()
        r = c.post(self.url('sale_add_item', sale), {
            'product_unit_id': self.beer_bottle.pk})
        self.assertEqual(r.status_code, 403)

    def test_get_is_refused_on_action_urls(self):
        sale = self.bill()
        c = self.login(self.employee)
        for name in ('sale_add_item', 'sale_pay', 'sale_complete', 'sale_void'):
            with self.subTest(name=name):
                self.assertEqual(c.get(self.url(name, sale)).status_code, 405)

    def test_pages_are_not_cached_shared(self):
        r = self.login(self.employee).get(reverse('web:sale_list'))
        self.assertNotIn('public', r.headers.get('Cache-Control', ''))

    def test_manifest_and_static_files(self):
        r = self.client.get(reverse('web:manifest'))
        self.assertEqual(r.json()['lang'], 'fr')
        self.assertEqual(r.json()['display'], 'standalone')


class ReceiptScreenTests(WebBase):

    def closed(self):
        sale = self.bill(items=2)
        self.pay(sale)
        from sales.services import complete_sale
        complete_sale(sale_id=sale.pk, user=self.cashier)
        sale.refresh_from_db()
        return sale

    def test_receipt_shows_number_items_and_whatsapp_link(self):
        sale = self.closed()
        r = self.login(self.employee).get(self.url('sale_receipt', sale))
        self.assertContains(r, f'Reçu n°<strong>{sale.receipt.number}')
        self.assertContains(r, 'Test Beer')
        self.assertContains(r, 'https://wa.me/?text=')
        self.assertContains(r, 'Partager sur WhatsApp')

    def test_employee_does_not_see_the_void_form(self):
        sale = self.closed()
        r = self.login(self.employee).get(self.url('sale_receipt', sale))
        self.assertNotContains(r, 'Annuler la vente')

    def test_manager_voids_with_a_reason(self):
        sale = self.closed()
        c = self.login(self.manager)
        self.assertContains(c.get(self.url('sale_receipt', sale)),
                            'Annuler la vente')
        c.post(self.url('sale_void', sale), {'reason': 'Erreur de caisse'})
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.VOIDED)
        self.assertContains(c.get(self.url('sale_receipt', sale)),
                            'Vente annulée')

    def test_void_needs_a_reason(self):
        sale = self.closed()
        r = self.login(self.manager).post(
            self.url('sale_void', sale), {'reason': '  '})
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'class="alert"', status_code=400)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.COMPLETED)

    def test_employee_cannot_void_even_by_posting_directly(self):
        sale = self.closed()
        r = self.login(self.employee).post(
            self.url('sale_void', sale), {'reason': 'Je veux'})
        self.assertEqual(r.status_code, 400)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.COMPLETED)


class ShellAndDashboardTests(WebBase):

    def note(self, user, title='Stock bas : Test Beer', key='k1'):
        from django.db import transaction
        from core.models import Notification
        with transaction.atomic():
            return Notification.objects.create(
                pub=self.pub, recipient=user, kind='LOW_STOCK',
                title=title, dedupe_key=key,
            )

    def test_menu_shows_dashboard_sales_and_inbox(self):
        r = self.login(self.owner).get(reverse('web:sale_list'))
        self.assertContains(r, reverse('web:dashboard'))
        self.assertContains(r, reverse('web:notification_list'))
        self.assertContains(r, 'Clôture de caisse')

    def test_employee_menu_hides_manager_entries(self):
        r = self.login(self.employee).get(reverse('web:sale_list'))
        self.assertNotContains(r, 'Clôture de caisse')

    def test_bell_shows_unread_count(self):
        self.note(self.owner)
        r = self.login(self.owner).get(reverse('web:sale_list'))
        self.assertContains(r, '1 non lues')

    def test_dashboard_scoped_by_role(self):
        owner = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(owner, 'Encaissements')
        self.assertContains(owner, 'Crédit à recevoir')
        manager = self.login(self.manager).get(reverse('web:dashboard'))
        self.assertContains(manager, 'Notes ouvertes')
        self.assertNotContains(manager, 'Crédit à recevoir')
        self.assertNotContains(manager, 'Encaissements')
        emp = self.login(self.employee).get(reverse('web:dashboard'))
        self.assertContains(emp, 'Vos ventes')
        self.assertNotContains(emp, 'Notes ouvertes')
        self.assertNotContains(emp, 'Stock à surveiller')

    def test_dashboard_needs_sign_in_and_ignores_bad_period(self):
        self.assertEqual(
            Client().get(reverse('web:dashboard')).status_code, 302)
        r = self.login(self.owner).get(
            reverse('web:dashboard') + '?periode=nope')
        self.assertEqual(r.status_code, 200)

    def test_inbox_lists_only_own_notifications(self):
        self.note(self.owner, 'Pour le propriétaire', 'a')
        self.note(self.manager, 'Pour le gérant', 'b')
        r = self.login(self.owner).get(reverse('web:notification_list'))
        self.assertContains(r, 'Pour le propriétaire')
        self.assertNotContains(r, 'Pour le gérant')

    def test_mark_read_and_mark_all(self):
        n = self.note(self.owner, key='a')
        self.note(self.owner, key='b')
        c = self.login(self.owner)
        c.post(reverse('web:notification_read', args=[n.pk]))
        n.refresh_from_db()
        self.assertIsNotNone(n.read_at)
        c.post(reverse('web:notification_read_all'))
        r = c.get(reverse('web:notification_list'))
        self.assertContains(r, 'Tout est lu.')

    def test_cannot_mark_someone_elses_notification(self):
        n = self.note(self.owner)
        c = self.login(self.manager)
        c.post(reverse('web:notification_read', args=[n.pk]))
        n.refresh_from_db()
        self.assertIsNone(n.read_at)

    def test_read_actions_are_post_only(self):
        n = self.note(self.owner)
        c = self.login(self.owner)
        self.assertEqual(c.get(
            reverse('web:notification_read', args=[n.pk])).status_code, 405)
        self.assertEqual(c.get(
            reverse('web:notification_read_all')).status_code, 405)

    def test_sales_series_employee_sees_only_own(self):
        from dashboard.services import daily_sales_series
        series = daily_sales_series(
            pub_id=self.pub.pk, user=self.employee, days=7)
        self.assertEqual(len(series), 7)
        self.assertTrue(series[-1]['is_today'])
        with self.assertRaises(Exception):
            daily_sales_series(pub_id=self.pub.pk, user=self.outsider)

    def test_icon_and_badge_helpers(self):
        from .templatetags.ui import badge_tone, initials, short_fcfa
        self.assertEqual(initials('Castel 65cl'), 'C6')
        self.assertEqual(initials('Mutzig'), 'Mu')
        self.assertEqual(badge_tone('Bières'), badge_tone('Bières'))
        self.assertEqual(short_fcfa(21600), '21,6 k')
        self.assertEqual(short_fcfa(900), '900')
        self.assertEqual(short_fcfa(1250000), '1,25 M')


class RefinementTests(WebBase):

    def test_repeated_taps_show_as_one_line(self):
        sale = self.bill(items=3)
        r = self.login(self.employee).get(self.url('sale_detail', sale))
        self.assertContains(r, 'class="qty-now">3<', count=1)
        self.assertEqual(sale.items.count(), 3)   # records stay separate

    def test_minus_removes_one_and_plus_adds_one(self):
        sale = self.bill(items=2)
        c = self.login(self.employee)
        last = sale.items.order_by('added_at').last() if hasattr(
            sale.items.model, 'added_at') else sale.items.last()
        self.htmx(c, self.url('sale_remove_item', sale, last.pk))
        self.assertEqual(sale.items.count(), 1)
        self.htmx(c, self.url('sale_add_item', sale), {
            'product_unit_id': self.beer_bottle.pk, 'quantity': '1'})
        self.assertEqual(sale.items.count(), 2)

    def test_different_prices_stay_on_separate_lines(self):
        from web.views import _group_lines
        sale = self.bill(items=2)
        a, b = list(sale.items.all())
        b.unit_price = a.unit_price + 100
        self.assertEqual(len(_group_lines([a, b])), 2)
        b.unit_price = a.unit_price
        self.assertEqual(len(_group_lines([a, b])), 1)

    def test_paid_bill_has_no_steppers(self):
        sale = self.bill(items=2)
        self.login(self.cashier).post(self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': str(sale.total_amount),
            'key': str(uuid4())})
        r = self.login(self.cashier).get(self.url('sale_detail', sale))
        self.assertNotContains(r, 'class="stepper"')

    def test_sales_screen_uses_light_snapshot_and_few_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        c = self.login(self.owner)
        c.get(reverse('web:sale_list'))
        with CaptureQueriesContext(connection) as q:
            r = c.get(reverse('web:sale_list'))
        self.assertEqual(r.status_code, 200)
        self.assertLess(len(q), 25)

    def test_snapshot_role_scoping_and_trend(self):
        from dashboard.services import sales_trend, today_snapshot
        emp = today_snapshot(pub_id=self.pub.pk, user=self.employee)
        self.assertNotIn('open_bills', emp)
        mgr = today_snapshot(pub_id=self.pub.pk, user=self.manager)
        self.assertIn('open_bills', mgr)
        self.assertNotIn('credit_outstanding', mgr)
        self.assertIsNone(sales_trend(pub_id=self.pub.pk, user=self.owner))
        with self.assertRaises(Exception):
            today_snapshot(pub_id=self.pub.pk, user=self.outsider)

    def test_shell_names_the_pub(self):
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(r, 'class="side-pub"')


class SetupAndCancelTests(WebBase):

    def settings_url(self, name='web:settings', *a):
        return reverse(name, args=a)

    # ---- cancelling notes
    def test_empty_note_can_be_deleted_by_employee(self):
        sale = self.bill(items=0)
        c = self.login(self.employee)
        c.post(reverse('web:sale_cancel', args=[sale.pk]))
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'CANCELLED')
        page = c.get(reverse('web:sale_list'))
        self.assertContains(page, 'Aucune note ouverte')
        self.assertNotContains(page, 'class="rowcard"')

    def test_note_with_items_needs_manager_and_reason(self):
        sale = self.bill(items=2)
        r = self.login(self.employee).post(
            reverse('web:sale_cancel', args=[sale.pk]), {'reason': 'x'})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')
        c = self.login(self.manager)
        c.post(reverse('web:sale_cancel', args=[sale.pk]), {'reason': ''})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')
        c.post(reverse('web:sale_cancel', args=[sale.pk]), {'reason': 'Client parti'})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'CANCELLED')
        self.assertEqual(sale.void_reason, 'Client parti')
        from core.models import AuditEvent, Notification
        self.assertTrue(AuditEvent.objects.filter(action='sale.cancelled').exists())
        self.assertTrue(Notification.objects.filter(
            dedupe_key=f'sale_cancelled:{sale.pk}').exists())

    def _pay_note(self, sale):
        c = self.login(self.owner)
        c.post(reverse('web:sale_pay', args=[sale.pk]), {
            'method': 'CASH', 'amount': '100', 'key': str(uuid4())})

    def test_paid_note_cannot_be_cancelled_by_a_manager(self):
        sale = self.bill(items=1)
        self._pay_note(sale)
        self.login(self.manager).post(
            reverse('web:sale_cancel', args=[sale.pk]), {'reason': 'oops'})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')

    def test_owner_can_delete_a_paid_note_and_it_is_refunded(self):
        from sales.models import Payment
        sale = self.bill(items=1)
        self._pay_note(sale)
        c = self.login(self.owner)
        # a reason is required
        c.post(reverse('web:sale_cancel', args=[sale.pk]), {'reason': ''})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')
        c.post(reverse('web:sale_cancel', args=[sale.pk]), {'reason': 'Erreur de caisse'})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'CANCELLED')
        paid = sum(p.amount for p in Payment.objects.filter(
            sale=sale, kind='PAYMENT'))
        back = sum(p.amount for p in Payment.objects.filter(
            sale=sale, kind='REFUND'))
        self.assertEqual(paid, back)
        from core.models import AuditEvent
        self.assertTrue(AuditEvent.objects.filter(
            action='sale.cancelled', object_id=str(sale.pk)).exists())

    def test_owner_sees_the_delete_form_on_a_paid_note(self):
        sale = self.bill(items=1)
        self._pay_note(sale)
        page = self.login(self.owner).get(
            reverse('web:sale_detail', args=[sale.pk]))
        self.assertContains(page, 'Rembourser et supprimer')
        page = self.login(self.manager).get(
            reverse('web:sale_detail', args=[sale.pk]))
        self.assertNotContains(page, 'Rembourser et supprimer')

    def test_cancelled_note_is_gone_and_cannot_be_opened(self):
        sale = self.bill(items=0)
        c = self.login(self.owner)
        c.post(reverse('web:sale_cancel', args=[sale.pk]))
        self.assertEqual(c.get(reverse('web:sale_detail', args=[sale.pk])).status_code, 302)
        self.assertEqual(c.get(reverse('web:sale_receipt', args=[sale.pk])).status_code, 302)

    def test_cancel_is_post_only_and_pub_scoped(self):
        sale = self.bill(items=0)
        c = self.login(self.owner)
        self.assertEqual(c.get(reverse('web:sale_cancel', args=[sale.pk])).status_code, 405)
        r = self.login(self.outsider).post(
            reverse('web:sale_cancel', args=[sale.pk]))
        self.assertIn(r.status_code, (302, 404))
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')

    # ---- settings access
    def test_settings_owner_only(self):
        for who in (self.manager, self.employee):
            r = self.login(who).get(reverse('web:settings'))
            self.assertEqual(r.status_code, 302)
        self.assertEqual(self.login(self.owner).get(reverse('web:settings')).status_code, 200)

    def test_manager_cannot_post_settings(self):
        c = self.login(self.manager)
        for name in ('settings_profile', 'settings_product', 'settings_member_add'):
            self.assertEqual(c.post(reverse(f'web:{name}'), {'name': 'x'}).status_code, 302)
        self.pub.refresh_from_db()
        self.assertNotEqual(self.pub.name, 'x')

    # ---- branding
    def test_branding_saved_and_applied(self):
        c = self.login(self.owner)
        r = c.post(reverse('web:settings_profile'), {
            'name': 'Chez Mama', 'brand_accent': '#ff7a59', 'brand_dark': '#14192b'})
        self.assertEqual(r.status_code, 302)
        page = c.get(reverse('web:dashboard'))
        self.assertContains(page, '--gold:#ff7a59')
        self.assertContains(page, '--wine:#14192b')
        self.assertContains(page, 'Chez Mama')

    def test_bad_colours_rejected(self):
        c = self.login(self.owner)
        for accent, dark in [('red', '#14192b'), ('#ff7a59', '#ffffff'),
                             ('#151a2c', '#14192b'), ('#ff7a59;}', '#14192b')]:
            r = c.post(reverse('web:settings_profile'), {
                'name': 'X', 'brand_accent': accent, 'brand_dark': dark})
            self.assertEqual(r.status_code, 400, (accent, dark))
        self.pub.refresh_from_db()
        self.assertEqual(self.pub.brand_dark, '#2a1220')

    def test_stored_bad_colour_never_reaches_the_page(self):
        from core.models import Pub
        Pub.objects.filter(pk=self.pub.pk).update(brand_accent='x;}</s>')
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertNotContains(r, 'x;}')
        self.assertContains(r, '--gold:#f0b429')

    # ---- quick product
    def post_product(self, **extra):
        data = {'name': 'Primus 72cl', 'category': 'Bières', 'price': '1100',
                'opening_stock': '24', 'cost_price': '800'}
        data.update(extra)
        return self.login(self.owner).post(reverse('web:settings_product'), data)

    def test_quick_product_is_sellable_with_stock_and_history(self):
        from catalog.models import Product, ProductUnit
        from inventory.models import StockBalance, StockMovement
        self.assertEqual(self.post_product().status_code, 302)
        p = Product.objects.get(pub=self.pub, name='Primus 72cl')
        pu = p.units.get()
        self.assertTrue(pu.is_sellable and pu.is_default_sale_unit)
        self.assertEqual(pu.price_history.count(), 1)
        self.assertEqual(StockBalance.objects.get(pub=self.pub, product=p).quantity, 24)
        self.assertEqual(StockMovement.objects.filter(
            product=p, movement_type='OPENING_STOCK').count(), 1)
        sale = self.bill(items=0)
        r = self.login(self.owner).get(reverse('web:sale_detail', args=[sale.pk]))
        self.assertContains(r, 'Primus 72cl')

    def test_quick_product_validation(self):
        from catalog.models import Product
        before = Product.objects.count()
        for bad in ({'price': '0'}, {'price': 'abc'}, {'name': ' '},
                    {'category': ''}, {'opening_stock': '-3'},
                    {'opening_stock': '2,5'}, {'price': '-1'}):
            self.assertEqual(self.post_product(**bad).status_code, 400, bad)
        self.assertEqual(Product.objects.count(), before)
        self.post_product()
        self.assertEqual(self.post_product(name='primus 72CL').status_code, 400)

    def test_category_reused_case_insensitively(self):
        from catalog.models import Category
        self.post_product()
        self.post_product(name='Isenbeck', category='bières')
        self.assertEqual(Category.objects.filter(pub=self.pub, name__iexact='bières').count(), 1)

    # ---- team
    def test_add_member_and_login(self):
        c = self.login(self.owner)
        r = c.post(reverse('web:settings_member_add'), {
            'username': 'serveur1', 'role': 'EMPLOYEE', 'password': 'Tr0ub4dor&3xx'})
        self.assertEqual(r.status_code, 302)
        from accounts.models import PubMembership
        m = PubMembership.objects.get(pub=self.pub, user__username='serveur1')
        self.assertEqual(m.role, 'EMPLOYEE')
        self.assertTrue(Client().login(username='serveur1', password='Tr0ub4dor&3xx'))

    def test_add_member_rules(self):
        c = self.login(self.owner)
        base = {'username': 'new1', 'role': 'EMPLOYEE', 'password': 'Tr0ub4dor&3xx'}
        for bad in ({'role': 'OWNER'}, {'password': '123'},
                    {'username': 'ab'}, {'username': self.employee.username},
                    {'username': self.employee.username.upper()}):
            data = dict(base, **bad)
            self.assertEqual(c.post(reverse('web:settings_member_add'), data).status_code, 400, bad)

    def test_deactivate_member_blocks_access_and_protects_owner(self):
        from accounts.models import PubMembership
        m = PubMembership.objects.get(pub=self.pub, user=self.employee)
        c = self.login(self.owner)
        c.post(reverse('web:settings_member_toggle', args=[m.pk]), {'active': '0'})
        m.refresh_from_db()
        self.assertFalse(m.is_active)
        self.assertNotEqual(self.login(self.employee).get(reverse('web:sale_list')).status_code, 200)
        own = PubMembership.objects.get(pub=self.pub, user=self.owner)
        c.post(reverse('web:settings_member_toggle', args=[own.pk]), {'active': '0'})
        own.refresh_from_db()
        self.assertTrue(own.is_active)

    def test_progress_checklist(self):
        from core.setup_services import setup_progress
        steps = {s['key']: s['done'] for s in setup_progress(self.pub)}
        self.assertTrue(steps['products'])
        self.assertTrue(steps['team'])
        self.assertFalse(steps['brand'])
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertContains(r, 'Préparez votre pub')

    def test_static_urls_carry_a_version(self):
        r = self.login(self.owner).get(reverse('web:dashboard'))
        self.assertRegex(r.content.decode(), r'app\.css\?v=\d+')
