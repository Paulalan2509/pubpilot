from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.test import TestCase

from accounts.models import PubMembership
from catalog.models import Category, Product, ProductUnit, Unit
from core.models import AuditEvent, Pub
from inventory.models import StockBalance, StockMovement
from sales.models import Sale, SaleItem
from sales.payment_services import record_payment
from sales.services import (
    add_sale_item,
    complete_sale,
    open_sale,
    remove_sale_item,
    void_sale,
)

User = get_user_model()


class SalesTestBase(TestCase):
    """
    One pub with an owner, manager and employee, plus:
      - Test Beer: tracked, 20 bottles in stock, sold by the bottle
        (1000 FCFA) or by the crate (24 bottles, 20000 FCFA).
      - Test Snack: not stock-tracked.
    """

    def setUp(self):
        self.pub = Pub.objects.create(name='Test Pub')
        self.other_pub = Pub.objects.create(name='Other Pub')

        def make(username, role=None, pub=None, active=True):
            user = User.objects.create_user(
                username=username, password='test-password',
            )
            if role:
                PubMembership.objects.create(
                    pub=pub or self.pub, user=user,
                    role=role, is_active=active,
                )
            return user

        R = PubMembership.Role
        self.owner = make('owner', R.OWNER)
        self.manager = make('manager', R.MANAGER)
        self.employee = make('employee', R.EMPLOYEE)
        self.cashier = make('cashier', R.CASHIER)
        self.outsider = make('outsider')
        self.other_owner = make('other_owner', R.OWNER, self.other_pub)
        self.inactive = make('inactive', R.MANAGER, active=False)

        category = Category.objects.create(pub=self.pub, name='Drinks')
        self.bottle = Unit.objects.create(
            code='S_BTL', name_en='Bottle', name_fr='Bouteille',
            symbol='btl', allows_decimal=False,
        )
        self.crate = Unit.objects.create(
            code='S_CRATE', name_en='Crate', name_fr='Caisse',
            symbol='cr', allows_decimal=False,
        )
        self.litre = Unit.objects.create(
            code='S_L', name_en='Litre', name_fr='Litre',
            symbol='l', allows_decimal=True,
        )

        self.beer = Product.objects.create(
            pub=self.pub, category=category, name='Test Beer',
            stock_unit=self.bottle, track_inventory=True, is_active=True,
        )
        self.beer_bottle = ProductUnit.objects.create(
            product=self.beer, unit=self.bottle,
            conversion_factor=Decimal('1'),
            current_price=Decimal('1000.00'),
            is_sellable=True, is_default_sale_unit=True,
        )
        self.beer_crate = ProductUnit.objects.create(
            product=self.beer, unit=self.crate,
            conversion_factor=Decimal('24'),
            current_price=Decimal('20000.00'),
            is_sellable=True,
        )
        self.balance = StockBalance.objects.create(
            pub=self.pub, product=self.beer,
            quantity=Decimal('20.000'),
            average_unit_cost=Decimal('500.00'),
        )

        self.snack = Product.objects.create(
            pub=self.pub, category=category, name='Test Snack',
            stock_unit=self.bottle, track_inventory=False, is_active=True,
        )
        self.snack_unit = ProductUnit.objects.create(
            product=self.snack, unit=self.bottle,
            conversion_factor=Decimal('1'),
            current_price=Decimal('500.00'),
            is_sellable=True, is_default_sale_unit=True,
        )

    # helpers
    def pay(self, sale, user=None):
        """Pay whatever is still owed, in cash. No-op for an empty bill."""
        sale.refresh_from_db()
        from sales.services import _net_paid
        due = sale.total_amount - _net_paid(sale)
        if due > 0:
            record_payment(
                sale_id=sale.pk, user=user or self.cashier,
                method='CASH', amount=due,
            )

    def new_sale(self, user=None, **kw):
        return open_sale(pub_id=self.pub.pk, user=user or self.employee, **kw)

    def add(self, sale, unit=None, qty='1', user=None):
        return add_sale_item(
            sale_id=sale.pk, product_unit_id=(unit or self.beer_bottle).pk,
            quantity=qty, user=user or sale.opened_by,
        )

    def stock(self):
        self.balance.refresh_from_db()
        return self.balance.quantity

    def assert_ledger_matches(self, opening=Decimal('20.000')):
        total = (
            StockMovement.objects.filter(product=self.beer)
            .aggregate(t=Sum('quantity_delta'))['t'] or Decimal('0')
        )
        self.assertEqual(self.stock(), opening + total)


