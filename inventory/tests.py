from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, TransactionTestCase

from accounts.models import PubMembership
from catalog.models import Category, Product, ProductUnit, Unit
from core.audit import record_audit_event
from core.models import AppendOnlyError, AuditEvent, Pub

from inventory.models import (
    Delivery,
    DeliveryItem,
    StockAdjustment,
    StockCount,
    Supplier,
    StockBalance,
    StockIncident,
    StockMovement,
)

from inventory.services import (
    receive_delivery,
    create_stock_count,
    record_counted_quantity,
    submit_stock_count,
    approve_stock_count,
    return_stock_count,
    report_stock_incident,
    create_adjustment_from_incident,
    submit_stock_adjustment,
    approve_stock_adjustment,
    cancel_stock_adjustment,
    return_stock_adjustment,
)

User = get_user_model()

class StockAdjustmentWorkflowTests(TestCase):
    """
    Tests the incident-to-adjustment workflow and its
    permissions, approval rules and stock safeguards.
    """

    def setUp(self):
        # Create the pub.
        self.pub = Pub.objects.create(
            name='Test Pub',
            currency='XAF',
            timezone='Africa/Douala',
        )

        # Create users.
        self.owner = User.objects.create_user(
            username='test_owner',
            password='test-password',
        )

        self.manager = User.objects.create_user(
            username='test_manager',
            password='test-password',
        )

        self.employee = User.objects.create_user(
            username='test_employee',
            password='test-password',
        )

        self.outsider = User.objects.create_user(
            username='test_outsider',
            password='test-password',
        )

        # Assign pub roles.
        self.owner_membership = PubMembership.objects.create(
            pub=self.pub,
            user=self.owner,
            role=PubMembership.Role.OWNER,
            is_active=True,
        )

        self.manager_membership = PubMembership.objects.create(
            pub=self.pub,
            user=self.manager,
            role=PubMembership.Role.MANAGER,
            is_active=True,
        )

        self.employee_membership = PubMembership.objects.create(
            pub=self.pub,
            user=self.employee,
            role=PubMembership.Role.EMPLOYEE,
            is_active=True,
        )

        # Create a category and stock unit.
        self.category = Category.objects.create(
            pub=self.pub,
            name='Test Beverages',
        )

        self.unit = Unit.objects.create(
            code='TEST_BOTTLE',
            name_en='Test Bottle',
            name_fr='Bouteille test',
            symbol='btl',
            allows_decimal=False,
        )

        # Create an inventory-tracked product.
        self.product = Product.objects.create(
            pub=self.pub,
            category=self.category,
            name='Test Beer',
            stock_unit=self.unit,
            track_inventory=True,
            is_active=True,
        )

        # Give the product an initial stock balance.
        self.balance = StockBalance.objects.create(
            pub=self.pub,
            product=self.product,
            quantity=Decimal('10.000'),
            average_unit_cost=Decimal('500.00'),
        )

    def report_incident(self, user=None, quantity='2'):
        """Create a stock incident using the real service."""

        return report_stock_incident(
            pub_id=self.pub.pk,
            product_id=self.product.pk,
            incident_type=StockIncident.IncidentType.BREAKAGE,
            quantity=quantity,
            description='Test stock breakage',
            user=user or self.employee,
        )

    def create_manager_adjustment(self, quantity='2'):
        """Create an incident and convert it into an adjustment."""

        incident = self.report_incident(quantity=quantity)

        adjustment = create_adjustment_from_incident(
            incident_id=incident.pk,
            user=self.manager,
            reference='TEST-ADJUSTMENT',
        )

        return incident, adjustment

    def test_employee_can_report_stock_incident(self):
        initial_balance = self.balance.quantity
        initial_movements = StockMovement.objects.count()

        incident = self.report_incident(user=self.employee)

        self.assertEqual(
            incident.reported_by,
            self.employee,
        )

        self.assertEqual(
            incident.status,
            StockIncident.Status.OPEN,
        )

        self.balance.refresh_from_db()

        self.assertEqual(
            self.balance.quantity,
            initial_balance,
        )

        self.assertEqual(
            StockMovement.objects.count(),
            initial_movements,
        )

    def test_non_member_cannot_report_incident(self):
        with self.assertRaises(ValidationError):
            self.report_incident(user=self.outsider)

        self.assertEqual(
            StockIncident.objects.count(),
            0,
        )

    def test_employee_cannot_create_adjustment(self):
        incident = self.report_incident()

        with self.assertRaises(ValidationError):
            create_adjustment_from_incident(
                incident_id=incident.pk,
                user=self.employee,
            )

        incident.refresh_from_db()

        self.assertEqual(
            incident.status,
            StockIncident.Status.OPEN,
        )

        self.assertEqual(
            StockAdjustment.objects.count(),
            0,
        )

    def test_manager_can_create_adjustment_from_incident(self):
        incident = self.report_incident()

        adjustment = create_adjustment_from_incident(
            incident_id=incident.pk,
            user=self.manager,
            reference='TEST-001',
        )

        incident.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.DRAFT,
        )

        self.assertEqual(
            adjustment.created_by,
            self.manager,
        )

        self.assertEqual(
            incident.status,
            StockIncident.Status.CONVERTED,
        )

        item = adjustment.items.get()

        self.assertEqual(item.product, self.product)
        self.assertEqual(item.quantity, Decimal('2'))

    def test_employee_cannot_submit_adjustment(self):
        incident, adjustment = self.create_manager_adjustment()

        with self.assertRaises(ValidationError):
            submit_stock_adjustment(
                adjustment_id=adjustment.pk,
                user=self.employee,
            )

        adjustment.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.DRAFT,
        )

    def test_duplicate_submission_is_rejected(self):
        incident, adjustment = self.create_manager_adjustment()

        submit_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.manager,
        )

        with self.assertRaises(ValidationError):
            submit_stock_adjustment(
                adjustment_id=adjustment.pk,
                user=self.manager,
            )

        adjustment.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.SUBMITTED,
        )

    def test_only_owner_can_approve_adjustment(self):
        incident, adjustment = self.create_manager_adjustment()

        submit_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.manager,
        )

        with self.assertRaises(ValidationError):
            approve_stock_adjustment(
                adjustment_id=adjustment.pk,
                user=self.manager,
            )

        adjustment.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.SUBMITTED,
        )

        # The owner is a different user from the creator
        # and submitter, so approval should succeed.
        approved = approve_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.owner,
        )

        self.assertEqual(
            approved.status,
            StockAdjustment.Status.APPROVED,
        )

        self.balance.refresh_from_db()

        self.assertEqual(
            self.balance.quantity,
            Decimal('8.000'),
        )

        self.assertEqual(
            StockMovement.objects.count(),
            1,
        )

    def test_insufficient_stock_prevents_approval(self):
        incident, adjustment = self.create_manager_adjustment(
            quantity='12',
        )

        submit_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.manager,
        )

        initial_movement_count = StockMovement.objects.count()

        with self.assertRaises(ValidationError):
            approve_stock_adjustment(
                adjustment_id=adjustment.pk,
                user=self.owner,
            )

        adjustment.refresh_from_db()
        self.balance.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.SUBMITTED,
        )

        self.assertEqual(
            self.balance.quantity,
            Decimal('10.000'),
        )

        self.assertEqual(
            StockMovement.objects.count(),
            initial_movement_count,
        )

    def test_submitted_adjustment_cannot_be_cancelled(self):
        incident, adjustment = self.create_manager_adjustment()

        submit_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.manager,
        )

        with self.assertRaises(ValidationError):
            cancel_stock_adjustment(
                adjustment_id=adjustment.pk,
                user=self.owner,
                reason='Testing cancellation restriction',
            )

        adjustment.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.SUBMITTED,
        )

    def test_cancelling_draft_reopens_incident_without_changing_stock(self):
        incident, adjustment = self.create_manager_adjustment()

        initial_balance = self.balance.quantity
        initial_movement_count = StockMovement.objects.count()

        cancelled = cancel_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.owner,
            reason='Temporary test cancellation',
        )

        incident.refresh_from_db()
        self.balance.refresh_from_db()

        self.assertEqual(
            cancelled.status,
            StockAdjustment.Status.CANCELLED,
        )

        self.assertEqual(
            cancelled.cancelled_by,
            self.owner,
        )

        self.assertTrue(cancelled.cancelled_at)

        self.assertEqual(
            cancelled.cancellation_reason,
            'Temporary test cancellation',
        )

        self.assertEqual(
            incident.status,
            StockIncident.Status.OPEN,
        )

        self.assertIn(
            'Incident reopened.',
            incident.resolution_notes,
        )

        self.assertEqual(
            self.balance.quantity,
            initial_balance,
        )

        self.assertEqual(
            StockMovement.objects.count(),
            initial_movement_count,
        )

    def test_approved_adjustment_cannot_be_cancelled(self):
        incident, adjustment = self.create_manager_adjustment()

        submit_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.manager,
        )

        approve_stock_adjustment(
            adjustment_id=adjustment.pk,
            user=self.owner,
        )

        with self.assertRaises(ValidationError):
            cancel_stock_adjustment(
                adjustment_id=adjustment.pk,
                user=self.owner,
                reason='Attempt to cancel approved adjustment',
            )

        adjustment.refresh_from_db()

        self.assertEqual(
            adjustment.status,
            StockAdjustment.Status.APPROVED,
        )

        self.balance.refresh_from_db()

        self.assertEqual(
            self.balance.quantity,
            Decimal('8.000'),
        )

    def test_return_nonexistent_adjustment_raises_validation_error(self):
        nonexistent_id = uuid4()

        with self.assertRaisesMessage(
                ValidationError,
                "Stock adjustment not found."
        ):
            return_stock_adjustment(
                adjustment_id=nonexistent_id,
                user=self.owner,
                reason="Test return reason.",
            )


