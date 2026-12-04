from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction

from core.models import AuditEvent, PubSetting
from sales import credit_math
from sales.models import Payment
from sales.payment_services import record_payment, refund_payment
from sales.tests import SalesTestBase

from .models import CashMovement, Expense, ExpenseCategory, MoneySource
from .services import (
    approve_expense,
    approve_movement,
    correct_expense,
    create_category,
    ensure_default_categories,
    get_approval_threshold,
    money_position,
    record_expense,
    record_movement,
    reject_expense,
    reject_movement,
    reverse_expense,
    reverse_movement,
    set_approval_threshold,
    set_category_active,
)

CASH, MTN, ORANGE = 'CASH', 'MTN_MOMO', 'ORANGE_MOMO'
K = CashMovement.Kind


class FinanceBase(SalesTestBase):

    def setUp(self):
        super().setUp()
        ensure_default_categories(self.pub)
        self.cat = ExpenseCategory.objects.get(pub=self.pub, name='Loyer')

    def spend(self, user=None, amount='5000', source=CASH, **kw):
        kw.setdefault('description', 'Test spend')
        return record_expense(
            pub_id=self.pub.pk, user=user or self.manager,
            category_id=self.cat.pk, source=source, amount=amount, **kw,
        )

    def move(self, kind=K.MONEY_ADDED, user=None, amount='5000',
             source=CASH, reason='Test', **kw):
        return record_movement(
            pub_id=self.pub.pk, user=user or self.manager, kind=kind,
            source=source, amount=amount, reason=reason, **kw,
        )

    def position(self, **kw):
        return money_position(pub_id=self.pub.pk, user=self.owner, **kw)

    def audit(self, action):
        return AuditEvent.objects.filter(action=action)


class SourceChoicesTests(FinanceBase):

    def test_money_sources_match_payment_methods(self):
        self.assertEqual(
            set(MoneySource.values), set(Payment.Method.values),
        )


class CategoryTests(FinanceBase):

    def test_defaults_created_once(self):
        self.assertEqual(
            ExpenseCategory.objects.filter(pub=self.pub).count(), 8,
        )
        self.assertEqual(ensure_default_categories(self.pub), 0)

    def test_seed_command(self):
        ExpenseCategory.objects.all().delete()
        call_command('load_initial_expense_categories')
        self.assertEqual(
            ExpenseCategory.objects.filter(pub=self.pub).count(), 8,
        )
        self.assertEqual(
            ExpenseCategory.objects.filter(pub=self.other_pub).count(), 8,
        )

    def test_owner_extends_and_deactivates(self):
        cat = create_category(
            pub_id=self.pub.pk, user=self.owner, name='Musique',
        )
        self.assertTrue(self.audit('finance.category_created').exists())
        set_category_active(
            category_id=cat.pk, user=self.owner, is_active=False,
        )
        with self.assertRaises(ValidationError):
            record_expense(
                pub_id=self.pub.pk, user=self.manager,
                category_id=cat.pk, source=CASH, amount='100',
                description='x',
            )

    def test_only_owner_manages_categories(self):
        for user in (self.manager, self.employee, self.outsider):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    create_category(
                        pub_id=self.pub.pk, user=user, name='Nope',
                    )
        with self.assertRaises(ValidationError):
            set_category_active(
                category_id=self.cat.pk, user=self.manager,
                is_active=False,
            )

    def test_duplicate_name_rejected_case_insensitively(self):
        with self.assertRaises(ValidationError):
            create_category(
                pub_id=self.pub.pk, user=self.owner, name='loyer',
            )

    def test_other_pubs_category_rejected(self):
        ensure_default_categories(self.other_pub)
        foreign = ExpenseCategory.objects.get(pub=self.other_pub, name='Loyer')
        with self.assertRaises(ValidationError):
            record_expense(
                pub_id=self.pub.pk, user=self.manager,
                category_id=foreign.pk, source=CASH, amount='100',
                description='x',
            )


