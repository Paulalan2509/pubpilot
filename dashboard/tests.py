from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction

from core.models import Notification, PubSetting
from core.notifications import (
    list_notifications,
    mark_all_read,
    mark_read,
    notify_owners,
    unread_count,
)
from finance.closing_services import close_day, reopen_closing, review_closing
from finance.services import approve_expense
from finance.tests import FinanceBase, K, CASH, MTN, ORANGE
from inventory.alerts import check_low_stock
from inventory.models import StockMovement
from sales import credit_math
from sales.credit_alerts import send_overdue_credit_alerts
from sales.credit_services import write_off_debt
from sales.models import Payment
from sales.payment_services import record_payment, refund_payment
from sales.services import complete_sale, void_sale
from sales.test_credit import CreditTestBase

from .services import (
    dashboard_summary,
    low_stock_products,
    resolve_period,
    review_queue,
)

N = Notification.Kind
D = Decimal


class DashBase(CreditTestBase, FinanceBase):

    def notes(self, kind=None, user=None):
        qs = Notification.objects.filter(
            pub=self.pub, recipient=user or self.owner)
        return qs.filter(kind=kind) if kind else qs

    def sell(self, qty='3', method=CASH, ref='', user=None, opener=None):
        sale = self.new_sale(user=opener)
        self.add(sale, qty=qty)
        record_payment(
            sale_id=sale.pk, user=self.cashier, method=method,
            amount=str(1000 * int(qty)), reference=ref,
        )
        return complete_sale(sale_id=sale.pk, user=user or self.cashier)

    def close(self, cash='0', mtn='0', orange='0', reasons=None, user=None):
        return close_day(
            pub_id=self.pub.pk, user=user or self.manager,
            counted={CASH: cash, MTN: mtn, ORANGE: orange}, reasons=reasons,
        )

    def summary(self, user=None, **kw):
        return dashboard_summary(
            pub_id=self.pub.pk, user=user or self.owner, **kw)


# ------------------------------------------------------------ notifications

