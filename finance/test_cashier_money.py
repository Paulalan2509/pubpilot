"""The cashier on the money side, manager approval of her entries, the
large-movement notice and the expense report."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError

from core.models import Notification
from sales import credit_math

from .models import CashMovement, Expense, Status
from .services import (
    approve_expense,
    approve_movement,
    can_decide,
    expense_report,
    reject_expense,
    reverse_expense,
)
from .tests import CASH, MTN, FinanceBase, K


class CashierRecordingTests(FinanceBase):

    def test_waitress_cannot_record_expense_or_movement(self):
        with self.assertRaises(ValidationError):
            self.spend(user=self.employee)
        with self.assertRaises(ValidationError):
            self.move(user=self.employee)

    def test_cashier_records_small_expense_at_once(self):
        e = self.spend(user=self.cashier, amount='5000')
        self.assertEqual(e.status, Status.APPROVED)
        self.assertEqual(e.recorded_by, self.cashier)
        self.assertEqual(self.position()[CASH]['expenses_out'], Decimal('5000'))

    def test_cashier_expense_above_threshold_waits_and_is_not_counted(self):
        e = self.spend(user=self.cashier, amount='30000', reference='F-1')
        self.assertEqual(e.status, Status.PENDING)
        self.assertEqual(self.position()[CASH]['expenses_out'], 0)

    def test_cashier_cash_expense_reduces_the_drawer(self):
        self.move(kind=K.OPENING_FLOAT, user=self.cashier, amount='10000')
        self.spend(user=self.cashier, amount='4000')
        self.assertEqual(self.position()[CASH]['closing'], Decimal('6000'))

    def test_mobile_money_expense_leaves_the_drawer_alone(self):
        self.move(kind=K.OPENING_FLOAT, user=self.cashier, amount='10000')
        self.spend(user=self.cashier, amount='4000', source=MTN)
        self.assertEqual(self.position()[CASH]['closing'], Decimal('10000'))
        self.assertEqual(self.position()[MTN]['closing'], Decimal('-4000'))

    def test_cashier_cannot_reverse_or_read_balances(self):
        e = self.spend(user=self.cashier)
        with self.assertRaises(ValidationError):
            reverse_expense(expense_id=e.pk, user=self.cashier, reason='x')
        from .services import money_position
        with self.assertRaises(ValidationError):
            money_position(pub_id=self.pub.pk, user=self.cashier)


class ApprovalRightsTests(FinanceBase):

    def pending_by(self, user):
        return self.spend(user=user, amount='30000', reference='R1')

    def test_manager_approves_a_cashier_entry(self):
        e = self.pending_by(self.cashier)
        approve_expense(expense_id=e.pk, user=self.manager)
        e.refresh_from_db()
        self.assertEqual(e.status, Status.APPROVED)
        self.assertEqual(e.approved_by, self.manager)
        self.assertIsNotNone(e.expense_date)

    def test_manager_rejects_a_cashier_entry_with_a_reason(self):
        e = self.pending_by(self.cashier)
        with self.assertRaises(ValidationError):
            reject_expense(expense_id=e.pk, user=self.manager, reason='')
        reject_expense(expense_id=e.pk, user=self.manager, reason='Trop cher')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.REJECTED)

    def test_manager_cannot_decide_on_their_own_entry(self):
        e = self.pending_by(self.manager)
        with self.assertRaises(ValidationError):
            approve_expense(expense_id=e.pk, user=self.manager)
        approve_expense(expense_id=e.pk, user=self.owner)

    def test_a_manager_cannot_decide_on_another_managers_entry(self):
        from django.contrib.auth import get_user_model
        from accounts.models import PubMembership
        other = get_user_model().objects.create_user('m2', password='pw-12345!')
        PubMembership.objects.create(
            pub=self.pub, user=other, role=PubMembership.Role.MANAGER)
        e = self.pending_by(other)
        with self.assertRaises(ValidationError):
            approve_expense(expense_id=e.pk, user=self.manager)

    def test_cashier_and_waitress_cannot_approve(self):
        e = self.pending_by(self.cashier)
        for user in (self.cashier, self.employee):
            with self.assertRaises(ValidationError):
                approve_expense(expense_id=e.pk, user=user)
        e.refresh_from_db()
        self.assertEqual(e.status, Status.PENDING)

    def test_movement_approval_follows_the_same_rule(self):
        m = self.move(kind=K.MONEY_REMOVED, user=self.cashier, amount='30000')
        self.assertEqual(m.status, Status.PENDING)
        approve_movement(movement_id=m.pk, user=self.manager)
        m.refresh_from_db()
        self.assertEqual(m.status, Status.APPROVED)
        mine = self.move(kind=K.MONEY_REMOVED, user=self.manager, amount='30000')
        with self.assertRaises(ValidationError):
            approve_movement(movement_id=mine.pk, user=self.manager)

    def test_can_decide_helper(self):
        e = self.pending_by(self.cashier)
        owner_m = self.owner.pub_memberships.get(pub=self.pub)
        manager_m = self.manager.pub_memberships.get(pub=self.pub)
        cashier_m = self.cashier.pub_memberships.get(pub=self.pub)
        self.assertTrue(can_decide(owner_m, self.owner, e))
        self.assertTrue(can_decide(manager_m, self.manager, e))
        self.assertFalse(can_decide(cashier_m, self.cashier, e))
        own = self.pending_by(self.manager)
        self.assertFalse(can_decide(manager_m, self.manager, own))


class LargeMovementNoticeTests(FinanceBase):

    def notes(self):
        return Notification.objects.filter(
            pub=self.pub, recipient=self.owner,
            kind=Notification.Kind.SENSITIVE_ACTION)

    def test_owner_is_told_of_a_large_movement_by_someone_else(self):
        self.move(kind=K.MONEY_ADDED, user=self.cashier, amount='60000')
        self.assertEqual(self.notes().count(), 1)

    def test_at_or_below_the_limit_there_is_no_notice(self):
        self.move(kind=K.MONEY_ADDED, user=self.cashier, amount='50000')
        self.assertEqual(self.notes().count(), 0)

    def test_owner_is_not_told_about_their_own_movement(self):
        self.move(kind=K.MONEY_ADDED, user=self.owner, amount='90000')
        self.assertEqual(self.notes().count(), 0)

    def test_a_large_pending_movement_asks_for_approval_instead(self):
        self.move(kind=K.MONEY_REMOVED, user=self.cashier, amount='60000')
        self.assertEqual(self.notes().count(), 0)
        self.assertEqual(Notification.objects.filter(
            pub=self.pub, recipient=self.owner,
            kind=Notification.Kind.APPROVAL_NEEDED).count(), 1)


class ExpenseReportTests(FinanceBase):

    def test_totals_by_category_with_reversals_and_pending_left_out(self):
        today = credit_math.pub_today(self.pub)
        self.spend(amount='5000')
        e = self.spend(amount='3000')
        self.spend(amount='30000', user=self.cashier, reference='R')  # pending
        reverse_expense(expense_id=e.pk, user=self.manager, reason='erreur')
        rep = expense_report(pub_id=self.pub.pk, user=self.manager,
                             start=today, end=today)
        self.assertEqual(rep['total'], Decimal('5000'))
        self.assertEqual(rep['categories'][0]['name'], 'Loyer')
        self.assertEqual(rep['categories'][0]['share'], Decimal('100'))

    def test_a_range_with_nothing_is_empty(self):
        today = credit_math.pub_today(self.pub)
        rep = expense_report(pub_id=self.pub.pk, user=self.owner,
                             start=today - timedelta(days=9),
                             end=today - timedelta(days=5))
        self.assertEqual(rep['total'], 0)
        self.assertEqual(rep['categories'], [])

    def test_only_managers_and_owner_and_valid_range(self):
        today = credit_math.pub_today(self.pub)
        for user in (self.cashier, self.employee, self.outsider):
            with self.assertRaises(ValidationError):
                expense_report(pub_id=self.pub.pk, user=user,
                               start=today, end=today)
        with self.assertRaises(ValidationError):
            expense_report(pub_id=self.pub.pk, user=self.owner,
                           start=today, end=today - timedelta(days=1))
