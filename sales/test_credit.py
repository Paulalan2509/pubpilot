from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import AuditEvent
from customers.models import Customer
from customers.services import (
    approve_customer,
    block_customer,
    register_customer,
    set_credit_terms,
)
from inventory.models import StockMovement
from sales import credit_math
from sales.credit_services import (
    complete_sale_on_credit,
    customer_statement,
    record_repayment,
    set_sale_customer,
    write_off_debt,
)
from sales.models import CreditWriteOff, Payment, Receipt, Sale
from sales.payment_services import (
    build_receipt,
    record_payment,
    render_receipt_text,
)
from sales.services import _net_paid, complete_sale, void_sale
from sales.tests import SalesTestBase

CASH, MTN = 'CASH', 'MTN_MOMO'


class CreditTestBase(SalesTestBase):

    def setUp(self):
        super().setUp()
        customer = register_customer(
            pub_id=self.pub.pk, user=self.employee,
            name='Jean Dupont', phone='699123456',
        )
        self.customer = approve_customer(
            customer_id=customer.pk, user=self.owner,
            credit_limit='50000', credit_term_days=14,
        )

    # helpers
    def bill(self, qty='3', paid=None):
        sale = self.new_sale()
        self.add(sale, qty=qty)
        if paid:
            record_payment(
                sale_id=sale.pk, user=self.employee,
                method=CASH, amount=paid,
            )
        sale.refresh_from_db()
        return sale

    def on_credit(self, sale, user=None, customer=None):
        return complete_sale_on_credit(
            sale_id=sale.pk,
            customer_id=(customer or self.customer).pk,
            user=user or self.manager,
        )

    def credit_bill(self, qty='3', paid=None):
        return self.on_credit(self.bill(qty, paid))

    def repay(self, amount, method=CASH, user=None, customer=None, **kw):
        return record_repayment(
            customer_id=(customer or self.customer).pk,
            user=user or self.employee, method=method,
            amount=amount, **kw,
        )

    def owed(self):
        return credit_math.customer_position(self.customer)['outstanding']

    def at(self, days):
        return patch(
            'sales.credit_math.now',
            return_value=timezone.now() + timedelta(days=days),
        )

    def set_limit(self, limit):
        set_credit_terms(
            customer_id=self.customer.pk, user=self.owner,
            reason='test', credit_limit=limit,
        )
        self.customer.refresh_from_db()


