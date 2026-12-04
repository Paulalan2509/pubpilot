from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import AuditEvent
from sales import credit_math
from sales.models import Sale
from sales.payment_services import record_payment
from sales.services import complete_sale

from .closing_services import (
    SMALL_DIFFERENCE,
    close_day,
    closing_sheet,
    preview_closing,
    reopen_closing,
)
from .models import ClosingLine, DailyClosing
from .tests import FinanceBase, CASH, MTN, ORANGE, K
from .services import record_expense, reverse_expense, approve_expense

D = Decimal


class ClosingBase(FinanceBase):

    def sell(self, qty='3', method=CASH, ref=''):
        """A completed 1000-FCFA-per-bottle sale paid in full."""
        sale = self.new_sale()
        self.add(sale, qty=qty)
        record_payment(
            sale_id=sale.pk, user=self.employee, method=method,
            amount=str(1000 * int(qty)), reference=ref,
        )
        complete_sale(sale_id=sale.pk, user=self.employee)
        return sale

    def close(self, cash, mtn='0', orange='0', user=None, reasons=None, **kw):
        return close_day(
            pub_id=self.pub.pk, user=user or self.manager,
            counted={CASH: cash, MTN: mtn, ORANGE: orange},
            reasons=reasons, **kw,
        )

    def line(self, closing, source):
        return closing.lines.get(source=source)