class InventoryTestBase(TestCase):
    """Shared pub, users, product and starting balance."""

    def setUp(self):
        self.pub = Pub.objects.create(
            name='Test Pub', currency='XAF', timezone='Africa/Douala',
        )
        self.other_pub = Pub.objects.create(
            name='Other Pub', currency='XAF', timezone='Africa/Douala',
        )

        def make(username, role=None, pub=None):
            user = User.objects.create_user(
                username=username, password='test-password',
            )
            if role:
                PubMembership.objects.create(
                    pub=pub or self.pub, user=user,
                    role=role, is_active=True,
                )
            return user

        self.owner = make('owner', PubMembership.Role.OWNER)
        self.manager = make('manager', PubMembership.Role.MANAGER)
        self.employee = make('employee', PubMembership.Role.EMPLOYEE)
        self.outsider = make('outsider')
        self.other_owner = make(
            'other_owner', PubMembership.Role.OWNER, self.other_pub,
        )
        self.inactive_manager = make('inactive_manager')
        PubMembership.objects.create(
            pub=self.pub, user=self.inactive_manager,
            role=PubMembership.Role.MANAGER, is_active=False,
        )

        category = Category.objects.create(pub=self.pub, name='Beverages')
        self.bottle = Unit.objects.create(
            code='T_BTL', name_en='Bottle', name_fr='Bouteille',
            symbol='btl', allows_decimal=False,
        )
        self.crate = Unit.objects.create(
            code='T_CRATE', name_en='Crate', name_fr='Caisse',
            symbol='cr', allows_decimal=False,
        )
        self.product = Product.objects.create(
            pub=self.pub, category=category, name='Test Beer',
            stock_unit=self.bottle, track_inventory=True, is_active=True,
        )
        self.crate_unit = ProductUnit.objects.create(
            product=self.product, unit=self.crate,
            conversion_factor=Decimal('24'),
            is_purchasable=True, is_sellable=False,
        )
        self.balance = StockBalance.objects.create(
            pub=self.pub, product=self.product,
            quantity=Decimal('10.000'),
            average_unit_cost=Decimal('500.00'),
        )

    def assert_balance_matches_ledger(self, opening=Decimal('10.000')):
        """StockBalance must equal opening stock plus all movements."""
        from django.db.models import Sum
        self.balance.refresh_from_db()
        total = (
            StockMovement.objects
            .filter(pub=self.pub, product=self.product)
            .aggregate(t=Sum('quantity_delta'))['t']
            or Decimal('0')
        )
        self.assertEqual(self.balance.quantity, opening + total)