class OpenSaleTests(SalesTestBase):

    def test_any_active_member_can_open_a_bill(self):
        for user in (self.employee, self.manager, self.owner):
            with self.subTest(user=user.username):
                sale = self.new_sale(user, table_name='Table 3')
                self.assertEqual(sale.status, Sale.Status.OPEN)
                self.assertEqual(sale.opened_by, user)
                self.assertEqual(sale.table_name, 'Table 3')
                self.assertEqual(sale.total_amount, 0)

    def test_non_members_cannot_open_a_bill(self):
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.new_sale(user)
        self.assertFalse(Sale.objects.exists())

    def test_bill_numbers_are_sequential_per_pub(self):
        a, b = self.new_sale(), self.new_sale()
        other = open_sale(pub_id=self.other_pub.pk, user=self.other_owner)
        self.assertEqual((a.number, b.number), (1, 2))
        self.assertEqual(other.number, 1)

    def test_retry_with_same_key_returns_the_same_bill(self):
        key = uuid4()
        first = self.new_sale(idempotency_key=key)
        second = self.new_sale(idempotency_key=key)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Sale.objects.count(), 1)

    def test_key_cannot_be_reused_by_someone_else(self):
        key = uuid4()
        self.new_sale(self.employee, idempotency_key=key)
        with self.assertRaises(ValidationError):
            self.new_sale(self.manager, idempotency_key=key)

    def test_unknown_or_inactive_pub_rejected(self):
        with self.assertRaises(ValidationError):
            open_sale(pub_id=999999, user=self.owner)
        self.pub.is_active = False
        self.pub.save()
        with self.assertRaises(ValidationError):
            self.new_sale(self.owner)


class AddItemTests(SalesTestBase):

    def test_item_snapshots_catalogue_and_updates_total(self):
        sale = self.new_sale()
        item = self.add(sale, self.beer_crate, qty='2')
        self.assertEqual(item.product_name, 'Test Beer')
        self.assertEqual(item.unit_name, 'Caisse')
        self.assertEqual(item.unit_price, Decimal('20000.00'))
        self.assertEqual(item.conversion_factor, Decimal('24'))
        self.assertEqual(item.stock_quantity, Decimal('48.000'))
        self.assertEqual(item.line_total, Decimal('40000.00'))
        self.assertEqual(item.added_by, self.employee)
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('40000.00'))

    def test_employee_always_sells_at_catalogue_price(self):
        sale = self.new_sale()
        item = self.add(sale, qty='3')
        self.assertEqual(item.unit_price, self.beer_bottle.current_price)
        self.assertEqual(item.line_total, Decimal('3000.00'))

    def test_catalogue_price_change_does_not_alter_existing_lines(self):
        sale = self.new_sale()
        first = self.add(sale, qty='1')
        self.beer_bottle.current_price = Decimal('1200.00')
        self.beer_bottle.save()
        second = self.add(sale, qty='1')
        first.refresh_from_db()
        self.assertEqual(first.unit_price, Decimal('1000.00'))
        self.assertEqual(second.unit_price, Decimal('1200.00'))
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('2200.00'))

    def test_invalid_quantities_rejected(self):
        sale = self.new_sale()
        for bad in ('0', '-1', 'abc', 'NaN', 'Infinity', '1.5', '1.0001'):
            with self.subTest(quantity=bad):
                with self.assertRaises(ValidationError):
                    self.add(sale, qty=bad)
        self.assertFalse(SaleItem.objects.exists())

    def test_decimal_quantity_allowed_only_for_decimal_units(self):
        litre_unit = ProductUnit.objects.create(
            product=self.snack, unit=self.litre,
            conversion_factor=Decimal('1'),
            current_price=Decimal('800.00'), is_sellable=True,
        )
        sale = self.new_sale()
        item = self.add(sale, litre_unit, qty='0.5')
        self.assertEqual(item.line_total, Decimal('400.00'))

    def test_unavailable_products_rejected(self):
        sale = self.new_sale()
        self.beer_crate.is_sellable = False
        self.beer_crate.save()
        with self.assertRaises(ValidationError):
            self.add(sale, self.beer_crate)
        self.beer_bottle.is_active = False
        self.beer_bottle.save()
        with self.assertRaises(ValidationError):
            self.add(sale, self.beer_bottle)
        self.beer_bottle.is_active = True
        self.beer_bottle.save()
        self.beer.is_active = False
        self.beer.save()
        with self.assertRaises(ValidationError):
            self.add(sale, self.beer_bottle)

    def test_product_from_another_pub_rejected(self):
        cat = Category.objects.create(pub=self.other_pub, name='X')
        foreign = Product.objects.create(
            pub=self.other_pub, category=cat, name='Foreign',
            stock_unit=self.bottle, track_inventory=True,
        )
        foreign_unit = ProductUnit.objects.create(
            product=foreign, unit=self.bottle,
            conversion_factor=Decimal('1'),
            current_price=Decimal('1'), is_sellable=True,
        )
        with self.assertRaises(ValidationError):
            self.add(self.new_sale(), foreign_unit)

    def test_non_members_cannot_add_items(self):
        sale = self.new_sale()
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.add(sale, user=user)

    def test_cannot_add_to_a_completed_bill(self):
        sale = self.new_sale()
        self.add(sale)
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        with self.assertRaises(ValidationError):
            self.add(sale)

    def test_adding_items_never_changes_stock(self):
        self.add(self.new_sale(), qty='5')
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assertFalse(StockMovement.objects.exists())


