"""Suppliers, deliveries and the stock overview."""

from decimal import Decimal

from django.core.exceptions import ValidationError

from core.models import AuditEvent
from finance.models import CashMovement, Expense, ExpenseCategory
from sales.tests import SalesTestBase

from . import purchasing as pur
from .models import Delivery, DeliveryItem, StockBalance, Supplier

D = Decimal


class PurchBase(SalesTestBase):

    def setUp(self):
        super().setUp()
        self.supplier = pur.create_supplier(
            pub_id=self.pub.pk, user=self.manager, name='Brasseries du Cameroun',
            phone_number='699000000')

    def audit(self, action):
        return AuditEvent.objects.filter(pub=self.pub, action=action)

    def draft(self, user=None, **kw):
        data = dict(pub_id=self.pub.pk, user=user or self.manager,
                    supplier_id=self.supplier.pk, reference='BL-1')
        data.update(kw)
        return pur.create_delivery(**data)

    def item(self, delivery, user=None, pu=None, qty='1', cost='0'):
        return pur.add_delivery_item(
            delivery_id=delivery.pk, user=user or self.manager,
            product_unit_id=(pu or self.beer_crate).pk, quantity=qty,
            unit_cost=cost)


class SupplierTests(PurchBase):

    def test_managers_only_and_unique_names(self):
        for user in (self.cashier, self.employee, self.outsider,
                     self.other_owner):
            with self.assertRaises(ValidationError):
                pur.create_supplier(pub_id=self.pub.pk, user=user, name='X')
        with self.assertRaises(ValidationError):
            pur.create_supplier(pub_id=self.pub.pk, user=self.owner,
                                name=' brasseries du cameroun ')
        with self.assertRaises(ValidationError):
            pur.create_supplier(pub_id=self.pub.pk, user=self.owner, name=' ')
        self.assertEqual(self.audit('supplier.created').count(), 1)

    def test_update_and_deactivate(self):
        pur.update_supplier(pub_id=self.pub.pk, user=self.owner,
                            supplier_id=self.supplier.pk, name='SABC',
                            phone_number='677')
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.name, 'SABC')
        pur.set_supplier_active(pub_id=self.pub.pk, user=self.owner,
                                supplier_id=self.supplier.pk, active=False)
        self.supplier.refresh_from_db()
        self.assertFalse(self.supplier.is_active)
        with self.assertRaises(ValidationError):
            self.draft()

    def test_cannot_deactivate_with_a_draft_open(self):
        self.draft()
        with self.assertRaises(ValidationError):
            pur.set_supplier_active(pub_id=self.pub.pk, user=self.owner,
                                    supplier_id=self.supplier.pk,
                                    active=False)

    def test_supplier_of_another_pub_is_not_reachable(self):
        with self.assertRaises(ValidationError):
            pur.update_supplier(
                pub_id=self.other_pub.pk, user=self.other_owner,
                supplier_id=self.supplier.pk, name='Hacked')


