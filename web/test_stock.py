"""Stock page, suppliers and deliveries screens."""

from decimal import Decimal

from django.urls import reverse

from inventory import purchasing as pur
from inventory.models import Delivery, StockBalance, Supplier

from .tests import WebBase

D = Decimal


class StockWebBase(WebBase):

    def setUp(self):
        super().setUp()
        self.m = self.login(self.manager)
        self.o = self.login(self.owner)
        self.c = self.login(self.cashier)
        self.w = self.login(self.employee)
        self.supplier = pur.create_supplier(
            pub_id=self.pub.pk, user=self.manager, name='Brasseries du Sud')

    def url(self, name, *args):
        return reverse(f'web:{name}', args=args)

    def draft(self, user=None):
        return pur.create_delivery(
            pub_id=self.pub.pk, user=user or self.manager,
            supplier_id=self.supplier.pk)


class AccessTests(StockWebBase):

    def test_waitress_is_refused_everywhere(self):
        for name in ('stock_page', 'supplier_list', 'delivery_list',
                     'delivery_new'):
            self.assertEqual(self.w.get(self.url(name)).status_code, 404, name)

    def test_cashier_only_gets_deliveries(self):
        self.assertEqual(self.c.get(self.url('delivery_list')).status_code, 200)
        self.assertEqual(self.c.get(self.url('delivery_new')).status_code, 200)
        self.assertEqual(self.c.get(self.url('stock_page')).status_code, 404)
        self.assertEqual(self.c.get(self.url('supplier_list')).status_code, 404)

    def test_cashier_sees_only_her_own_deliveries(self):
        mine = self.draft(self.cashier)
        other = self.draft(self.manager)
        self.assertEqual(
            self.c.get(self.url('delivery_detail', mine.pk)).status_code, 200)
        self.assertEqual(
            self.c.get(self.url('delivery_detail', other.pk)).status_code, 404)

    def test_cashier_never_sees_costs_or_receive_form(self):
        d = self.draft(self.cashier)
        pur.add_delivery_item(delivery_id=d.pk, user=self.cashier,
                              product_unit_id=self.beer_crate.pk, quantity='2')
        html = self.c.get(self.url('delivery_detail', d.pk)).content.decode()
        self.assertNotIn('Réceptionner', html)
        self.assertNotIn("Prix d'achat", html)

    def test_cashier_cannot_receive(self):
        d = self.draft(self.cashier)
        r = self.c.post(self.url('delivery_receive', d.pk))
        self.assertEqual(r.status_code, 404)

    def test_other_pub_supplier_is_404(self):
        s = Supplier.objects.create(pub=self.other_pub, name='Autre')
        self.assertEqual(
            self.m.get(self.url('supplier_detail', s.pk)).status_code, 404)


class StockPageTests(StockWebBase):

    def test_shows_value_and_alerts_filter(self):
        r = self.m.get(self.url('stock_page'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Valeur du stock')
        r = self.m.get(self.url('stock_page') + '?vue=alertes')
        self.assertEqual(r.status_code, 200)

    def test_zero_stock_flagged(self):
        StockBalance.objects.filter(product=self.beer).update(quantity=0)
        r = self.m.get(self.url('stock_page') + '?vue=alertes')
        self.assertContains(r, 'Rupture')


class SupplierTests(StockWebBase):

    def test_add_edit_deactivate(self):
        r = self.m.post(self.url('supplier_add'),
                        {'name': 'Nouveau', 'phone_number': '677'})
        self.assertEqual(r.status_code, 302)
        s = Supplier.objects.get(pub=self.pub, name='Nouveau')
        self.m.post(self.url('supplier_update', s.pk),
                    {'name': 'Renommé', 'phone_number': '699'})
        s.refresh_from_db()
        self.assertEqual(s.name, 'Renommé')
        self.m.post(self.url('supplier_active', s.pk), {'active': '0'})
        s.refresh_from_db()
        self.assertFalse(s.is_active)
        self.assertNotContains(self.m.get(self.url('supplier_list')),
                               'Renommé')
        self.assertContains(self.m.get(self.url('supplier_list') + '?statut=tous'),
                            'Renommé')

    def test_detail_lists_deliveries(self):
        self.draft()
        self.assertContains(
            self.m.get(self.url('supplier_detail', self.supplier.pk)),
            'Brouillon')

    def test_supplier_with_draft_cannot_be_deactivated(self):
        self.draft()
        self.m.post(self.url('supplier_active', self.supplier.pk),
                    {'active': '0'})
        self.supplier.refresh_from_db()
        self.assertTrue(self.supplier.is_active)


class DeliveryFlowTests(StockWebBase):

    def test_full_flow_receives_and_updates_stock(self):
        r = self.m.post(self.url('delivery_new'),
                        {'supplier': str(self.supplier.pk),
                         'reference': 'BL-77'})
        self.assertEqual(r.status_code, 302)
        d = Delivery.objects.get(pub=self.pub, reference='BL-77')
        before = StockBalance.objects.get(product=self.beer).quantity
        self.m.post(self.url('delivery_item_add', d.pk),
                    {'product_unit': str(self.beer_crate.pk),
                     'quantity': '2', 'unit_cost': '10000'})
        page = self.m.get(self.url('delivery_detail', d.pk))
        self.assertContains(page, 'Total')
        r = self.m.post(self.url('delivery_receive', d.pk),
                        {'pay_method': 'CASH'})
        self.assertEqual(r.status_code, 302)
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.RECEIVED)
        after = StockBalance.objects.get(product=self.beer).quantity
        self.assertEqual(after - before, D('48'))

    def test_receive_blocked_without_costs(self):
        d = self.draft()
        self.m.post(self.url('delivery_item_add', d.pk),
                    {'product_unit': str(self.beer_crate.pk), 'quantity': '2'})
        self.m.post(self.url('delivery_receive', d.pk), {})
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.DRAFT)

    def test_remove_line_and_discard(self):
        d = self.draft()
        self.m.post(self.url('delivery_item_add', d.pk),
                    {'product_unit': str(self.beer_crate.pk), 'quantity': '1'})
        item = d.items.get()
        self.m.post(self.url('delivery_item_remove', d.pk, item.pk))
        self.assertEqual(d.items.count(), 0)
        self.m.post(self.url('delivery_discard', d.pk), {'reason': 'Erreur'})
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.CANCELLED)

    def test_discard_needs_reason_and_stays_on_page(self):
        d = self.draft()
        r = self.m.post(self.url('delivery_discard', d.pk), {'reason': ''})
        self.assertRedirects(r, self.url('delivery_detail', d.pk),
                             fetch_redirect_response=False)
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.DRAFT)

    def test_get_on_post_views_is_405(self):
        d = self.draft()
        self.assertEqual(
            self.m.get(self.url('delivery_receive', d.pk)).status_code, 405)

    def test_new_delivery_without_supplier_shows_error(self):
        r = self.m.post(self.url('delivery_new'), {})
        self.assertEqual(r.status_code, 400)

    def test_list_filters(self):
        self.draft()
        self.assertContains(self.m.get(self.url('delivery_list')),
                            'Brasseries du Sud')
        self.assertNotContains(
            self.m.get(self.url('delivery_list') + '?statut=recues'),
            'Brasseries du Sud')