class RemoveItemTests(SalesTestBase):

    def test_employee_can_fix_a_mistake_before_payment(self):
        sale = self.new_sale()
        keep = self.add(sale, qty='2')
        mistake = self.add(sale, qty='5')
        remove_sale_item(item_id=mistake.pk, user=self.employee)
        self.assertEqual(list(sale.items.all()), [keep])
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('2000.00'))

    def test_removal_is_audited(self):
        sale = self.new_sale()
        item = self.add(sale, qty='5')
        remove_sale_item(item_id=item.pk, user=self.employee)
        event = AuditEvent.objects.get(action='sale_item.removed')
        self.assertEqual(event.actor, self.employee)
        self.assertEqual(event.object_id, str(sale.pk))
        self.assertEqual(event.before['removed_item']['product'], 'Test Beer')
        self.assertEqual(Decimal(event.before['removed_item']['quantity']), 5)

    def test_cannot_remove_after_completion(self):
        sale = self.new_sale()
        item = self.add(sale)
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        with self.assertRaises(ValidationError):
            remove_sale_item(item_id=item.pk, user=self.employee)
        self.assertEqual(sale.items.count(), 1)
        self.assertFalse(AuditEvent.objects.exists())

    def test_non_members_cannot_remove_and_unknown_item_rejected(self):
        sale = self.new_sale()
        item = self.add(sale)
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    remove_sale_item(item_id=item.pk, user=user)
        with self.assertRaises(ValidationError):
            remove_sale_item(item_id=uuid4(), user=self.employee)
        self.assertEqual(sale.items.count(), 1)