class DeliveryReceivingTests(InventoryTestBase):

    def make_delivery(self, quantity='2', unit_cost='12000.00'):
        supplier = Supplier.objects.create(pub=self.pub, name='Brasseries')
        delivery = Delivery.objects.create(
            pub=self.pub, supplier=supplier, reference='BL-001',
            created_by=self.manager,
        )
        DeliveryItem.objects.create(
            delivery=delivery, product_unit=self.crate_unit,
            quantity=Decimal(quantity), unit_cost=Decimal(unit_cost),
        )
        return delivery

    def test_manager_receives_delivery_and_converts_units(self):
        delivery = self.make_delivery()  # 2 crates x 24 = 48 bottles

        receive_delivery(delivery_id=delivery.pk, user=self.manager)

        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.Status.RECEIVED)
        self.assertEqual(delivery.received_by, self.manager)
        self.assertIsNotNone(delivery.received_at)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('58.000'))
        self.assert_balance_matches_ledger()

    def test_weighted_average_cost_is_per_base_unit(self):
        # 12000 per crate / 24 = 500 per bottle; same as existing cost.
        delivery = self.make_delivery(unit_cost='12000.00')
        receive_delivery(delivery_id=delivery.pk, user=self.owner)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.average_unit_cost, Decimal('500.00'))

    def test_weighted_average_cost_blends_old_and_new(self):
        # New stock: 48 bottles at 600 each (14400 / crate).
        delivery = self.make_delivery(unit_cost='14400.00')
        receive_delivery(delivery_id=delivery.pk, user=self.owner)
        self.balance.refresh_from_db()
        # (10*500 + 48*600) / 58 = 582.7586... -> 582.76
        self.assertEqual(self.balance.average_unit_cost, Decimal('582.76'))

    def test_duplicate_receipt_is_rejected_and_stock_unchanged(self):
        delivery = self.make_delivery()
        receive_delivery(delivery_id=delivery.pk, user=self.manager)

        with self.assertRaises(ValidationError):
            receive_delivery(delivery_id=delivery.pk, user=self.manager)

        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('58.000'))
        self.assertEqual(
            StockMovement.objects.filter(delivery=delivery).count(), 1,
        )

    def test_employee_cannot_receive_delivery(self):
        delivery = self.make_delivery()
        with self.assertRaises(ValidationError):
            receive_delivery(delivery_id=delivery.pk, user=self.employee)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.Status.DRAFT)

    def test_outsider_other_pub_owner_and_inactive_member_rejected(self):
        delivery = self.make_delivery()
        for user in (
            self.outsider, self.other_owner, self.inactive_manager,
        ):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    receive_delivery(delivery_id=delivery.pk, user=user)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))

    def test_empty_delivery_cannot_be_received(self):
        supplier = Supplier.objects.create(pub=self.pub, name='S')
        delivery = Delivery.objects.create(
            pub=self.pub, supplier=supplier, created_by=self.manager,
        )
        with self.assertRaises(ValidationError):
            receive_delivery(delivery_id=delivery.pk, user=self.manager)

    def test_first_receipt_creates_balance(self):
        self.balance.delete()
        delivery = self.make_delivery()
        receive_delivery(delivery_id=delivery.pk, user=self.manager)
        balance = StockBalance.objects.get(pub=self.pub, product=self.product)
        self.assertEqual(balance.quantity, Decimal('48.000'))
        self.assertEqual(balance.average_unit_cost, Decimal('500.00'))