class CloseDayTests(ClosingBase):

    def test_exact_count_closes_with_no_difference(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.sell('3')
        self.spend(amount='500')
        c = self.close('12500')
        line = self.line(c, CASH)
        self.assertEqual(line.expected, D('12500'))
        self.assertEqual(line.difference, 0)
        self.assertFalse(c.needs_review)
        self.assertTrue(self.audit('daily_closing.closed').exists())

    def test_difference_needs_a_reason(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        for reasons in (None, {CASH: ''}, {CASH: '   '}):
            with self.subTest(reasons=reasons):
                with self.assertRaises(ValidationError):
                    self.close('9000', reasons=reasons)
        self.assertEqual(DailyClosing.objects.count(), 0)
        c = self.close('9000', reasons={CASH: 'Customer change error'})
        line = self.line(c, CASH)
        self.assertEqual(line.difference, D('-1000'))
        self.assertEqual(line.reason, 'Customer change error')

    def test_small_difference_is_not_flagged_large_is(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        small = self.close(
            str(10000 - SMALL_DIFFERENCE), reasons={CASH: 'x'},
        )
        self.assertFalse(small.needs_review)
        # Next period: starts from the counted 9000.
        large = self.close(
            str(9000 + SMALL_DIFFERENCE + 1), reasons={CASH: 'x'},
        )
        self.assertTrue(large.needs_review)
        self.assertTrue(self.audit('daily_closing.flagged').exists())

    def test_surplus_is_recorded_too(self):
        self.move(K.OPENING_FLOAT, amount='1000')
        c = self.close('1200', reasons={CASH: 'Found extra'})
        self.assertEqual(self.line(c, CASH).difference, D('200'))

    def test_mobile_money_is_checked_per_network(self):
        self.sell('2', MTN, 'MTN-A')
        c = self.close('0', mtn='1500', reasons={MTN: 'Fee'})
        self.assertEqual(self.line(c, MTN).expected, D('2000'))
        self.assertEqual(self.line(c, MTN).difference, D('-500'))
        self.assertEqual(self.line(c, ORANGE).difference, 0)

    def test_only_managers_and_owner_close(self):
        for user in (self.employee, self.outsider, self.inactive,
                     self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.close('0', user=user)
        self.close('0', user=self.owner)

    def test_counted_amounts_are_validated(self):
        for bad in ('-1', 'abc', '1.234', 'NaN', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.close(bad)
        with self.assertRaises(ValidationError):
            close_day(pub_id=self.pub.pk, user=self.manager,
                      counted={CASH: '0'})
        with self.assertRaises(ValidationError):
            close_day(pub_id=self.pub.pk, user=self.manager,
                      counted={CASH: '0', MTN: '0', ORANGE: '0', 'X': '1'})

    def test_open_bill_blocks_closing(self):
        sale = self.new_sale()
        self.add(sale, qty='1')
        with self.assertRaises(ValidationError):
            self.close('0')
        self.assertFalse(preview_closing(
            pub_id=self.pub.pk, user=self.manager)['can_close'])
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.OPEN)

    def test_pending_items_do_not_block_but_are_listed(self):
        self.spend(amount='50000', reference='R')
        c = self.close('0')
        self.assertEqual(c.summary['pending_expenses'], 1)
        # Not counted while pending.
        self.assertEqual(self.line(c, CASH).expected, 0)

    def test_idempotent_retry(self):
        key = uuid4()
        a = self.close('0', idempotency_key=key)
        b = self.close('0', idempotency_key=key)
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(DailyClosing.objects.count(), 1)
        with self.assertRaises(ValidationError):
            self.close('0', user=self.owner, idempotency_key=key)


class PeriodTests(ClosingBase):

    def test_next_period_starts_at_previous_closing(self):
        self.sell('2')
        first = self.close('2000')
        self.sell('1')
        second = self.close('3000')
        self.assertEqual(second.period_start, first.period_end)
        self.assertIsNone(first.period_start)
        self.assertEqual(self.line(second, CASH).opening, D('2000'))
        self.assertEqual(second.summary['sales_count'], 1)
        self.assertEqual(second.summary['sales_total'], '1000.00')

    def test_a_shortage_is_recorded_once_not_every_night(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.close('9000', reasons={CASH: 'Short'})
        again = self.close('9000')  # nothing happened, same cash
        self.assertEqual(self.line(again, CASH).difference, 0)

    def test_nothing_since_last_closing_is_refused(self):
        self.close('0')
        later = credit_math.now() - timedelta(hours=1)
        with patch.object(credit_math, 'now', return_value=later):
            with self.assertRaises(ValidationError):
                self.close('0')

    def test_late_night_is_one_period(self):
        # Sales at 23:00 and 01:30 (next calendar day) close together.
        tz = ZoneInfo('Africa/Douala')
        t1 = datetime(2026, 5, 1, 23, 0, tzinfo=tz)
        t2 = datetime(2026, 5, 2, 1, 30, tzinfo=tz)
        t3 = datetime(2026, 5, 2, 2, 0, tzinfo=tz)
        with patch.object(credit_math, 'now', return_value=t1):
            self.spend(amount='100')
        with patch.object(credit_math, 'now', return_value=t2):
            self.spend(amount='200')
        with patch.object(credit_math, 'now', return_value=t3):
            c = self.close('0', reasons={CASH: 'x'})
        self.assertEqual(self.line(c, CASH).expected, D('-300'))

    def test_expense_approved_after_closing_counts_in_next_period(self):
        e = self.spend(amount='50000', reference='R')
        first = self.close('0')
        approve_expense(expense_id=e.pk, user=self.owner)
        second = self.close('0', reasons={CASH: 'Approved after closing'})
        self.assertEqual(self.line(first, CASH).expected, 0)
        self.assertEqual(self.line(second, CASH).expected, D('-50000'))

    def test_summary_lists_the_period_figures(self):
        self.sell('3')
        self.spend(amount='700')
        self.move(K.MONEY_ADDED, amount='400')
        c = self.close('2700')
        s = c.summary
        self.assertEqual(s['sales_in'][CASH], '3000.00')
        self.assertEqual(s['expenses_out'][CASH], '700.00')
        self.assertEqual(s['movements_net'][CASH], '400.00')
        self.assertEqual(s['expenses_by_category']['Loyer'], '700.00')
        self.assertEqual(s['voided_count'], 0)

    def test_pubs_are_independent(self):
        self.sell('1')
        self.close('1000')
        other = close_day(
            pub_id=self.other_pub.pk, user=self.other_owner,
            counted={CASH: '0', MTN: '0', ORANGE: '0'},
        )
        self.assertIsNone(other.period_start)


class ReopenTests(ClosingBase):

    def test_owner_reopens_latest_and_a_new_closing_replaces_it(self):
        self.move(K.OPENING_FLOAT, amount='1000')
        c = self.close('1000')
        reopen_closing(closing_id=c.pk, user=self.owner, reason='Miscount')
        c.refresh_from_db()
        self.assertEqual(c.status, 'REOPENED')
        self.assertTrue(self.audit('daily_closing.reopened').exists())
        again = self.close('1000')
        self.assertIsNone(again.period_start)  # covers the same period
        self.assertEqual(
            DailyClosing.objects.filter(status='CLOSED').count(), 1,
        )

    def test_rules(self):
        first = self.close('0')
        second = self.close('0')
        for user in (self.manager, self.employee, self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    reopen_closing(closing_id=second.pk, user=user,
                                   reason='x')
        with self.assertRaises(ValidationError):  # reason
            reopen_closing(closing_id=second.pk, user=self.owner,
                           reason=' ')
        with self.assertRaises(ValidationError):  # not the latest
            reopen_closing(closing_id=first.pk, user=self.owner,
                           reason='x')
        reopen_closing(closing_id=second.pk, user=self.owner, reason='x')
        with self.assertRaises(ValidationError):  # twice
            reopen_closing(closing_id=second.pk, user=self.owner,
                           reason='x')

    def test_reopening_never_changes_the_figures(self):
        self.move(K.OPENING_FLOAT, amount='1000')
        c = self.close('900', reasons={CASH: 'Short'})
        lines = list(c.lines.values())
        summary = c.summary
        reopen_closing(closing_id=c.pk, user=self.owner, reason='x')
        c.refresh_from_db()
        self.assertEqual(list(c.lines.values()), lines)
        self.assertEqual(c.summary, summary)


class SheetTests(ClosingBase):

    def test_sheet_for_managers_only(self):
        c = self.close('0')
        sheet = closing_sheet(closing_id=c.pk, user=self.manager)
        self.assertEqual(len(sheet['lines']), 3)
        for user in (self.employee, self.outsider, self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    closing_sheet(closing_id=c.pk, user=user)

    def test_preview_matches_the_closing_and_saves_nothing(self):
        self.move(K.OPENING_FLOAT, amount='5000')
        p = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(DailyClosing.objects.count(), 0)
        self.assertEqual(p['expected'][CASH], D('5000'))
        self.assertTrue(p['can_close'])
        with self.assertRaises(ValidationError):
            preview_closing(pub_id=self.pub.pk, user=self.employee)


class ClosingDatabaseRuleTests(ClosingBase):

    def make_closing(self, **kw):
        values = dict(
            pub=self.pub, period_end=credit_math.now(), summary={},
            closed_by=self.manager,
        )
        values.update(kw)
        return DailyClosing(**values)

    def test_rules_enforced_by_database(self):
        now = credit_math.now()
        bad = {
            'end before start': dict(period_start=now + timedelta(days=1)),
            'reopened without who/why': dict(status='REOPENED'),
        }
        for name, kw in bad.items():
            with self.subTest(name):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.make_closing(**kw).save()

    def test_one_active_closing_per_period_end(self):
        c = self.close('0')
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_closing(period_end=c.period_end).save()

    def test_line_rules_enforced_by_database(self):
        c = self.close('0')
        base = dict(closing=c, source=CASH, opening=0, expected=100,
                    counted=100, difference=0, reason='')
        base['source'] = 'X'  # not a duplicate of an existing line
        bad = {
            'duplicate source': dict(source=MTN),
            'negative counted': dict(source='X1', counted=-1,
                                     difference=-101, reason='r'),
            'wrong difference': dict(source='X2', difference=5, reason='r'),
            'difference without reason': dict(source='X3', counted=90,
                                              difference=-10),
        }
        for name, kw in bad.items():
            with self.subTest(name):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    ClosingLine(**{**base, **kw}).save()