class CreditSaleTests(CreditTestBase):

    def test_manager_and_owner_can_sell_on_credit_and_employee_cannot(self):
        for user in (self.manager, self.owner):
            with self.subTest(user=user.username):
                sale = self.on_credit(self.bill('1'), user=user)
                self.assertEqual(sale.status, Sale.Status.COMPLETED)

        bill = self.bill('1')
        stock_before = self.stock()
        for user in (self.employee, self.outsider, self.other_owner,
                     self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.on_credit(bill, user=user)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Sale.Status.OPEN)
        self.assertEqual(self.stock(), stock_before)

    def test_unpaid_bill_becomes_the_customers_debt(self):
        bill = self.bill('3')  # 3000
        sale = self.on_credit(bill)
        sale.refresh_from_db()
        self.assertEqual(sale.customer, self.customer)
        self.assertEqual(sale.customer_name, 'Jean Dupont')
        self.assertEqual(sale.credit_amount, Decimal('3000.00'))
        self.assertEqual(
            sale.due_date,
            credit_math.pub_today(self.pub) + timedelta(days=14),
        )
        self.assertEqual(self.owed(), Decimal('3000.00'))
        self.assertEqual(self.stock(), Decimal('17.000'))
        self.assertEqual(sale.receipt.number, 1)
        e = AuditEvent.objects.get(action='sale.credit_issued')
        self.assertEqual(e.actor, self.manager)
        self.assertEqual(Decimal(e.after['credit_amount']), Decimal('3000'))

    def test_part_paid_bill_only_puts_the_rest_on_credit(self):
        sale = self.on_credit(self.bill('5', paid='2000'))
        sale.refresh_from_db()
        self.assertEqual(sale.credit_amount, Decimal('3000.00'))
        self.assertEqual(self.owed(), Decimal('3000.00'))

    def test_fully_paid_bill_creates_no_debt(self):
        sale = self.on_credit(self.bill('2', paid='2000'))
        sale.refresh_from_db()
        self.assertEqual(sale.credit_amount, Decimal('0'))
        self.assertIsNone(sale.due_date)
        self.assertEqual(self.owed(), Decimal('0'))
        self.assertFalse(AuditEvent.objects.filter(
            action='sale.credit_issued').exists())

    def test_normal_close_still_requires_full_payment(self):
        bill = self.bill('3')
        set_sale_customer(
            sale_id=bill.pk, customer_id=self.customer.pk,
            user=self.employee,
        )
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=bill.pk, user=self.manager)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Sale.Status.OPEN)

    def test_credit_cannot_exceed_the_limit(self):
        self.set_limit('6000')
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('7'))          # 7000 > 6000
        self.on_credit(self.bill('6'))              # exactly 6000: allowed
        self.assertEqual(self.owed(), Decimal('6000.00'))

    def test_limit_counts_everything_already_owed(self):
        self.set_limit('6000')
        self.on_credit(self.bill('4'))              # owes 4000
        over = self.bill('3')
        with self.assertRaises(ValidationError):
            self.on_credit(over)                    # 4000 + 3000 > 6000
        over.refresh_from_db()
        self.assertEqual(over.status, Sale.Status.OPEN)
        self.on_credit(self.bill('2'))              # 4000 + 2000 = limit
        self.assertEqual(self.owed(), Decimal('6000.00'))

    def test_a_failed_credit_sale_changes_nothing(self):
        self.set_limit('1000')
        bill = self.bill('3')
        with self.assertRaises(ValidationError):
            self.on_credit(bill)
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(Receipt.objects.exists())

    def test_zero_limit_means_no_credit(self):
        self.set_limit('0')
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('1'))

    def test_pending_blocked_and_foreign_customers_get_no_credit(self):
        pending = register_customer(
            pub_id=self.pub.pk, user=self.employee,
            name='New', phone='677000111',
        )
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('1'), customer=pending)

        block_customer(
            customer_id=self.customer.pk, user=self.owner, reason='x',
        )
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('1'))

        foreign = register_customer(
            pub_id=self.other_pub.pk, user=self.other_owner,
            name='Foreign', phone='677000999',
        )
        foreign = approve_customer(
            customer_id=foreign.pk, user=self.other_owner,
            credit_limit='99999',
        )
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('1'), customer=foreign)

        with self.assertRaises(ValidationError):
            complete_sale_on_credit(
                sale_id=self.bill('1').pk, customer_id=uuid4(),
                user=self.manager,
            )

    def test_insufficient_stock_blocks_a_credit_sale_too(self):
        bill = self.bill('1')
        self.add(bill, self.beer_crate, qty='1')   # needs 25 bottles, 20 in stock
        with self.assertRaises(ValidationError):
            self.on_credit(bill)
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assertEqual(self.owed(), Decimal('0'))


class OverdueTests(CreditTestBase):

    def test_debt_is_not_overdue_until_after_the_due_date(self):
        self.credit_bill('3')
        with self.at(14):                       # due today: not overdue
            self.assertEqual(
                credit_math.customer_position(self.customer)['overdue'],
                Decimal('0'),
            )
            self.credit_bill('1')
        with self.at(15):                       # day after: overdue
            self.assertEqual(
                credit_math.customer_position(self.customer)['overdue'],
                Decimal('3000.00'),
            )

    def test_overdue_debt_blocks_new_credit_until_it_is_paid(self):
        self.credit_bill('3')
        later = self.bill('1')
        with self.at(15):
            with self.assertRaises(ValidationError):
                self.on_credit(later)
        later.refresh_from_db()
        self.assertEqual(later.status, Sale.Status.OPEN)

        self.repay('3000')
        with self.at(15):
            self.on_credit(later)               # allowed again
        self.assertEqual(self.owed(), Decimal('1000.00'))

    def test_overdue_is_judged_per_bill_not_per_customer_total(self):
        self.credit_bill('3')                   # due in 14 days
        with self.at(10):
            self.credit_bill('2')               # due in 24 days
        self.repay('3000')                      # oldest paid off
        with self.at(16):                       # first bill's date passed,
            position = credit_math.customer_position(self.customer)
        self.assertEqual(position['overdue'], Decimal('0'))
        self.assertEqual(position['outstanding'], Decimal('2000.00'))

    def test_each_customers_own_term_sets_their_due_date(self):
        set_credit_terms(
            customer_id=self.customer.pk, user=self.owner, reason='x',
            credit_term_days=7,
        )
        self.customer.refresh_from_db()
        sale = self.credit_bill('1')
        sale.refresh_from_db()
        self.assertEqual(
            sale.due_date,
            credit_math.pub_today(self.pub) + timedelta(days=7),
        )