class ThresholdTests(FinanceBase):

    def test_default_is_20000(self):
        self.assertEqual(get_approval_threshold(self.pub), Decimal('20000'))

    def test_owner_sets_with_reason_and_audit(self):
        set_approval_threshold(
            pub_id=self.pub.pk, user=self.owner, amount='30000',
            reason='Busy season',
        )
        self.assertEqual(get_approval_threshold(self.pub), Decimal('30000'))
        event = self.audit('finance.threshold_changed').get()
        self.assertEqual(event.before, {'threshold': '20000.00'})
        self.assertEqual(event.after, {'threshold': '30000.00'})

    def test_others_cannot_set_it(self):
        for user in (self.manager, self.employee, self.outsider):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    set_approval_threshold(
                        pub_id=self.pub.pk, user=user, amount='1',
                        reason='x',
                    )

    def test_validation(self):
        for amount, reason in [('-1', 'x'), ('abc', 'x'), ('10.123', 'x'),
                               ('100', ''), ('100', '  ')]:
            with self.subTest(amount=amount, reason=reason):
                with self.assertRaises(ValidationError):
                    set_approval_threshold(
                        pub_id=self.pub.pk, user=self.owner,
                        amount=amount, reason=reason,
                    )


class RecordExpenseTests(FinanceBase):

    def test_manager_within_threshold_counts_at_once(self):
        e = self.spend(amount='20000')
        self.assertEqual(e.status, 'APPROVED')
        self.assertIsNone(e.approved_by)
        self.assertIsNotNone(e.expense_date)
        self.assertTrue(self.audit('expense.recorded').exists())

    def test_manager_above_threshold_is_pending(self):
        e = self.spend(amount='20001', reference='REC-1')
        self.assertEqual(e.status, 'PENDING')
        self.assertIsNone(e.expense_date)
        self.assertEqual(self.position()[CASH]['expenses_out'], 0)

    def test_owner_above_threshold_auto_approved(self):
        e = self.spend(user=self.owner, amount='90000', reference='REC-1')
        self.assertEqual(e.status, 'APPROVED')
        self.assertEqual(e.approved_by, self.owner)

    def test_employee_and_outsiders_cannot_record(self):
        for user in (self.employee, self.outsider, self.inactive,
                     self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.spend(user=user)
        self.assertEqual(Expense.objects.count(), 0)

    def test_reference_required_above_threshold(self):
        for ref in ('', '   '):
            with self.assertRaises(ValidationError):
                self.spend(amount='20001', reference=ref)
        self.spend(amount='20000')  # at the threshold: not required

    def test_reference_is_normalised(self):
        e = self.spend(reference=' rec-9 ')
        self.assertEqual(e.reference, 'REC-9')

    def test_threshold_change_applies_to_new_expenses(self):
        set_approval_threshold(
            pub_id=self.pub.pk, user=self.owner, amount='1000',
            reason='Tighter',
        )
        self.assertEqual(
            self.spend(amount='1500', reference='R').status, 'PENDING',
        )

    def test_validation(self):
        bad = [
            dict(amount='0'), dict(amount='-5'), dict(amount='abc'),
            dict(amount='1.234'), dict(amount='NaN'),
            dict(description=''), dict(description='   '),
            dict(source='BITCOIN'), dict(description='x' * 256),
        ]
        for kw in bad:
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    self.spend(**kw)

    def test_idempotent_retry(self):
        key = uuid4()
        first = self.spend(idempotency_key=key)
        again = self.spend(idempotency_key=key)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(Expense.objects.count(), 1)

    def test_idempotency_key_of_another_user_rejected(self):
        key = uuid4()
        self.spend(idempotency_key=key)
        with self.assertRaises(ValidationError):
            self.spend(user=self.owner, idempotency_key=key)

    def test_date_is_in_pub_timezone(self):
        # 23:30 UTC on 1 Mar is 00:30 on 2 Mar in Douala (UTC+1).
        fake = datetime(2026, 3, 1, 23, 30, tzinfo=ZoneInfo('UTC'))
        with patch.object(credit_math, 'now', return_value=fake):
            e = self.spend()
        self.assertEqual(e.expense_date, date(2026, 3, 2))


class ApprovalTests(FinanceBase):

    def pending(self):
        return self.spend(amount='50000', reference='REC-1')

    def test_owner_approves_and_it_counts_from_then(self):
        e = self.pending()
        approve_expense(expense_id=e.pk, user=self.owner)
        e.refresh_from_db()
        self.assertEqual(e.status, 'APPROVED')
        self.assertEqual(e.approved_by, self.owner)
        self.assertIsNotNone(e.expense_date)
        self.assertEqual(
            self.position()[CASH]['expenses_out'], Decimal('50000'),
        )
        self.assertTrue(self.audit('expense.approved').exists())

    def test_manager_cannot_approve_even_their_own(self):
        e = self.pending()
        for user in (self.manager, self.employee, self.outsider):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    approve_expense(expense_id=e.pk, user=user)
        e.refresh_from_db()
        self.assertEqual(e.status, 'PENDING')

    def test_other_pubs_owner_cannot_approve(self):
        e = self.pending()
        with self.assertRaises(ValidationError):
            approve_expense(expense_id=e.pk, user=self.other_owner)

    def test_reject_needs_reason_and_nothing_counts(self):
        e = self.pending()
        with self.assertRaises(ValidationError):
            reject_expense(expense_id=e.pk, user=self.owner, reason=' ')
        reject_expense(expense_id=e.pk, user=self.owner, reason='Too high')
        e.refresh_from_db()
        self.assertEqual(e.status, 'REJECTED')
        self.assertEqual(self.position()[CASH]['expenses_out'], 0)
        self.assertTrue(self.audit('expense.rejected').exists())

    def test_cannot_decide_twice(self):
        e = self.pending()
        approve_expense(expense_id=e.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            approve_expense(expense_id=e.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            reject_expense(expense_id=e.pk, user=self.owner, reason='x')

    def test_cannot_approve_rejected(self):
        e = self.pending()
        reject_expense(expense_id=e.pk, user=self.owner, reason='No')
        with self.assertRaises(ValidationError):
            approve_expense(expense_id=e.pk, user=self.owner)


class ReversalTests(FinanceBase):

    def test_reversal_returns_the_money_to_its_source(self):
        e = self.spend(amount='4000', source=MTN)
        self.assertEqual(self.position()[MTN]['closing'], Decimal('-4000'))
        r = reverse_expense(
            expense_id=e.pk, user=self.manager, reason='Wrong entry',
        )
        self.assertEqual(r.kind, 'REVERSAL')
        self.assertEqual(r.reverses, e)
        self.assertEqual(self.position()[MTN]['closing'], 0)
        self.assertTrue(self.audit('expense.reversed').exists())

    def test_original_is_never_changed(self):
        e = self.spend()
        before = Expense.objects.filter(pk=e.pk).values().get()
        reverse_expense(expense_id=e.pk, user=self.owner, reason='Oops')
        self.assertEqual(Expense.objects.filter(pk=e.pk).values().get(), before)

    def test_rules(self):
        e = self.spend()
        with self.assertRaises(ValidationError):  # employee
            reverse_expense(expense_id=e.pk, user=self.employee, reason='x')
        with self.assertRaises(ValidationError):  # no reason
            reverse_expense(expense_id=e.pk, user=self.manager, reason=' ')
        r = reverse_expense(expense_id=e.pk, user=self.manager, reason='x')
        with self.assertRaises(ValidationError):  # twice
            reverse_expense(expense_id=e.pk, user=self.manager, reason='x')
        with self.assertRaises(ValidationError):  # reverse a reversal
            reverse_expense(expense_id=r.pk, user=self.manager, reason='x')

    def test_cannot_reverse_pending_or_rejected(self):
        pending = self.spend(amount='50000', reference='R')
        with self.assertRaises(ValidationError):
            reverse_expense(
                expense_id=pending.pk, user=self.owner, reason='x',
            )
        reject_expense(expense_id=pending.pk, user=self.owner, reason='no')
        with self.assertRaises(ValidationError):
            reverse_expense(
                expense_id=pending.pk, user=self.owner, reason='x',
            )

    def test_correct_expense_reverses_and_records_the_right_one(self):
        e = self.spend(amount='4000', source=CASH)
        reversal, new = correct_expense(
            expense_id=e.pk, user=self.manager, reason='Wrong source',
            category_id=self.cat.pk, source=MTN, amount='4000',
            description='Test spend',
        )
        pos = self.position()
        self.assertEqual(pos[CASH]['closing'], 0)
        self.assertEqual(pos[MTN]['closing'], Decimal('-4000'))
        self.assertEqual(new.source, MTN)

    def test_correct_is_all_or_nothing(self):
        e = self.spend(amount='4000')
        with self.assertRaises(ValidationError):
            correct_expense(
                expense_id=e.pk, user=self.manager, reason='x',
                category_id=self.cat.pk, source=MTN, amount='-1',
                description='bad',
            )
        self.assertFalse(Expense.objects.filter(reverses=e).exists())
        self.assertEqual(self.position()[CASH]['closing'], Decimal('-4000'))

    def test_db_allows_one_reversal_per_expense(self):
        e = self.spend()
        reverse_expense(expense_id=e.pk, user=self.manager, reason='x')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Expense.objects.create(
                pub=self.pub, kind='REVERSAL', category=self.cat,
                source=CASH, amount=e.amount, reverses=e, reason='dup',
                status='APPROVED', expense_date=date.today(),
                decided_at=e.recorded_at, recorded_by=self.owner,
            )


class ExpenseDatabaseRuleTests(FinanceBase):

    def make(self, **kw):
        values = dict(
            pub=self.pub, kind='EXPENSE', category=self.cat, source=CASH,
            amount=Decimal('100'), description='d', status='PENDING',
            recorded_by=self.manager,
        )
        values.update(kw)
        return Expense(**values)

    def test_each_rule_is_enforced_by_the_database(self):
        now = datetime(2026, 1, 1, tzinfo=ZoneInfo('UTC'))
        bad = {
            'zero amount': dict(amount=Decimal('0')),
            'no description': dict(description=''),
            'reversal without original': dict(
                kind='REVERSAL', reason='r', status='APPROVED',
                expense_date=date.today(), decided_at=now),
            'approved without date': dict(status='APPROVED', decided_at=now),
            'pending with date': dict(expense_date=date.today()),
            'rejected without reason': dict(
                status='REJECTED', approved_by=self.owner),
        }
        for name, kw in bad.items():
            with self.subTest(name):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.make(**kw).save()

    def test_movement_rules_enforced_by_the_database(self):
        base = dict(
            pub=self.pub, kind='MONEY_ADDED', source=CASH,
            amount=Decimal('10'), reason='r', status='PENDING',
            recorded_by=self.manager,
        )
        bad = {
            'no reason': dict(reason=''),
            'transfer to itself': dict(kind='TRANSFER', destination=CASH),
            'transfer no destination': dict(kind='TRANSFER'),
            'destination on non-transfer': dict(destination=MTN),
            'reversal without original': dict(
                kind='REVERSAL', status='APPROVED'),
        }
        for name, kw in bad.items():
            with self.subTest(name):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    CashMovement(**{**base, **kw}).save()


class MovementTests(FinanceBase):

    def test_inflows_and_outflows_change_the_right_source(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.move(K.MONEY_ADDED, amount='2000')
        self.move(K.MONEY_REMOVED, amount='500')
        self.move(K.BANK_DEPOSIT, amount='3000')
        self.assertEqual(self.position()[CASH]['closing'], Decimal('8500'))
        self.assertEqual(self.position()[MTN]['closing'], 0)

    def test_transfer_moves_between_sources(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.move(K.TRANSFER, amount='4000', destination=MTN,
                  reason='Float')
        pos = self.position()
        self.assertEqual(pos[CASH]['closing'], Decimal('6000'))
        self.assertEqual(pos[MTN]['closing'], Decimal('4000'))

    def test_destination_rules(self):
        with self.assertRaises(ValidationError):
            self.move(K.TRANSFER, destination=CASH)
        with self.assertRaises(ValidationError):
            self.move(K.TRANSFER)
        with self.assertRaises(ValidationError):
            self.move(K.MONEY_ADDED, destination=MTN)

    def test_permissions_and_validation(self):
        for user in (self.employee, self.outsider, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.move(user=user)
        for kw in (dict(reason=' '), dict(amount='0'), dict(source='X'),
                   dict(kind='REVERSAL'), dict(kind='NOPE')):
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    self.move(**kw)

    def test_outgoing_above_threshold_waits_for_owner(self):
        for kind in (K.MONEY_REMOVED, K.BANK_DEPOSIT):
            with self.subTest(kind=kind):
                m = self.move(kind, amount='20001')
                self.assertEqual(m.status, 'PENDING')
        t = self.move(K.TRANSFER, amount='20001', destination=ORANGE)
        self.assertEqual(t.status, 'PENDING')
        self.assertEqual(self.position()[CASH]['closing'], 0)

    def test_inflow_above_threshold_is_immediate(self):
        self.assertEqual(
            self.move(K.MONEY_ADDED, amount='500000').status, 'APPROVED',
        )

    def test_owner_outgoing_auto_approved(self):
        m = self.move(K.BANK_DEPOSIT, user=self.owner, amount='99999')
        self.assertEqual(m.status, 'APPROVED')

    def test_approve_and_reject(self):
        a = self.move(K.BANK_DEPOSIT, amount='50000')
        b = self.move(K.BANK_DEPOSIT, amount='60000')
        with self.assertRaises(ValidationError):
            approve_movement(movement_id=a.pk, user=self.manager)
        approve_movement(movement_id=a.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            reject_movement(movement_id=b.pk, user=self.owner, reason='')
        reject_movement(movement_id=b.pk, user=self.owner, reason='No')
        self.assertEqual(self.position()[CASH]['closing'], Decimal('-50000'))
        for action in ('approved', 'rejected'):
            self.assertTrue(self.audit(f'cash_movement.{action}').exists())

    def test_reversal_of_each_kind_restores_balances(self):
        for kind, extra in [
            (K.OPENING_FLOAT, {}), (K.MONEY_ADDED, {}),
            (K.MONEY_REMOVED, {}), (K.BANK_DEPOSIT, {}),
            (K.TRANSFER, {'destination': MTN}),
        ]:
            with self.subTest(kind=kind):
                before = self.position()
                m = self.move(kind, amount='700', **extra)
                reverse_movement(
                    movement_id=m.pk, user=self.manager, reason='Mistake',
                )
                after = self.position()
                for s in MoneySource.values:
                    self.assertEqual(
                        after[s]['closing'], before[s]['closing'],
                    )

    def test_reversal_rules(self):
        m = self.move()
        with self.assertRaises(ValidationError):
            reverse_movement(movement_id=m.pk, user=self.employee,
                             reason='x')
        with self.assertRaises(ValidationError):
            reverse_movement(movement_id=m.pk, user=self.manager,
                             reason='')
        r = reverse_movement(movement_id=m.pk, user=self.manager, reason='x')
        with self.assertRaises(ValidationError):
            reverse_movement(movement_id=m.pk, user=self.manager,
                             reason='x')
        with self.assertRaises(ValidationError):
            reverse_movement(movement_id=r.pk, user=self.manager,
                             reason='x')
        pending = self.move(K.BANK_DEPOSIT, amount='50000')
        with self.assertRaises(ValidationError):
            reverse_movement(movement_id=pending.pk, user=self.owner,
                             reason='x')
        self.assertTrue(self.audit('cash_movement.reversed').exists())

    def test_idempotent_retry(self):
        key = uuid4()
        a = self.move(idempotency_key=key)
        b = self.move(idempotency_key=key)
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(CashMovement.objects.count(), 1)


class PositionTests(FinanceBase):

    def test_sales_flow_into_their_own_source(self):
        sale = self.new_sale()
        self.add(sale, qty='3')
        record_payment(sale_id=sale.pk, user=self.employee, method=CASH,
                       amount='1000', amount_received='5000')
        record_payment(sale_id=sale.pk, user=self.employee, method=MTN,
                       amount='2000', reference='MTN1')
        pos = self.position()
        # Change given back is not kept in the till: only 1000 counts.
        self.assertEqual(pos[CASH]['sales_in'], Decimal('1000'))
        self.assertEqual(pos[MTN]['sales_in'], Decimal('2000'))
        self.assertEqual(pos[ORANGE]['closing'], 0)

    def test_refund_leaves_the_method_it_was_paid_with(self):
        sale = self.new_sale()
        self.add(sale, qty='2')
        p = record_payment(sale_id=sale.pk, user=self.employee,
                           method=MTN, amount='2000', reference='MTN2')
        refund_payment(payment_id=p.pk, user=self.manager, reason='Error')
        pos = self.position()
        self.assertEqual(pos[MTN]['refunds_out'], Decimal('2000'))
        self.assertEqual(pos[MTN]['closing'], 0)

    def test_expense_from_momo_does_not_touch_cash(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.spend(amount='3000', source=MTN)
        pos = self.position()
        self.assertEqual(pos[CASH]['closing'], Decimal('10000'))
        self.assertEqual(pos[MTN]['closing'], Decimal('-3000'))
        self.assertTrue(pos[MTN]['is_negative'])
        self.assertFalse(pos[CASH]['is_negative'])

    def test_daily_opening_and_closing(self):
        d1 = datetime(2026, 3, 1, 10, tzinfo=ZoneInfo('Africa/Douala'))
        d2 = datetime(2026, 3, 2, 10, tzinfo=ZoneInfo('Africa/Douala'))
        with patch.object(credit_math, 'now', return_value=d1):
            self.move(K.OPENING_FLOAT, amount='10000')
            self.spend(amount='1000')
        with patch.object(credit_math, 'now', return_value=d2):
            self.spend(amount='2500')
        day2 = self.position(start=date(2026, 3, 2), end=date(2026, 3, 2))
        self.assertEqual(day2[CASH]['opening'], Decimal('9000'))
        self.assertEqual(day2[CASH]['expenses_out'], Decimal('2500'))
        self.assertEqual(day2[CASH]['closing'], Decimal('6500'))
        day1 = self.position(start=date(2026, 3, 1), end=date(2026, 3, 1))
        self.assertEqual(day1[CASH]['closing'], Decimal('9000'))

    def test_sale_day_uses_pub_timezone(self):
        late = datetime(2026, 3, 1, 23, 30, tzinfo=ZoneInfo('UTC'))
        sale = self.new_sale()
        self.add(sale, qty='1')
        p = record_payment(sale_id=sale.pk, user=self.employee,
                           method=CASH, amount='1000')
        Payment.objects.filter(pk=p.pk).update(created_at=late)
        # 23:30 UTC = 00:30 on 2 March in Douala.
        self.assertEqual(
            self.position(start=date(2026, 3, 1),
                          end=date(2026, 3, 1))[CASH]['sales_in'], 0,
        )
        self.assertEqual(
            self.position(start=date(2026, 3, 2),
                          end=date(2026, 3, 2))[CASH]['sales_in'],
            Decimal('1000'),
        )

    def test_pending_counts_are_reported(self):
        self.spend(amount='50000', reference='R')
        self.move(K.BANK_DEPOSIT, amount='50000')
        pos = self.position()
        self.assertEqual(pos['pending_expenses'], 1)
        self.assertEqual(pos['pending_movements'], 1)

    def test_only_managers_and_owners_see_it(self):
        for user in (self.employee, self.outsider, self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    money_position(pub_id=self.pub.pk, user=user)
        money_position(pub_id=self.pub.pk, user=self.manager)

    def test_bad_range_rejected(self):
        with self.assertRaises(ValidationError):
            self.position(start=date(2026, 3, 2), end=date(2026, 3, 1))

    def test_pubs_are_isolated(self):
        self.spend(amount='1000')
        other = money_position(pub_id=self.other_pub.pk, user=self.other_owner)
        self.assertEqual(other[CASH]['closing'], 0)