class CompleteSaleTests(SalesTestBase):

    def test_till_roles_can_complete_and_stock_is_reduced(self):
        for user in (self.cashier, self.manager, self.owner):
            sale = self.new_sale(user)
            self.add(sale, qty='2')
            self.pay(sale)
            complete_sale(sale_id=sale.pk, user=user)
            sale.refresh_from_db()
            self.assertEqual(sale.status, Sale.Status.COMPLETED)
            self.assertEqual(sale.completed_by, user)
            self.assertIsNotNone(sale.completed_at)
        self.assertEqual(self.stock(), Decimal('14.000'))
        self.assertEqual(
            StockMovement.objects.filter(
                movement_type='SALE').count(), 3,
        )
        self.assert_ledger_matches()

    def test_crate_sale_removes_24_bottles_and_records_cost(self):
        self.balance.quantity = Decimal('30.000')
        self.balance.save()
        sale = self.new_sale()
        self.add(sale, self.beer_crate, qty='1')
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(self.stock(), Decimal('6.000'))
        movement = StockMovement.objects.get()
        self.assertEqual(movement.quantity_delta, Decimal('-24.000'))
        self.assertEqual(movement.unit_cost, Decimal('500.00'))
        self.assertEqual(movement.reference, f'Vente #{sale.number}')
        self.assertEqual(movement.created_by, self.cashier)

    def test_insufficient_stock_changes_nothing(self):
        sale = self.new_sale()
        self.add(sale, qty='5')
        self.add(sale, self.snack_unit, qty='1')
        self.add(sale, self.beer_crate, qty='1')  # 24 > 20 available
        self.pay(sale)
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.cashier)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.OPEN)
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assertFalse(StockMovement.objects.exists())

    def test_several_lines_of_one_product_are_checked_together(self):
        sale = self.new_sale()
        self.add(sale, qty='12')
        self.add(sale, qty='12')  # 24 total, only 20 in stock
        self.pay(sale)
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(self.stock(), Decimal('20.000'))

    def test_exactly_all_remaining_stock_can_be_sold(self):
        sale = self.new_sale()
        self.add(sale, qty='20')
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(self.stock(), Decimal('0.000'))

    def test_product_without_balance_cannot_be_sold(self):
        self.balance.delete()
        sale = self.new_sale()
        self.add(sale)
        self.pay(sale)
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.cashier)

    def test_untracked_product_creates_no_stock_movement(self):
        sale = self.new_sale()
        self.add(sale, self.snack_unit, qty='4')
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertFalse(StockMovement.objects.exists())
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('2000.00'))

    def test_empty_bill_cannot_be_completed(self):
        sale = self.new_sale()
        self.pay(sale)
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.cashier)

    def test_cannot_complete_twice_and_stock_moves_once(self):
        sale = self.new_sale()
        self.add(sale, qty='3')
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        self.pay(sale)
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.manager)
        self.assertEqual(self.stock(), Decimal('17.000'))
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_non_members_cannot_complete(self):
        sale = self.new_sale()
        self.add(sale)
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                self.pay(sale)
                with self.assertRaises(ValidationError):
                    complete_sale(sale_id=sale.pk, user=user)
        self.assertEqual(self.stock(), Decimal('20.000'))

    def test_unknown_sale_rejected(self):
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=uuid4(), user=self.owner)