class StockCountWorkflowTests(InventoryTestBase):

    def count_everything(self, stock_count, quantity):
        for item in stock_count.items.all():
            record_counted_quantity(
                stock_count_id=stock_count.pk, item_id=item.pk,
                quantity=quantity, user=self.employee,
            )

    def submitted_count(self, counted='8'):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        self.count_everything(sc, counted)
        return submit_stock_count(stock_count_id=sc.pk, user=self.manager)

    # --- creation ---------------------------------------------------

    def test_manager_creates_count_with_snapshot_and_no_stock_change(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        item = sc.items.get(product=self.product)
        self.assertEqual(item.expected_quantity, Decimal('10.000'))
        self.assertIsNone(item.counted_quantity)
        self.assertEqual(sc.status, StockCount.Status.DRAFT)
        self.assertFalse(StockMovement.objects.exists())

    def test_employee_outsider_inactive_cannot_create_count(self):
        for user in (self.employee, self.outsider, self.inactive_manager,
                     self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    create_stock_count(pub_id=self.pub.pk, user=user)
        self.assertFalse(StockCount.objects.exists())

    # --- counting ---------------------------------------------------

    def test_employee_can_record_counted_quantity(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        item = sc.items.get()
        record_counted_quantity(
            stock_count_id=sc.pk, item_id=item.pk,
            quantity='7', user=self.employee,
        )
        item.refresh_from_db()
        self.assertEqual(item.counted_quantity, Decimal('7'))
        self.assertEqual(item.counted_by, self.employee)
        self.assertIsNotNone(item.counted_at)

    def test_outsider_and_other_pub_member_cannot_record_quantity(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        item = sc.items.get()
        for user in (self.outsider, self.other_owner,
                     self.inactive_manager):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    record_counted_quantity(
                        stock_count_id=sc.pk, item_id=item.pk,
                        quantity='7', user=user,
                    )

    def test_invalid_counted_quantities_rejected(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        item = sc.items.get()
        for bad in ('-1', 'abc', 'NaN', 'Infinity', '1.2345'):
            with self.subTest(quantity=bad):
                with self.assertRaises(ValidationError):
                    record_counted_quantity(
                        stock_count_id=sc.pk, item_id=item.pk,
                        quantity=bad, user=self.manager,
                    )

    def test_cannot_edit_submitted_count(self):
        sc = self.submitted_count()
        item = sc.items.get()
        with self.assertRaises(ValidationError):
            record_counted_quantity(
                stock_count_id=sc.pk, item_id=item.pk,
                quantity='1', user=self.manager,
            )

    # --- submission -------------------------------------------------

    def test_cannot_submit_with_uncounted_items(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            submit_stock_count(stock_count_id=sc.pk, user=self.manager)

    def test_employee_cannot_submit(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        self.count_everything(sc, '8')
        with self.assertRaises(ValidationError):
            submit_stock_count(stock_count_id=sc.pk, user=self.employee)
        sc.refresh_from_db()
        self.assertEqual(sc.status, StockCount.Status.DRAFT)

    def test_submission_records_submitter_and_does_not_change_stock(self):
        sc = self.submitted_count()
        self.assertEqual(sc.status, StockCount.Status.SUBMITTED)
        self.assertEqual(sc.submitted_by, self.manager)
        self.assertIsNotNone(sc.submitted_at)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))

    def test_cannot_submit_twice(self):
        sc = self.submitted_count()
        with self.assertRaises(ValidationError):
            submit_stock_count(stock_count_id=sc.pk, user=self.manager)

    # --- approval ---------------------------------------------------

    def test_owner_approval_adjusts_stock_and_records_review(self):
        sc = self.submitted_count(counted='8')

        approve_stock_count(stock_count_id=sc.pk, user=self.owner)

        sc.refresh_from_db()
        self.assertEqual(sc.status, StockCount.Status.APPROVED)
        self.assertEqual(sc.approved_by, self.owner)
        self.assertEqual(sc.reviewed_by, self.owner)
        self.assertIsNotNone(sc.reviewed_at)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('8.000'))
        movement = StockMovement.objects.get(product=self.product)
        self.assertEqual(
            movement.movement_type, StockMovement.MovementType.STOCK_ADJUSTMENT,
        )
        self.assertEqual(movement.quantity_delta, Decimal('-2.000'))
        self.assert_balance_matches_ledger()

    def test_matching_count_creates_no_movement(self):
        sc = self.submitted_count(counted='10')
        approve_stock_count(stock_count_id=sc.pk, user=self.owner)
        self.assertFalse(StockMovement.objects.exists())

    def test_positive_variance_increases_stock(self):
        sc = self.submitted_count(counted='13')
        approve_stock_count(stock_count_id=sc.pk, user=self.owner)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('13.000'))
        self.assert_balance_matches_ledger()

    def test_manager_and_employee_cannot_approve(self):
        sc = self.submitted_count()
        # Manager submitted, so also confirm a different manager fails.
        for user in (self.manager, self.employee, self.outsider,
                     self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    approve_stock_count(stock_count_id=sc.pk, user=user)
        sc.refresh_from_db()
        self.assertEqual(sc.status, StockCount.Status.SUBMITTED)
        self.assertFalse(StockMovement.objects.exists())

    def test_owner_cannot_approve_own_submission(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.owner)
        self.count_everything(sc, '8')
        submit_stock_count(stock_count_id=sc.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            approve_stock_count(stock_count_id=sc.pk, user=self.owner)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))

    def test_cannot_approve_draft_or_twice(self):
        draft = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            approve_stock_count(stock_count_id=draft.pk, user=self.owner)

        sc = self.submitted_count(counted='8')
        approve_stock_count(stock_count_id=sc.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            approve_stock_count(stock_count_id=sc.pk, user=self.owner)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('8.000'))
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_stale_snapshot_blocks_approval(self):
        sc = self.submitted_count(counted='8')
        # Stock changes after the count was prepared.
        self.balance.quantity = Decimal('12.000')
        self.balance.save()

        with self.assertRaises(ValidationError):
            approve_stock_count(stock_count_id=sc.pk, user=self.owner)

        sc.refresh_from_db()
        self.assertEqual(sc.status, StockCount.Status.SUBMITTED)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('12.000'))
        self.assertFalse(StockMovement.objects.exists())

    # --- return -----------------------------------------------------

    def test_owner_returns_with_reason_and_manager_can_resubmit(self):
        sc = self.submitted_count()
        return_stock_count(
            stock_count_id=sc.pk, user=self.owner, reason='Recount shelf 2',
        )
        sc.refresh_from_db()
        self.assertEqual(sc.status, StockCount.Status.RETURNED)
        self.assertEqual(sc.review_notes, 'Recount shelf 2')
        self.assertEqual(sc.reviewed_by, self.owner)
        self.assertIsNotNone(sc.reviewed_at)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))

        item = sc.items.get()
        record_counted_quantity(
            stock_count_id=sc.pk, item_id=item.pk,
            quantity='9', user=self.employee,
        )
        submit_stock_count(stock_count_id=sc.pk, user=self.manager)
        sc.refresh_from_db()
        self.assertEqual(sc.status, StockCount.Status.SUBMITTED)
        self.assertIsNone(sc.reviewed_by)
        self.assertEqual(sc.review_notes, '')

    def test_return_requires_reason(self):
        sc = self.submitted_count()
        for reason in ('', '   ', None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    return_stock_count(
                        stock_count_id=sc.pk, user=self.owner, reason=reason,
                    )

    def test_non_owner_cannot_return(self):
        sc = self.submitted_count()
        for user in (self.manager, self.employee, self.outsider,
                     self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    return_stock_count(
                        stock_count_id=sc.pk, user=user, reason='x',
                    )

    def test_cannot_return_non_submitted_count(self):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            return_stock_count(
                stock_count_id=sc.pk, user=self.owner, reason='x',
            )

    def test_nonexistent_count_raises_validation_error(self):
        for fn, kwargs in (
            (submit_stock_count, {}),
            (approve_stock_count, {}),
            (return_stock_count, {'reason': 'x'}),
        ):
            with self.subTest(fn=fn.__name__):
                with self.assertRaises(ValidationError):
                    fn(stock_count_id=uuid4(), user=self.owner, **kwargs)


class StockIncidentValidationTests(InventoryTestBase):

    def report(self, **overrides):
        data = dict(
            pub_id=self.pub.pk, product_id=self.product.pk,
            incident_type=StockIncident.IncidentType.BREAKAGE,
            quantity='2', description='Dropped crate', user=self.employee,
        )
        data.update(overrides)
        return report_stock_incident(**data)

    def test_invalid_input_is_rejected(self):
        cases = {
            'bad type': {'incident_type': 'NOT_A_TYPE'},
            'zero qty': {'quantity': '0'},
            'negative qty': {'quantity': '-1'},
            'nan qty': {'quantity': 'NaN'},
            'too many decimals': {'quantity': '1.2345'},
            'non numeric': {'quantity': 'two'},
            'empty description': {'description': ''},
            'blank description': {'description': '   '},
            'unknown product': {'product_id': uuid4()},
        }
        for label, overrides in cases.items():
            with self.subTest(label):
                with self.assertRaises(ValidationError):
                    self.report(**overrides)
        self.assertFalse(StockIncident.objects.exists())

    def test_inactive_or_untracked_product_rejected(self):
        self.product.is_active = False
        self.product.save()
        with self.assertRaises(ValidationError):
            self.report()
        self.product.is_active = True
        self.product.track_inventory = False
        self.product.save()
        with self.assertRaises(ValidationError):
            self.report()

    def test_product_from_another_pub_rejected(self):
        category = Category.objects.create(pub=self.other_pub, name='Other')
        foreign = Product.objects.create(
            pub=self.other_pub, category=category, name='Foreign Beer',
            stock_unit=self.bottle, track_inventory=True, is_active=True,
        )
        with self.assertRaises(ValidationError):
            self.report(product_id=foreign.pk)

    def test_inactive_member_and_other_pub_member_cannot_report(self):
        for user in (self.inactive_manager, self.other_owner,
                     self.outsider):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.report(user=user)


class AdjustmentCrossPubAndLedgerTests(InventoryTestBase):

    def adjustment(self, quantity='3'):
        incident = report_stock_incident(
            pub_id=self.pub.pk, product_id=self.product.pk,
            incident_type=StockIncident.IncidentType.BREAKAGE,
            quantity=quantity, description='Breakage', user=self.employee,
        )
        adj = create_adjustment_from_incident(
            incident_id=incident.pk, user=self.manager, reference='T',
        )
        return incident, adj

    def test_other_pub_owner_cannot_touch_adjustment(self):
        incident, adj = self.adjustment()
        with self.assertRaises(ValidationError):
            create_adjustment_from_incident(
                incident_id=incident.pk, user=self.other_owner,
            )
        submit_stock_adjustment(adjustment_id=adj.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            approve_stock_adjustment(
                adjustment_id=adj.pk, user=self.other_owner,
            )
        with self.assertRaises(ValidationError):
            return_stock_adjustment(
                adjustment_id=adj.pk, user=self.other_owner, reason='x',
            )
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))
        self.assertFalse(StockMovement.objects.exists())

    def test_approval_reduces_stock_once_and_matches_ledger(self):
        _, adj = self.adjustment(quantity='3')
        submit_stock_adjustment(adjustment_id=adj.pk, user=self.manager)
        approve_stock_adjustment(adjustment_id=adj.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            approve_stock_adjustment(adjustment_id=adj.pk, user=self.owner)

        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('7.000'))
        self.assertEqual(StockMovement.objects.count(), 1)
        self.assert_balance_matches_ledger()

    def test_stock_never_goes_negative_via_any_workflow(self):
        # Incident larger than available stock cannot be approved.
        _, adj = self.adjustment(quantity='11')
        submit_stock_adjustment(adjustment_id=adj.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            approve_stock_adjustment(adjustment_id=adj.pk, user=self.owner)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))
        self.assertFalse(StockMovement.objects.exists())

    def test_delivery_then_count_then_adjustment_keep_ledger_consistent(self):
        supplier = Supplier.objects.create(pub=self.pub, name='S')
        delivery = Delivery.objects.create(
            pub=self.pub, supplier=supplier, created_by=self.manager,
        )
        DeliveryItem.objects.create(
            delivery=delivery, product_unit=self.crate_unit,
            quantity=Decimal('1'), unit_cost=Decimal('12000'),
        )
        receive_delivery(delivery_id=delivery.pk, user=self.manager)  # +24

        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        item = sc.items.get()
        record_counted_quantity(
            stock_count_id=sc.pk, item_id=item.pk,
            quantity='30', user=self.employee,
        )
        submit_stock_count(stock_count_id=sc.pk, user=self.manager)
        approve_stock_count(stock_count_id=sc.pk, user=self.owner)  # -4

        _, adj = self.adjustment(quantity='5')
        submit_stock_adjustment(adjustment_id=adj.pk, user=self.manager)
        approve_stock_adjustment(adjustment_id=adj.pk, user=self.owner)  # -5

        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('25.000'))
        self.assertEqual(StockMovement.objects.count(), 3)
        self.assert_balance_matches_ledger()