class RepaymentTests(CreditTestBase):

    def two_bills(self):
        a = self.credit_bill('3')               # 3000, oldest
        with self.at(1):
            b = self.credit_bill('4')           # 4000
        return a, b

    def test_repayment_pays_the_oldest_bill_first(self):
        a, b = self.two_bills()
        rows = self.repay('5000')
        self.assertEqual([r.sale_id for r in rows], [a.pk, b.pk])
        self.assertEqual([r.amount for r in rows],
                         [Decimal('3000.00'), Decimal('2000.00')])
        self.assertEqual(credit_math.sale_balance(a), Decimal('0'))
        self.assertEqual(credit_math.sale_balance(b), Decimal('2000.00'))
        self.assertEqual(self.owed(), Decimal('2000.00'))

    def test_repayment_is_not_a_new_sale_and_moves_no_stock(self):
        self.two_bills()
        sales, movements, stock = (
            Sale.objects.count(), StockMovement.objects.count(),
            self.stock(),
        )
        self.repay('1000')
        self.assertEqual(Sale.objects.count(), sales)
        self.assertEqual(StockMovement.objects.count(), movements)
        self.assertEqual(self.stock(), stock)

    def test_several_partial_repayments_clear_the_debt(self):
        self.credit_bill('3')
        for amount in ('1000', '1500', '500'):
            self.repay(amount)
        self.assertEqual(self.owed(), Decimal('0'))
        self.assertFalse(credit_math.open_debts(self.customer))

    def test_cash_repayment_records_change_once_on_the_last_row(self):
        self.two_bills()
        rows = self.repay('5000', amount_received='6000')
        self.assertEqual(sum(r.change_given for r in rows), Decimal('1000'))
        self.assertEqual(rows[0].change_given, Decimal('0'))
        self.assertEqual(rows[-1].change_given, Decimal('1000'))
        self.assertEqual(
            sum(r.amount_received for r in rows), Decimal('6000'))
        self.assertEqual(self.owed(), Decimal('2000.00'))

    def test_mobile_repayment_needs_a_reference_used_once_only(self):
        self.two_bills()
        with self.assertRaises(ValidationError):
            self.repay('1000', MTN)
        rows = self.repay('5000', MTN, reference='mm-1')
        self.assertEqual(rows[0].reference, 'MM-1')
        self.assertEqual(rows[1].reference, '')
        self.assertEqual(len({r.settlement for r in rows}), 1)
        with self.assertRaises(ValidationError):
            self.repay('1000', MTN, reference='MM-1')
        # The same code cannot be reused for an ordinary payment either.
        other = self.bill('1')
        with self.assertRaises(ValidationError):
            record_payment(
                sale_id=other.pk, user=self.employee, method=MTN,
                amount='1000', reference='MM-1',
            )

    def test_cannot_repay_more_than_is_owed_or_when_nothing_is_owed(self):
        with self.assertRaises(ValidationError):
            self.repay('100')                   # owes nothing yet
        self.credit_bill('3')
        with self.assertRaises(ValidationError):
            self.repay('3001')
        self.assertEqual(self.owed(), Decimal('3000.00'))

    def test_invalid_input_and_non_members_rejected(self):
        self.credit_bill('3')
        for bad in ('0', '-5', 'abc', 'NaN', '10.001'):
            with self.subTest(amount=bad):
                with self.assertRaises(ValidationError):
                    self.repay(bad)
        with self.assertRaises(ValidationError):
            self.repay('1000', method='BITCOIN')
        with self.assertRaises(ValidationError):
            self.repay('1000', amount_received='500')
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.repay('1000', user=user)
        self.assertEqual(self.owed(), Decimal('3000.00'))

    def test_any_member_can_record_a_repayment(self):
        self.credit_bill('3')
        for user in (self.employee, self.manager, self.owner):
            self.repay('1000', user=user)
        self.assertEqual(self.owed(), Decimal('0'))

    def test_retry_with_same_key_does_not_pay_twice(self):
        self.credit_bill('3')
        key = uuid4()
        first = self.repay('1000', idempotency_key=key)
        again = self.repay('1000', idempotency_key=key)
        self.assertEqual([r.pk for r in first], [r.pk for r in again])
        self.assertEqual(self.owed(), Decimal('2000.00'))
        with self.assertRaises(ValidationError):
            self.repay('1000', idempotency_key=key, user=self.manager)

    def test_repayment_restores_available_credit(self):
        self.set_limit('6000')
        self.credit_bill('6')
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('1'))
        self.repay('2000')
        self.on_credit(self.bill('2'))
        self.assertEqual(self.owed(), Decimal('6000.00'))