class VoidSaleTests(SalesTestBase):

    def completed_sale(self, qty='4'):
        sale = self.new_sale()
        self.add(sale, qty=qty)
        self.pay(sale)
        return complete_sale(sale_id=sale.pk, user=self.cashier)

    def test_manager_and_owner_can_void_and_stock_returns(self):
        for user in (self.manager, self.owner):
            with self.subTest(user=user.username):
                before = self.stock()
                sale = self.completed_sale('4')
                self.assertEqual(self.stock(), before - 4)
                void_sale(sale_id=sale.pk, user=user, reason='Wrong order')
                sale.refresh_from_db()
                self.assertEqual(sale.status, Sale.Status.VOIDED)
                self.assertEqual(sale.voided_by, user)
                self.assertEqual(sale.void_reason, 'Wrong order')
                self.assertEqual(self.stock(), before)
        self.assert_ledger_matches()

    def test_employee_cannot_void_a_completed_sale(self):
        sale = self.completed_sale()
        with self.assertRaises(ValidationError):
            void_sale(sale_id=sale.pk, user=self.employee, reason='x')
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.COMPLETED)
        self.assertEqual(self.stock(), Decimal('16.000'))

    def test_outsiders_and_other_pub_owner_cannot_void(self):
        sale = self.completed_sale()
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    void_sale(sale_id=sale.pk, user=user, reason='x')

    def test_reason_is_required(self):
        sale = self.completed_sale()
        for reason in ('', '   ', None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    void_sale(
                        sale_id=sale.pk, user=self.manager, reason=reason,
                    )
        self.assertEqual(self.stock(), Decimal('16.000'))

    def test_void_is_audited_with_reason(self):
        sale = self.completed_sale()
        void_sale(sale_id=sale.pk, user=self.manager, reason='Customer left')
        event = AuditEvent.objects.get(action='sale.voided')
        self.assertEqual(event.actor, self.manager)
        self.assertEqual(event.reason, 'Customer left')
        self.assertEqual(event.object_id, str(sale.pk))
        self.assertEqual(event.before['status'], 'COMPLETED')
        self.assertEqual(event.after['status'], 'VOIDED')

    def test_only_completed_sales_can_be_voided_and_only_once(self):
        open_sale_ = self.new_sale()
        self.add(open_sale_)
        with self.assertRaises(ValidationError):
            void_sale(sale_id=open_sale_.pk, user=self.manager, reason='x')

        sale = self.completed_sale()
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        with self.assertRaises(ValidationError):
            void_sale(sale_id=sale.pk, user=self.owner, reason='again')
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assertEqual(AuditEvent.objects.filter(
            action='sale.voided').count(), 1)

    def test_void_restores_cost_from_original_sale(self):
        sale = self.completed_sale('2')
        # Cost changes after the sale; the reversal must use the old cost.
        self.balance.refresh_from_db()
        self.balance.average_unit_cost = Decimal('900.00')
        self.balance.save()
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        reversal = StockMovement.objects.get(movement_type='SALE_REVERSAL')
        self.assertEqual(reversal.unit_cost, Decimal('500.00'))
        self.assertEqual(reversal.quantity_delta, Decimal('2.000'))

    def test_void_of_untracked_sale_creates_no_movement(self):
        sale = self.new_sale()
        self.add(sale, self.snack_unit, qty='2')
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        self.assertFalse(StockMovement.objects.exists())

    def test_void_still_works_if_product_tracking_was_switched_off(self):
        sale = self.completed_sale('4')
        self.beer.track_inventory = False
        self.beer.save()
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assert_ledger_matches()

    def test_completed_sale_keeps_its_original_snapshot_after_void(self):
        sale = self.completed_sale('2')
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('2000.00'))
        self.assertEqual(sale.items.get().unit_price, Decimal('1000.00'))


class SaleConstraintTests(SalesTestBase):
    """The database must hold even if the services have a bug."""

    def test_database_rejects_bad_item_values(self):
        sale = self.new_sale()
        good = dict(
            sale=sale, product_unit=self.beer_bottle,
            product_name='x', unit_name='x', unit_price=Decimal('1'),
            conversion_factor=Decimal('1'), quantity=Decimal('1'),
            stock_quantity=Decimal('1'), line_total=Decimal('1'),
        )
        for field, value in (
            ('quantity', Decimal('0')),
            ('stock_quantity', Decimal('0')),
            ('unit_price', Decimal('-1')),
            ('line_total', Decimal('-1')),
        ):
            with self.subTest(field=field):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        SaleItem.objects.create(**{**good, field: value})

    def test_database_rejects_inconsistent_sale_status(self):
        sale = self.new_sale()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():  # completed without a timestamp
                Sale.objects.filter(pk=sale.pk).update(status='COMPLETED')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():  # voided without a reason
                Sale.objects.filter(pk=sale.pk).update(
                    status='VOIDED',
                    completed_at='2026-01-01T00:00:00Z',
                    voided_at='2026-01-01T00:00:00Z',
                )

    def test_database_rejects_duplicate_bill_number(self):
        sale = self.new_sale()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Sale.objects.create(
                    pub=self.pub, number=sale.number, opened_by=self.owner,
                )

    def test_negative_stock_is_still_impossible_through_sales(self):
        # Even if the service check were bypassed, the balance constraint
        # from Stage 8 stops stock going below zero.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StockBalance.objects.filter(pk=self.balance.pk).update(
                    quantity=Decimal('-1'),
                )