class StockBalanceConstraintTests(InventoryTestBase):
    """The database itself must refuse negative stock."""

    def test_database_rejects_negative_balance_on_save(self):
        self.balance.quantity = Decimal('-0.001')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.balance.save()
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('10.000'))

    def test_database_rejects_negative_balance_on_bulk_update(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StockBalance.objects.filter(pk=self.balance.pk).update(
                    quantity=Decimal('-5'),
                )

    def test_zero_balance_is_allowed(self):
        self.balance.quantity = Decimal('0')
        self.balance.save()
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal('0'))


class AuditTrailTests(InventoryTestBase):

    def event(self, action):
        return AuditEvent.objects.get(action=action)

    def make_delivery(self):
        supplier = Supplier.objects.create(pub=self.pub, name='S')
        delivery = Delivery.objects.create(
            pub=self.pub, supplier=supplier, reference='BL-9',
            created_by=self.manager,
        )
        DeliveryItem.objects.create(
            delivery=delivery, product_unit=self.crate_unit,
            quantity=Decimal('1'), unit_cost=Decimal('12000'),
        )
        return delivery

    def submitted_count(self, counted='8'):
        sc = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        item = sc.items.get()
        record_counted_quantity(
            stock_count_id=sc.pk, item_id=item.pk,
            quantity=counted, user=self.employee,
        )
        return submit_stock_count(stock_count_id=sc.pk, user=self.manager)

    def submitted_adjustment(self, quantity='2'):
        incident = report_stock_incident(
            pub_id=self.pub.pk, product_id=self.product.pk,
            incident_type=StockIncident.IncidentType.BREAKAGE,
            quantity=quantity, description='Breakage', user=self.employee,
        )
        adj = create_adjustment_from_incident(
            incident_id=incident.pk, user=self.manager,
        )
        return submit_stock_adjustment(
            adjustment_id=adj.pk, user=self.manager,
        )

    # --- one event per sensitive action ------------------------------

    def test_delivery_receipt_is_audited(self):
        delivery = self.make_delivery()
        receive_delivery(delivery_id=delivery.pk, user=self.manager)
        e = self.event('delivery.received')
        self.assertEqual(e.actor, self.manager)
        self.assertEqual(e.pub, self.pub)
        self.assertEqual(e.object_id, str(delivery.pk))
        self.assertEqual(e.object_type, 'inventory.delivery')
        self.assertEqual(e.before['status'], 'DRAFT')
        self.assertEqual(e.after['status'], 'RECEIVED')

    def test_stock_count_approval_is_audited_with_variances(self):
        sc = self.submitted_count(counted='8')
        approve_stock_count(stock_count_id=sc.pk, user=self.owner)
        e = self.event('stock_count.approved')
        self.assertEqual(e.actor, self.owner)
        self.assertEqual(e.before['status'], 'SUBMITTED')
        variance = e.after['adjusted_items'][0]
        self.assertEqual(variance['product'], 'Test Beer')
        self.assertEqual(Decimal(variance['variance']), Decimal('-2'))

    def test_stock_count_return_is_audited_with_reason(self):
        sc = self.submitted_count()
        return_stock_count(
            stock_count_id=sc.pk, user=self.owner, reason='Recount shelf 2',
        )
        e = self.event('stock_count.returned')
        self.assertEqual(e.reason, 'Recount shelf 2')
        self.assertEqual(e.after['status'], 'RETURNED')

    def test_adjustment_approve_return_cancel_are_audited(self):
        approved = self.submitted_adjustment()
        approve_stock_adjustment(adjustment_id=approved.pk, user=self.owner)
        self.assertEqual(
            self.event('stock_adjustment.approved').actor, self.owner,
        )

        returned = self.submitted_adjustment()
        return_stock_adjustment(
            adjustment_id=returned.pk, user=self.owner, reason='Wrong qty',
        )
        self.assertEqual(
            self.event('stock_adjustment.returned').reason, 'Wrong qty',
        )

        cancel_stock_adjustment(
            adjustment_id=returned.pk, user=self.manager, reason='Duplicate',
        )
        e = self.event('stock_adjustment.cancelled')
        self.assertEqual(e.reason, 'Duplicate')
        self.assertEqual(e.before['status'], 'RETURNED')
        self.assertEqual(e.after['status'], 'CANCELLED')

    # --- no event unless the action really happened ------------------

    def test_rejected_actions_leave_no_audit_event(self):
        delivery = self.make_delivery()
        with self.assertRaises(ValidationError):
            receive_delivery(delivery_id=delivery.pk, user=self.employee)
        sc = self.submitted_count()
        with self.assertRaises(ValidationError):
            approve_stock_count(stock_count_id=sc.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            return_stock_count(
                stock_count_id=sc.pk, user=self.owner, reason='',
            )
        self.assertFalse(AuditEvent.objects.exists())

    def test_event_is_rolled_back_with_its_action(self):
        delivery = self.make_delivery()
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                receive_delivery(delivery_id=delivery.pk, user=self.manager)
                raise RuntimeError('simulated failure after the action')
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.Status.DRAFT)
        self.assertFalse(AuditEvent.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

    # --- append-only -------------------------------------------------

    def test_audit_events_cannot_be_changed_or_deleted(self):
        delivery = self.make_delivery()
        receive_delivery(delivery_id=delivery.pk, user=self.manager)
        e = self.event('delivery.received')

        e.reason = 'tampered'
        with self.assertRaises(AppendOnlyError):
            e.save()
        with self.assertRaises(AppendOnlyError):
            e.delete()
        with self.assertRaises(AppendOnlyError):
            AuditEvent.objects.all().update(reason='tampered')
        with self.assertRaises(AppendOnlyError):
            AuditEvent.objects.all().delete()

        e.refresh_from_db()
        self.assertEqual(e.reason, 'BL-9')
        self.assertEqual(AuditEvent.objects.count(), 1)


class AuditOutsideTransactionTests(TransactionTestCase):
    """TestCase wraps tests in a transaction, so this needs its own class."""

    def test_recording_outside_a_transaction_is_refused(self):
        pub = Pub.objects.create(name='P')
        with self.assertRaises(RuntimeError):
            record_audit_event(pub=pub, actor=None, action='x', obj=pub)
        self.assertFalse(AuditEvent.objects.exists())