class NotificationCoreTests(DashBase):

    def test_goes_to_owners_only_and_not_twice(self):
        with transaction.atomic():
            first = notify_owners(
                pub=self.pub, kind=N.SENSITIVE_ACTION, title='x',
                dedupe_key='k1')
            again = notify_owners(
                pub=self.pub, kind=N.SENSITIVE_ACTION, title='x',
                dedupe_key='k1')
        self.assertEqual(len(first), 1)
        self.assertEqual(again, [])
        self.assertEqual(self.notes().filter(dedupe_key='k1').count(), 1)
        for user in (self.manager, self.employee, self.other_owner):
            self.assertFalse(
                Notification.objects.filter(
                    recipient=user, dedupe_key='k1').exists())

    def test_inactive_owner_gets_nothing(self):
        self.pub.memberships.filter(user=self.owner).update(is_active=False)
        with transaction.atomic():
            sent = notify_owners(
                pub=self.pub, kind=N.CLOSING, title='x', dedupe_key='k2')
        self.assertEqual(sent, [])

    def test_must_be_inside_a_transaction(self):
        from django.db import connection
        # TestCase wraps in a transaction, so check the guard directly.
        with patch.object(connection, 'in_atomic_block', False):
            with self.assertRaises(RuntimeError):
                notify_owners(
                    pub=self.pub, kind=N.CLOSING, title='x', dedupe_key='k3')

    def test_database_rejects_duplicates_and_empty_keys(self):
        n = self.notes().first() or None
        with transaction.atomic():
            notify_owners(pub=self.pub, kind=N.CLOSING, title='x',
                          dedupe_key='k4')
        for key in ('k4', ''):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Notification.objects.create(
                    pub=self.pub, recipient=self.owner, kind=N.CLOSING,
                    title='dup', dedupe_key=key)

    def test_inbox_read_unread(self):
        with transaction.atomic():
            notify_owners(pub=self.pub, kind=N.CLOSING, title='a',
                          dedupe_key='a')
            notify_owners(pub=self.pub, kind=N.CLOSING, title='b',
                          dedupe_key='b')
        before = unread_count(pub_id=self.pub.pk, user=self.owner)
        note = self.notes().get(dedupe_key='a')
        mark_read(notification_id=note.pk, user=self.owner)
        self.assertEqual(
            unread_count(pub_id=self.pub.pk, user=self.owner), before - 1)
        unread = list_notifications(
            pub_id=self.pub.pk, user=self.owner, unread_only=True)
        self.assertNotIn(note.pk, [n.pk for n in unread])
        mark_all_read(pub_id=self.pub.pk, user=self.owner)
        self.assertEqual(unread_count(pub_id=self.pub.pk, user=self.owner), 0)

    def test_you_cannot_touch_someone_elses_notifications(self):
        with transaction.atomic():
            notify_owners(pub=self.pub, kind=N.CLOSING, title='a',
                          dedupe_key='a')
        note = self.notes().get(dedupe_key='a')
        with self.assertRaises(ValidationError):
            mark_read(notification_id=note.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            list_notifications(pub_id=self.pub.pk, user=self.outsider)
        with self.assertRaises(ValidationError):
            unread_count(pub_id=self.pub.pk, user=self.other_owner)
        self.assertEqual(list_notifications(
            pub_id=self.pub.pk, user=self.manager), [])


class AlertEventTests(DashBase):

    def test_pending_customer(self):
        self.assertTrue(
            self.notes(N.APPROVAL_NEEDED)
            .filter(dedupe_key__startswith='customer_pending').exists())

    def test_pending_expense_and_movement_but_not_approved_ones(self):
        self.spend(amount='1000')  # counts at once: no alert
        self.move(K.BANK_DEPOSIT, amount='5000')
        self.assertFalse(self.notes().filter(
            dedupe_key__startswith='expense_pending').exists())
        self.assertFalse(self.notes().filter(
            dedupe_key__startswith='movement_pending').exists())
        self.spend(amount='50000', reference='R')
        self.move(K.BANK_DEPOSIT, amount='50000')
        self.assertEqual(self.notes().filter(
            dedupe_key__startswith='expense_pending').count(), 1)
        self.assertEqual(self.notes().filter(
            dedupe_key__startswith='movement_pending').count(), 1)

    def test_owner_recorded_big_expense_needs_no_approval_alert(self):
        self.spend(user=self.owner, amount='50000', reference='R')
        self.assertFalse(self.notes().filter(
            dedupe_key__startswith='expense_pending').exists())

    def test_void_refund_credit_and_write_off(self):
        sale = self.sell('2')
        void_sale(sale_id=sale.pk, user=self.manager, reason='Mistake')
        self.assertTrue(self.notes().filter(
            dedupe_key=f'sale_voided:{sale.pk}').exists())

        open_sale = self.bill('2', paid='2000')
        payment = Payment.objects.get(sale=open_sale)
        refund_payment(payment_id=payment.pk, user=self.manager,
                       reason='Customer left')
        self.assertEqual(self.notes().filter(
            dedupe_key__startswith='refund:').count(), 1)

        credit = self.credit_bill('3')
        self.assertTrue(self.notes().filter(
            dedupe_key=f'credit_issued:{credit.pk}').exists())
        write_off_debt(sale_id=credit.pk, user=self.owner, reason='Lost')
        self.assertEqual(self.notes().filter(
            dedupe_key__startswith='write_off:').count(), 1)

    def test_closing_flagged_and_reopened(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        small = self.close('9500', reasons={CASH: 'x'})
        self.assertFalse(self.notes(N.CLOSING).filter(
            dedupe_key=f'closing_flagged:{small.pk}').exists())
        big = self.close('5000', reasons={CASH: 'Missing'})
        self.assertTrue(self.notes(N.CLOSING).filter(
            dedupe_key=f'closing_flagged:{big.pk}').exists())
        reopen_closing(closing_id=big.pk, user=self.owner, reason='Recount')
        self.assertTrue(self.notes(N.CLOSING).filter(
            dedupe_key=f'closing_reopened:{big.pk}').exists())

    def test_normal_sales_send_no_alert(self):
        before = self.notes().count()
        self.sell('1')
        self.assertEqual(self.notes().count(), before)

    def test_stock_submissions_alert_the_owner(self):
        from inventory.services import (
            create_stock_count, record_counted_quantity, submit_stock_count)
        count = create_stock_count(pub_id=self.pub.pk, user=self.manager)
        for item in count.items.all():
            record_counted_quantity(
                stock_count_id=count.pk, item_id=item.pk,
                quantity=item.expected_quantity, user=self.manager)
        submit_stock_count(stock_count_id=count.pk, user=self.manager)
        self.assertTrue(self.notes(N.APPROVAL_NEEDED).filter(
            dedupe_key__startswith=f'count_submitted:{count.pk}').exists())


class LowStockTests(DashBase):

    def setUp(self):
        super().setUp()
        self.beer.reorder_level = D('18')
        self.beer.save()

    def low(self):
        return self.notes(N.LOW_STOCK)

    def test_alert_when_a_sale_drops_stock_to_the_level(self):
        self.sell('1')            # 19 left: above the level
        self.assertEqual(self.low().count(), 0)
        self.sell('1')            # 18 left: at the level
        self.assertEqual(self.low().count(), 1)

    def test_no_repeat_until_restocked(self):
        self.sell('3')
        self.sell('1')
        self.sell('1')
        self.assertEqual(self.low().count(), 1)

    def test_alerts_again_after_restock_and_new_drop(self):
        self.sell('3')                                   # 17: alert
        StockMovement.objects.create(
            pub=self.pub, product=self.beer,
            movement_type='PURCHASE_RECEIPT', quantity_delta=D('20'),
            unit_cost=D('500'), created_by=self.owner,
            reference='Restock')
        self.balance.refresh_from_db()
        self.balance.quantity += 20
        self.balance.save()
        self.sell('1')                                   # 36: fine
        self.assertEqual(self.low().count(), 1)
        self.balance.refresh_from_db()
        self.balance.quantity = D('10')
        self.balance.save()
        with transaction.atomic():
            check_low_stock(self.pub)
        self.assertEqual(self.low().count(), 2)

    def test_products_without_a_level_or_with_alerts_off_are_ignored(self):
        self.beer.reorder_level = None
        self.beer.save()
        self.sell('5')
        self.assertEqual(self.low().count(), 0)
        self.beer.reorder_level = D('18')
        self.beer.save()
        PubSetting.objects.create(
            pub=self.pub, low_stock_alert_enabled=False)
        self.sell('1')
        self.assertEqual(self.low().count(), 0)

    def test_dashboard_lists_low_products_for_managers_and_owner(self):
        self.sell('5')
        for user in (self.owner, self.manager):
            with self.subTest(user=user.username):
                low = self.summary(user=user)['low_stock']
                self.assertEqual([p['name'] for p in low], ['Test Beer'])
        self.assertNotIn('low_stock', self.summary(user=self.employee))
        self.assertEqual(len(low_stock_products(self.pub)), 1)


class OverdueAlertTests(DashBase):

    def test_first_alert_then_weekly_and_never_twice(self):
        self.credit_bill('3')  # due in 14 days
        with transaction.atomic():
            self.assertEqual(send_overdue_credit_alerts(self.pub), [])
        def run(days):
            with self.at(days):
                return send_overdue_credit_alerts(self.pub)
        self.assertEqual(len(run(15)), 1)     # newly overdue
        self.assertEqual(len(run(15)), 0)     # same day again
        self.assertEqual(len(run(18)), 0)     # same week
        self.assertEqual(len(run(22)), 1)     # one week later
        self.assertEqual(len(run(22)), 0)
        self.assertEqual(self.notes(N.OVERDUE_CREDIT).count(), 2)

    def test_stops_when_paid(self):
        self.credit_bill('3')
        with self.at(15):
            send_overdue_credit_alerts(self.pub)
        self.repay('3000')
        with self.at(30):
            self.assertEqual(send_overdue_credit_alerts(self.pub), [])

    def test_command_runs_for_all_pubs(self):
        self.credit_bill('3')
        with self.at(20):
            call_command('send_overdue_credit_alerts')
        self.assertEqual(self.notes(N.OVERDUE_CREDIT).count(), 1)


# ---------------------------------------------------------------- dashboard

class PeriodTests(DashBase):

    def test_today_starts_at_midnight_without_a_closing(self):
        tz = ZoneInfo('Africa/Douala')
        now = datetime(2026, 5, 2, 15, 0, tzinfo=tz)
        with patch.object(credit_math, 'now', return_value=now):
            first, last, label = resolve_period(self.pub, 'today')
        self.assertEqual(first, datetime(2026, 5, 2, 0, 0, tzinfo=tz))
        self.assertEqual(last, now)

    def test_today_starts_at_the_last_closing(self):
        closing = self.close()
        first, _, _ = resolve_period(self.pub, 'today')
        self.assertEqual(first, closing.period_end)

    def test_whole_day_ranges_use_the_pub_timezone(self):
        tz = ZoneInfo('Africa/Douala')
        now = datetime(2026, 5, 10, 1, 0, tzinfo=tz)
        with patch.object(credit_math, 'now', return_value=now):
            y = resolve_period(self.pub, 'yesterday')
            w = resolve_period(self.pub, 'last_7_days')
            m = resolve_period(self.pub, 'last_30_days')
            c = resolve_period(self.pub, 'custom', date(2026, 5, 1),
                               date(2026, 5, 3))
        self.assertEqual(y[0], datetime(2026, 5, 9, tzinfo=tz))
        self.assertEqual(y[1], datetime(2026, 5, 10, tzinfo=tz))
        self.assertEqual(w[0], datetime(2026, 5, 4, tzinfo=tz))
        self.assertEqual(w[1], datetime(2026, 5, 11, tzinfo=tz))
        self.assertEqual(m[0], datetime(2026, 4, 11, tzinfo=tz))
        self.assertEqual(c[1], datetime(2026, 5, 4, tzinfo=tz))

    def test_bad_ranges(self):
        for args in [('nope',), ('custom',),
                     ('custom', date(2026, 5, 3), date(2026, 5, 1)),
                     ('custom', date(2020, 1, 1), date(2026, 1, 1))]:
            with self.subTest(args=args):
                with self.assertRaises(ValidationError):
                    resolve_period(self.pub, *args)


class DashboardFigureTests(DashBase):

    def test_owner_sees_the_whole_picture_and_it_matches_the_records(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.sell('3')                          # 3000 cash
        self.sell('2', MTN, 'MTN-1')            # 2000 MTN
        voided = self.sell('1')                 # 1000, then voided
        void_sale(sale_id=voided.pk, user=self.manager, reason='x')
        self.spend(amount='700', source=CASH)
        self.credit_bill('4')                   # 4000 on credit
        s = self.summary()
        self.assertEqual(s['sales_count'], 3)   # voided one excluded
        self.assertEqual(s['sales_total'], D('9000'))
        self.assertEqual(s['credit_issued'], D('4000'))
        self.assertEqual(s['credit_outstanding'], D('4000'))
        self.assertEqual(s['overdue_customers'], 0)
        self.assertEqual(s['expenses_total'], D('700'))
        self.assertEqual(s['expenses_by_source'], {CASH: D('700')})
        self.assertEqual(s['voided_count'], 1)
        self.assertEqual(s['payments_received_by_method'][MTN], D('2000'))
        # Voiding refunded the voided sale's payment.
        self.assertEqual(s['refunds_by_method'][CASH], D('1000'))
        self.assertEqual(s['repayments_received'], 0)
        # Cash expected: 10000 + 3000 + 1000 - 1000 refund - 700.
        self.assertEqual(s['cash_expected'][CASH], D('12300'))
        self.assertEqual(s['cash_expected'][MTN], D('2000'))
        self.assertIn('sale.voided', s['sensitive_actions'])
        self.assertEqual(s['open_bills'], 0)

    def test_repayments_are_separate_from_sales(self):
        self.credit_bill('3')
        self.repay('1000')
        s = self.summary()
        self.assertEqual(s['repayments_received'], D('1000'))
        self.assertEqual(s['sales_total'], D('3000'))
        self.assertEqual(s['credit_outstanding'], D('2000'))

    def test_overdue_customers_and_totals(self):
        self.credit_bill('3')
        with self.at(20):
            s = self.summary()
        self.assertEqual(s['overdue_customers'], 1)
        self.assertEqual(s['credit_overdue'], D('3000'))

    def test_open_bills_counted(self):
        self.bill('1')
        self.assertEqual(self.summary(user=self.manager)['open_bills'], 1)

    def test_closing_status_and_review_count(self):
        self.assertIsNone(self.summary()['closing']['last_closing_at'])
        self.move(K.OPENING_FLOAT, amount='10000')
        c = self.close('1000', reasons={CASH: 'Big gap'})
        s = self.summary()
        self.assertTrue(s['closing']['needs_review'])
        self.assertFalse(s['closing']['reviewed'])
        self.assertEqual(s['closing']['last_closing_at'], c.period_end)

    def test_other_days_do_not_leak_into_today(self):
        self.sell('2')
        self.close('2000')
        self.assertEqual(self.summary()['sales_count'], 0)
        self.assertEqual(self.summary(range_key='last_7_days')['sales_count'], 1)

    def test_pubs_are_isolated(self):
        self.sell('2')
        other = dashboard_summary(
            pub_id=self.other_pub.pk, user=self.other_owner)
        self.assertEqual(other['sales_count'], 0)
        self.assertEqual(other['credit_outstanding'], 0)

    def test_expense_is_not_counted_until_approved(self):
        e = self.spend(amount='50000', reference='R')
        self.assertEqual(self.summary()['expenses_total'], 0)
        approve_expense(expense_id=e.pk, user=self.owner)
        self.assertEqual(self.summary()['expenses_total'], D('50000'))


class RoleScopeTests(DashBase):

    def test_employee_sees_only_own_sales(self):
        self.sell('2')                                   # by employee
        self.sell('3', opener=self.manager)              # a manager's note
        s = self.summary(user=self.employee)
        self.assertEqual(s['sales_count'], 1)
        self.assertEqual(s['sales_total'], D('2000'))
        for key in ('credit_outstanding', 'expenses_total', 'cash_expected',
                    'open_bills', 'sensitive_actions', 'closing',
                    'payments_received_by_method'):
            self.assertNotIn(key, s)

    def test_manager_sees_sales_bills_stock_but_not_money_or_credit(self):
        s = self.summary(user=self.manager)
        for key in ('sales_total', 'open_bills', 'low_stock'):
            self.assertIn(key, s)
        for key in ('credit_outstanding', 'expenses_total', 'cash_expected',
                    'sensitive_actions', 'closing', 'review_count'):
            self.assertNotIn(key, s)

    def test_outsiders_and_inactive_members_are_refused(self):
        for user in (self.outsider, self.inactive, self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.summary(user=user)


class ReviewQueueTests(DashBase):

    def test_collects_everything_waiting_and_clears_when_acted_on(self):
        expense = self.spend(amount='50000', reference='R')
        self.move(K.BANK_DEPOSIT, amount='50000')
        self.move(K.OPENING_FLOAT, amount='5000')
        closing = self.close('100', reasons={CASH: 'Gap'})
        q = review_queue(pub_id=self.pub.pk, user=self.owner)
        self.assertEqual(len(q['expenses']), 1)
        self.assertEqual(len(q['movements']), 1)
        self.assertEqual(len(q['flagged_closings']), 1)
        self.assertEqual(len(q['customers']), 0)  # setUp approved it
        total = q['total']

        approve_expense(expense_id=expense.pk, user=self.owner)
        review_closing(closing_id=closing.pk, user=self.owner)
        q = review_queue(pub_id=self.pub.pk, user=self.owner)
        self.assertEqual(q['total'], total - 2)
        self.assertEqual(q['expenses'], [])
        self.assertEqual(q['flagged_closings'], [])
        self.assertEqual(self.summary()['review_count'], q['total'])

    def test_pending_customer_listed(self):
        from customers.services import register_customer
        register_customer(pub_id=self.pub.pk, user=self.employee,
                          name='Paul Test', phone='677000111')
        q = review_queue(pub_id=self.pub.pk, user=self.owner)
        self.assertEqual([c['name'] for c in q['customers']], ['Paul Test'])

    def test_owner_only(self):
        for user in (self.manager, self.employee, self.outsider,
                     self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    review_queue(pub_id=self.pub.pk, user=user)

    def test_closing_review_rules(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        flagged = self.close('100', reasons={CASH: 'Gap'})
        for user in (self.manager, self.employee):
            with self.assertRaises(ValidationError):
                review_closing(closing_id=flagged.pk, user=user)
        review_closing(closing_id=flagged.pk, user=self.owner)
        with self.assertRaises(ValidationError):
            review_closing(closing_id=flagged.pk, user=self.owner)
        clean = self.close('100')
        with self.assertRaises(ValidationError):
            review_closing(closing_id=clean.pk, user=self.owner)