class DraftTests(PurchBase):

    def test_cashier_can_start_a_draft_waitress_cannot(self):
        d = self.draft(user=self.cashier)
        self.assertEqual(d.status, Delivery.Status.DRAFT)
        self.assertEqual(d.created_by, self.cashier)
        for user in (self.employee, self.outsider, self.other_owner):
            with self.assertRaises(ValidationError):
                self.draft(user=user)

    def test_future_dates_and_bad_dates_are_refused(self):
        with self.assertRaises(ValidationError):
            self.draft(delivery_date='2999-01-01')
        with self.assertRaises(ValidationError):
            self.draft(delivery_date='soon')
        self.assertEqual(self.draft(delivery_date='2026-01-05')
                         .delivery_date.isoformat(), '2026-01-05')

    def test_cashier_lists_quantities_and_costs_are_ignored(self):
        d = self.draft(user=self.cashier)
        line = self.item(d, user=self.cashier, qty='3', cost='99999')
        self.assertEqual(line.quantity, D('3'))
        self.assertEqual(line.unit_cost, D('0'))

    def test_cashier_cannot_touch_someone_elses_draft(self):
        d = self.draft(user=self.manager)
        with self.assertRaises(ValidationError):
            self.item(d, user=self.cashier)

    def test_manager_sets_costs_and_same_unit_adds_up(self):
        d = self.draft()
        self.item(d, qty='1', cost='12000')
        line = self.item(d, qty='2', cost='13000')
        self.assertEqual(DeliveryItem.objects.filter(delivery=d).count(), 1)
        self.assertEqual(line.quantity, D('3'))
        self.assertEqual(line.unit_cost, D('13000'))

    def test_item_rules(self):
        d = self.draft()
        for kw in ({'qty': '0'}, {'qty': '-1'}, {'qty': 'x'},
                   {'qty': '1.5'}, {'cost': '-3'}, {'cost': '1.234'}):
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    self.item(d, **kw)
        self.beer_crate.is_purchasable = False
        self.beer_crate.save()
        with self.assertRaises(ValidationError):
            self.item(d)

    def test_product_of_another_pub_is_refused(self):
        from catalog.models import Category, Product, ProductUnit
        cat = Category.objects.create(pub=self.other_pub, name='X')
        prod = Product.objects.create(
            pub=self.other_pub, name='Foreign', category=cat,
            stock_unit=self.bottle)
        pu = ProductUnit.objects.create(
            product=prod, unit=self.bottle, conversion_factor=1,
            current_price=D('100'), is_default_sale_unit=True,
            is_default_purchase_unit=True)
        d = self.draft()
        with self.assertRaises(ValidationError):
            self.item(d, pu=pu)

    def test_inactive_or_untracked_products_are_refused(self):
        d = self.draft()
        self.beer.track_inventory = False
        self.beer.save()
        with self.assertRaises(ValidationError):
            self.item(d)
        self.beer.track_inventory = True
        self.beer.is_active = False
        self.beer.save()
        with self.assertRaises(ValidationError):
            self.item(d)

    def test_remove_item_and_discard(self):
        d = self.draft(user=self.cashier)
        line = self.item(d, user=self.cashier)
        pur.remove_delivery_item(delivery_id=d.pk, user=self.cashier,
                                 item_id=line.pk)
        self.assertEqual(d.items.count(), 0)
        with self.assertRaises(ValidationError):
            pur.discard_delivery(delivery_id=d.pk, user=self.cashier,
                                 reason=' ')
        pur.discard_delivery(delivery_id=d.pk, user=self.cashier,
                             reason='Saisie par erreur')
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.CANCELLED)
        with self.assertRaises(ValidationError):
            self.item(d, user=self.cashier)

    def test_only_managers_set_costs_after_the_fact(self):
        d = self.draft(user=self.cashier)
        line = self.item(d, user=self.cashier)
        with self.assertRaises(ValidationError):
            pur.set_item_cost(delivery_id=d.pk, user=self.cashier,
                              item_id=line.pk, unit_cost='100')
        pur.set_item_cost(delivery_id=d.pk, user=self.manager,
                          item_id=line.pk, unit_cost='12000')
        line.refresh_from_db()
        self.assertEqual(line.unit_cost, D('12000'))


