"""Count, incident, history and loss screens."""

from decimal import Decimal

from django.urls import reverse

from inventory import stocktake as st
from inventory.models import StockBalance, StockCount, StockIncident

from .tests import WebBase

D = Decimal


class Base(WebBase):

    def setUp(self):
        super().setUp()
        self.m = self.login(self.manager)
        self.o = self.login(self.owner)
        self.c = self.login(self.cashier)
        self.w = self.login(self.employee)

    def url(self, name, *args):
        return reverse(f'web:{name}', args=args)

    def qty(self):
        return StockBalance.objects.get(product=self.beer).quantity

    def count(self):
        return st.start_count(pub_id=self.pub.pk, user=self.manager)

    def type_counts(self, client, count, beer_qty):
        data = {}
        for item in count.items.all():
            q = beer_qty if item.product == self.beer else item.expected_quantity
            data[f'q_{item.pk}'] = str(q)
            if item.product == self.beer and q != item.expected_quantity:
                data[f'r_{item.pk}'] = 'MISCOUNT'
        return client.post(self.url('count_save', count.pk), data)


class AccessTests(Base):

    def test_staff_cannot_open_manager_screens(self):
        for client in (self.c, self.w):
            for name in ('count_list', 'loss_report'):
                self.assertEqual(client.get(self.url(name)).status_code, 404)
            self.assertEqual(
                client.post(self.url('count_start')).status_code, 404)

    def test_everyone_can_open_incidents(self):
        for client in (self.c, self.w, self.m, self.o):
            self.assertEqual(client.get(self.url('incident_list')).status_code,
                             200)

    def test_staff_cannot_review_incidents_or_adjust(self):
        i = st.report_incident(
            pub_id=self.pub.pk, user=self.employee, product_id=self.beer.pk,
            incident_type='BREAKAGE', quantity='1', description='x')
        r = self.w.post(self.url('incident_review', i.pk),
                        {'decision': 'accept'})
        self.assertEqual(r.status_code, 404)
        r = self.c.post(self.url('stock_adjust', self.beer.pk),
                        {'delta': '1', 'reason': 'x'})
        self.assertEqual(r.status_code, 404)

    def test_only_owner_sets_thresholds(self):
        r = self.m.post(self.url('count_thresholds'),
                        {'total': '1', 'percent': '1'})
        self.assertEqual(r.status_code, 404)
        r = self.o.post(self.url('count_thresholds'),
                        {'total': '5000', 'percent': '5'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(st.get_thresholds(self.pub), (D('5000'), D('5')))

    def test_post_views_reject_get(self):
        self.assertEqual(self.m.get(self.url('count_start')).status_code, 405)
        self.assertEqual(self.m.get(self.url('incident_add')).status_code, 405)


class CountScreens(Base):

    def test_blind_until_complete_then_shows_expected(self):
        r = self.m.post(self.url('count_start'), {})
        count = StockCount.objects.get(pub=self.pub)
        self.assertRedirects(r, self.url('count_detail', count.pk),
                             fetch_redirect_response=False)
        page = self.m.get(self.url('count_detail', count.pk))
        self.assertNotContains(page, 'attendu')
        self.type_counts(self.m, count, D('19'))
        page = self.m.get(self.url('count_detail', count.pk))
        self.assertContains(page, 'attendu')
        self.assertContains(page, 'Valider l')

    def test_full_flow_updates_stock(self):
        count = self.count()
        self.type_counts(self.m, count, D('19'))
        r = self.m.post(self.url('count_validate', count.pk))
        self.assertEqual(r.status_code, 302)
        count.refresh_from_db()
        self.assertEqual(count.status, StockCount.Status.APPROVED)
        self.assertEqual(self.qty(), D('19'))

    def test_big_loss_waits_for_owner_then_owner_validates(self):
        count = self.count()
        self.type_counts(self.m, count, D('5'))
        self.m.post(self.url('count_validate', count.pk))
        count.refresh_from_db()
        self.assertEqual(count.status, StockCount.Status.SUBMITTED)
        self.assertEqual(self.qty(), D('20'))
        page = self.o.get(self.url('count_detail', count.pk))
        self.assertContains(page, 'Renvoyer au gérant')
        self.o.post(self.url('count_validate', count.pk))
        self.assertEqual(self.qty(), D('5'))

    def test_save_shows_error_for_bad_number(self):
        count = self.count()
        item = count.items.get(product=self.beer)
        self.m.post(self.url('count_save', count.pk),
                    {f'q_{item.pk}': '1.5'})
        page = self.m.get(self.url('count_detail', count.pk))
        self.assertContains(page, 'nombre entier')

    def test_cancel_and_sheet(self):
        count = self.count()
        self.assertEqual(
            self.m.get(self.url('count_print', count.pk)).status_code, 200)
        self.m.post(self.url('count_cancel', count.pk), {'reason': 'Test'})
        count.refresh_from_db()
        self.assertEqual(count.status, StockCount.Status.CANCELLED)

    def test_other_pub_count_is_404(self):
        other = StockCount.objects.create(pub=self.other_pub)
        self.assertEqual(
            self.m.get(self.url('count_detail', other.pk)).status_code, 404)


class IncidentScreens(Base):

    def test_waitress_reports_manager_accepts(self):
        r = self.w.post(self.url('incident_add'), {
            'product': str(self.beer.pk), 'incident_type': 'BREAKAGE',
            'quantity': '2', 'description': 'Tombé'})
        self.assertEqual(r.status_code, 302)
        i = StockIncident.objects.get()
        self.assertEqual(i.status, StockIncident.Status.OPEN)
        self.assertContains(self.m.get(self.url('incident_list')), 'Accepter')
        self.assertNotContains(self.w.get(self.url('incident_list')),
                               'Accepter')
        self.m.post(self.url('incident_review', i.pk),
                    {'decision': 'accept'})
        self.assertEqual(self.qty(), D('18'))

    def test_reject_needs_note(self):
        i = st.report_incident(
            pub_id=self.pub.pk, user=self.cashier, product_id=self.beer.pk,
            incident_type='SPILLAGE', quantity='1', description='x')
        self.m.post(self.url('incident_review', i.pk), {'decision': 'reject'})
        i.refresh_from_db()
        self.assertEqual(i.status, StockIncident.Status.OPEN)
        self.m.post(self.url('incident_review', i.pk),
                    {'decision': 'reject', 'note': 'Faux'})
        i.refresh_from_db()
        self.assertEqual(i.status, StockIncident.Status.DISMISSED)

    def test_staff_sees_only_own_reports(self):
        st.report_incident(
            pub_id=self.pub.pk, user=self.cashier, product_id=self.beer.pk,
            incident_type='SPILLAGE', quantity='1', description='secret-c')
        page = self.w.get(self.url('incident_list') + '?statut=tous')
        self.assertNotContains(page, 'secret-c')


class HistoryAndLosses(Base):

    def test_adjust_and_history(self):
        r = self.m.post(self.url('stock_adjust', self.beer.pk),
                        {'delta': '-3', 'reason': 'Erreur de saisie'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.qty(), D('17'))
        page = self.m.get(self.url('stock_product', self.beer.pk))
        self.assertContains(page, 'Ajustement stock')

    def test_adjust_without_reason_is_refused(self):
        self.m.post(self.url('stock_adjust', self.beer.pk),
                    {'delta': '1', 'reason': ''})
        self.assertEqual(self.qty(), D('20'))

    def test_loss_report_page(self):
        st.report_incident(
            pub_id=self.pub.pk, user=self.manager, product_id=self.beer.pk,
            incident_type='BREAKAGE', quantity='2', description='x')
        page = self.m.get(self.url('loss_report'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Casse')
        self.assertEqual(
            self.m.get(self.url('loss_report') + '?mois=abc').status_code, 200)