class WriteOffTests(CreditTestBase):

    def test_owner_writes_off_part_then_the_rest_with_audit(self):
        sale = self.credit_bill('3')
        write_off_debt(
            sale_id=sale.pk, user=self.owner, reason='Hardship',
            amount='1000',
        )
        self.assertEqual(self.owed(), Decimal('2000.00'))
        entry = write_off_debt(
            sale_id=sale.pk, user=self.owner, reason='Closed account',
        )
        self.assertEqual(entry.amount, Decimal('2000.00'))
        self.assertEqual(self.owed(), Decimal('0'))
        events = AuditEvent.objects.filter(action='credit.written_off')
        self.assertEqual(events.count(), 2)
        self.assertEqual(
            {e.reason for e in events}, {'Hardship', 'Closed account'})
        with self.assertRaises(ValidationError):
            write_off_debt(sale_id=sale.pk, user=self.owner, reason='x')

    def test_only_the_owner_can_write_off(self):
        sale = self.credit_bill('3')
        for user in (self.manager, self.employee, self.outsider,
                     self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    write_off_debt(
                        sale_id=sale.pk, user=user, reason='x',
                    )
        self.assertFalse(CreditWriteOff.objects.exists())
        self.assertEqual(self.owed(), Decimal('3000.00'))

    def test_reason_required_and_amount_capped(self):
        sale = self.credit_bill('3')
        for reason in ('', '  ', None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    write_off_debt(
                        sale_id=sale.pk,
                        user=self.owner, reason=reason,
                    )
        for bad in ('0', '-1', '3000.01', 'abc'):
            with self.subTest(amount=bad):
                with self.assertRaises(ValidationError):
                    write_off_debt(
                        sale_id=sale.pk, user=self.owner,
                        reason='x', amount=bad,
                    )

    def test_only_unpaid_credit_sales_can_be_written_off(self):
        cash_sale = self.new_sale()
        self.add(cash_sale)
        self.pay(cash_sale)
        complete_sale(sale_id=cash_sale.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            write_off_debt(sale_id=cash_sale.pk, user=self.owner, reason='x')
        with self.assertRaises(ValidationError):
            write_off_debt(sale_id=uuid4(), user=self.owner, reason='x')

    def test_written_off_debt_no_longer_blocks_credit(self):
        sale = self.credit_bill('3')
        later = self.bill('1')
        with self.at(15):
            with self.assertRaises(ValidationError):
                self.on_credit(later)
        write_off_debt(sale_id=sale.pk, user=self.owner, reason='Forgiven')
        with self.at(15):
            self.on_credit(later)


class VoidCreditSaleTests(CreditTestBase):

    def test_voiding_a_credit_sale_cancels_the_debt_and_returns_stock(self):
        sale = self.credit_bill('3')
        self.assertEqual(self.owed(), Decimal('3000.00'))
        void_sale(sale_id=sale.pk, user=self.manager, reason='Wrong order')
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.VOIDED)
        self.assertEqual(self.owed(), Decimal('0'))
        self.assertEqual(self.stock(), Decimal('20.000'))
        e = AuditEvent.objects.get(action='sale.voided')
        self.assertEqual(Decimal(e.before['credit_amount']), Decimal('3000'))

    def test_repayments_already_made_are_refunded_by_the_same_method(self):
        sale = self.credit_bill('3')
        self.repay('1000')
        self.repay('1500', MTN, reference='R-1')
        void_sale(sale_id=sale.pk, user=self.owner, reason='Cancelled')
        refunds = Payment.objects.filter(
            sale=sale, kind=Payment.Kind.REFUND)
        self.assertEqual(
            {(r.method, r.amount) for r in refunds},
            {(CASH, Decimal('1000.00')), (MTN, Decimal('1500.00'))},
        )
        self.assertEqual(_net_paid(sale), Decimal('0'))
        self.assertEqual(self.owed(), Decimal('0'))

    def test_employee_cannot_void_a_credit_sale(self):
        sale = self.credit_bill('3')
        with self.assertRaises(ValidationError):
            void_sale(sale_id=sale.pk, user=self.employee, reason='x')
        self.assertEqual(self.owed(), Decimal('3000.00'))

    def test_a_voided_sale_frees_the_limit(self):
        self.set_limit('3000')
        sale = self.credit_bill('3')
        with self.assertRaises(ValidationError):
            self.on_credit(self.bill('1'))
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        self.on_credit(self.bill('3'))


class StatementAndReceiptTests(CreditTestBase):

    def test_statement_explains_the_balance(self):
        a = self.credit_bill('3')
        with self.at(1):
            self.credit_bill('4')
        self.repay('1000')
        st = customer_statement(
            customer_id=self.customer.pk, user=self.employee)
        self.assertEqual(st['credit_limit'], Decimal('50000'))
        self.assertEqual(st['outstanding'], Decimal('6000.00'))
        self.assertEqual(st['available_credit'], Decimal('44000.00'))
        self.assertEqual(st['overdue'], Decimal('0'))
        self.assertEqual(
            [(b['bill_number'], b['balance']) for b in st['bills']],
            [(a.number, Decimal('2000.00')), (a.number + 1,
                                              Decimal('4000.00'))],
        )

    def test_statement_shows_overdue_and_needs_membership(self):
        self.credit_bill('3')
        with self.at(20):
            st = customer_statement(
                customer_id=self.customer.pk, user=self.manager)
        self.assertEqual(st['overdue'], Decimal('3000.00'))
        self.assertTrue(st['bills'][0]['overdue'])
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    customer_statement(
                        customer_id=self.customer.pk, user=user)
        with self.assertRaises(ValidationError):
            customer_statement(customer_id=uuid4(), user=self.owner)

    def test_available_credit_never_goes_negative_after_a_limit_cut(self):
        self.credit_bill('5')
        self.set_limit('1000')
        st = customer_statement(
            customer_id=self.customer.pk, user=self.owner)
        self.assertEqual(st['available_credit'], Decimal('0'))

    def test_credit_receipt_shows_the_debt_and_due_date_not_repayments(self):
        sale = self.credit_bill('5', paid='2000')
        self.repay('1000')
        data = build_receipt(sale_id=sale.pk, user=self.employee)
        self.assertEqual(data['credit_amount'], Decimal('3000.00'))
        self.assertEqual(len(data['payments']), 1)   # only the 2000 at sale
        text = render_receipt_text(data)
        self.assertIn('Client : Jean Dupont', text)
        self.assertIn('À crédit : 3 000 XAF', text)
        self.assertIn(data['due_date'].strftime('%d/%m/%Y'), text)


class SaleCustomerTests(CreditTestBase):

    def test_any_member_can_attach_a_customer_to_an_open_bill(self):
        for user in (self.employee, self.manager, self.owner):
            bill = self.bill('1')
            set_sale_customer(
                sale_id=bill.pk, customer_id=self.customer.pk, user=user)
            bill.refresh_from_db()
            self.assertEqual(bill.customer, self.customer)
            self.assertEqual(bill.customer_name, 'Jean Dupont')

    def test_attach_rules(self):
        bill = self.bill('1')
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    set_sale_customer(
                        sale_id=bill.pk, customer_id=self.customer.pk,
                        user=user)
        foreign = register_customer(
            pub_id=self.other_pub.pk, user=self.other_owner,
            name='F', phone='677000888')
        with self.assertRaises(ValidationError):
            set_sale_customer(
                sale_id=bill.pk, customer_id=foreign.pk, user=self.employee)
        self.pay(bill)
        complete_sale(sale_id=bill.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            set_sale_customer(
                sale_id=bill.pk, customer_id=self.customer.pk,
                user=self.employee)


class CreditConstraintTests(CreditTestBase):
    """The database must hold even if the services have a bug."""

    def test_database_rejects_credit_without_customer_or_due_date(self):
        sale = self.new_sale()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Sale.objects.filter(pk=sale.pk).update(
                    credit_amount=Decimal('100'))
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Sale.objects.filter(pk=sale.pk).update(
                    credit_amount=Decimal('100'), customer=self.customer)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Sale.objects.filter(pk=sale.pk).update(
                    credit_amount=Decimal('-1'))

    def test_database_rejects_bad_write_offs(self):
        sale = self.credit_bill('3')
        good = dict(
            pub=self.pub, customer=self.customer, sale=sale,
            amount=Decimal('1'), reason='x', written_off_by=self.owner)
        for label, change in (
            ('zero amount', dict(amount=Decimal('0'))),
            ('blank reason', dict(reason='')),
        ):
            with self.subTest(label):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        CreditWriteOff.objects.create(**{**good, **change})

    def test_mobile_payment_without_reference_only_allowed_in_a_repayment(self):
        sale = self.credit_bill('3')
        base = dict(
            pub=self.pub, sale=sale, kind='PAYMENT', method=MTN,
            amount=Decimal('100'), amount_received=Decimal('100'),
            change_given=Decimal('0'), created_by=self.employee)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Payment.objects.create(**base)
        with transaction.atomic():
            Payment.objects.create(**base, settlement=uuid4())