class ReceiveTests(PurchBase):

    def ready(self, qty='1', cost='15000'):
        d = self.draft()
        self.item(d, qty=qty, cost=cost)
        return d

    def test_receiving_updates_stock_and_average_cost(self):
        d = self.ready()
        pur.receive(delivery_id=d.pk, user=self.manager)
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.RECEIVED)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, D('44'))
        self.assertEqual(self.balance.average_unit_cost.quantize(D('0.01')),
                         D('568.18'))

    def test_cashier_cannot_receive(self):
        d = self.draft(user=self.cashier)
        self.item(d, user=self.cashier)
        with self.assertRaises(ValidationError):
            pur.receive(delivery_id=d.pk, user=self.cashier)

    def test_all_costs_are_needed_and_an_empty_delivery_is_refused(self):
        d = self.draft(user=self.cashier)
        with self.assertRaises(ValidationError):
            pur.receive(delivery_id=d.pk, user=self.manager)
        self.item(d, user=self.cashier)
        with self.assertRaises(ValidationError) as ctx:
            pur.receive(delivery_id=d.pk, user=self.manager)
        self.assertIn("prix d'achat", str(ctx.exception))
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, D('20'))

    def test_received_delivery_cannot_be_edited_or_received_twice(self):
        d = self.ready()
        pur.receive(delivery_id=d.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            self.item(d)
        with self.assertRaises(ValidationError):
            pur.receive(delivery_id=d.pk, user=self.manager)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, D('44'))

    def test_cash_payment_creates_an_expense_and_lowers_the_drawer(self):
        d = self.ready(qty='2', cost='12000')
        pur.receive(delivery_id=d.pk, user=self.manager, pay_method='CASH')
        expense = Expense.objects.get(pub=self.pub)
        self.assertEqual(expense.amount, D('24000'))
        self.assertEqual(expense.source, 'CASH')
        self.assertEqual(expense.category.name, 'Approvisionnement')
        self.assertEqual(expense.reference, 'BL-1')
        self.assertIn('Brasseries du Cameroun', expense.description)
        self.assertEqual(self.audit('delivery.payment_noted').count(), 1)

    def test_partial_mobile_money_payment(self):
        d = self.ready(qty='2', cost='12000')
        pur.receive(delivery_id=d.pk, user=self.manager,
                    pay_method='MTN_MOMO', paid_amount='10000')
        expense = Expense.objects.get(pub=self.pub)
        self.assertEqual(expense.amount, D('10000'))
        self.assertEqual(expense.source, 'MTN_MOMO')

    def test_credit_or_no_payment_records_no_expense(self):
        for method in ('CREDIT', ''):
            with self.subTest(method=method):
                d = self.ready()
                pur.receive(delivery_id=d.pk, user=self.manager,
                            pay_method=method)
        self.assertEqual(Expense.objects.filter(pub=self.pub).count(), 0)

    def test_bad_payment_values_stop_everything(self):
        d = self.ready()
        for kw in ({'pay_method': 'BITCOIN'},
                   {'pay_method': 'CASH', 'paid_amount': '-5'},
                   {'pay_method': 'CASH', 'paid_amount': 'abc'}):
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    pur.receive(delivery_id=d.pk, user=self.manager, **kw)
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.DRAFT)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, D('20'))

    def test_expense_failure_rolls_the_receipt_back(self):
        from unittest import mock
        d = self.ready()
        with mock.patch('finance.services.record_expense',
                        side_effect=ValidationError('boom')):
            with self.assertRaises(ValidationError):
                pur.receive(delivery_id=d.pk, user=self.manager,
                            pay_method='CASH')
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.DRAFT)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, D('20'))

    def test_reuses_an_existing_supply_category(self):
        cat = ExpenseCategory.objects.create(pub=self.pub,
                                             name='Approvisionnement')
        d = self.ready()
        pur.receive(delivery_id=d.pk, user=self.manager, pay_method='CASH')
        self.assertEqual(ExpenseCategory.objects.filter(
            pub=self.pub, name='Approvisionnement').count(), 1)
        self.assertEqual(Expense.objects.get().category, cat)


class StockOverviewTests(PurchBase):

    def test_overview_rows_totals_and_alerts(self):
        self.beer.reorder_level = D('25')
        self.beer.save()
        out = pur.stock_overview(pub_id=self.pub.pk, user=self.manager)
        row = next(r for r in out['rows'] if r['product'] == self.beer)
        self.assertEqual(row['quantity'], D('20'))
        self.assertEqual(row['status'], 'LOW')
        self.assertEqual(row['value'], D('10000'))
        self.assertGreaterEqual(out['value'], D('10000'))
        self.assertGreaterEqual(out['low'], 1)

    def test_product_without_a_balance_counts_as_zero(self):
        self.snack.track_inventory = True
        self.snack.save()
        StockBalance.objects.filter(product=self.snack).delete()
        out = pur.stock_overview(pub_id=self.pub.pk, user=self.manager)
        row = next(r for r in out['rows'] if r['product'] == self.snack)
        self.assertEqual(row['status'], 'ZERO')
        self.assertGreaterEqual(out['zero'], 1)

    def test_managers_only_and_inactive_products_hidden(self):
        for user in (self.cashier, self.employee):
            with self.assertRaises(ValidationError):
                pur.stock_overview(pub_id=self.pub.pk, user=user)
        self.beer.is_active = False
        self.beer.save()
        out = pur.stock_overview(pub_id=self.pub.pk, user=self.owner)
        self.assertNotIn(self.beer, [r['product'] for r in out['rows']])
