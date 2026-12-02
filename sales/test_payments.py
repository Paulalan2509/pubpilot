from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import AuditEvent
from inventory.models import StockMovement
from sales.models import Payment, Receipt, Sale
from sales.payment_services import (
    build_receipt,
    record_payment,
    refund_payment,
    render_receipt_text,
)
from sales.services import (
    _net_paid,
    add_sale_item,
    complete_sale,
    remove_sale_item,
    void_sale,
)
from sales.tests import SalesTestBase

CASH, MTN, ORANGE = 'CASH', 'MTN_MOMO', 'ORANGE_MOMO'


class PaymentTestBase(SalesTestBase):

    def bill(self, qty='5', user=None):
        """An open bill of `qty` bottles (1000 each)."""
        sale = self.new_sale(user)
        self.add(sale, qty=qty)
        sale.refresh_from_db()
        return sale

    def pay_with(self, sale, method=CASH, amount='5000', user=None, **kw):
        return record_payment(
            sale_id=sale.pk, user=user or self.employee,
            method=method, amount=amount, **kw,
        )


class RecordPaymentTests(PaymentTestBase):

    def test_any_member_can_record_exact_cash(self):
        for user in (self.employee, self.manager, self.owner):
            with self.subTest(user=user.username):
                sale = self.bill('1')
                p = self.pay_with(sale, amount='1000', user=user)
                self.assertEqual(p.kind, Payment.Kind.PAYMENT)
                self.assertEqual(p.amount, Decimal('1000'))
                self.assertEqual(p.amount_received, Decimal('1000'))
                self.assertEqual(p.change_given, Decimal('0'))
                self.assertEqual(p.created_by, user)

    def test_cash_records_amount_received_and_change(self):
        sale = self.bill('7')  # 7000
        p = self.pay_with(sale, amount='7000', amount_received='10000')
        self.assertEqual(p.amount, Decimal('7000'))
        self.assertEqual(p.amount_received, Decimal('10000'))
        self.assertEqual(p.change_given, Decimal('3000'))
        self.assertEqual(_net_paid(sale), Decimal('7000'))

    def test_cash_received_less_than_amount_rejected(self):
        sale = self.bill('5')
        with self.assertRaises(ValidationError):
            self.pay_with(sale, amount='5000', amount_received='4000')

    def test_mobile_money_needs_a_reference(self):
        sale = self.bill('5')
        for method in (MTN, ORANGE):
            for ref in ('', '   ', None):
                with self.subTest(method=method, ref=ref):
                    with self.assertRaises(ValidationError):
                        self.pay_with(sale, method, reference=ref)
        self.assertFalse(Payment.objects.exists())

    def test_mobile_money_reference_is_normalised_and_stored(self):
        sale = self.bill('5')
        p = self.pay_with(sale, MTN, reference='  mp123abc ')
        self.assertEqual(p.reference, 'MP123ABC')
        self.assertEqual(p.amount_received, p.amount)

    def test_mobile_money_must_be_exact(self):
        sale = self.bill('5')
        with self.assertRaises(ValidationError):
            self.pay_with(
                sale, MTN, amount='5000', amount_received='6000',
                reference='X1',
            )

    def test_a_confirmation_code_cannot_be_reused(self):
        a, b = self.bill('5'), self.bill('5')
        self.pay_with(a, MTN, reference='MP1')
        with self.assertRaises(ValidationError):
            self.pay_with(b, MTN, reference='mp1')
        # Same code on the other network is a different transaction.
        self.pay_with(b, ORANGE, reference='MP1')
        self.assertEqual(Payment.objects.count(), 2)

    def test_several_payments_by_different_methods_settle_a_bill(self):
        sale = self.bill('12')  # 12000
        self.pay_with(sale, CASH, '5000')
        self.pay_with(sale, MTN, '4000', reference='A1')
        self.pay_with(sale, ORANGE, '3000', reference='B1')
        self.assertEqual(_net_paid(sale), Decimal('12000'))
        self.assertEqual(sale.payments.count(), 3)

    def test_payment_cannot_exceed_balance_due(self):
        sale = self.bill('5')
        self.pay_with(sale, CASH, '3000')
        with self.assertRaises(ValidationError):
            self.pay_with(sale, CASH, '2500')
        self.assertEqual(_net_paid(sale), Decimal('3000'))

    def test_invalid_amounts_and_methods_rejected(self):
        sale = self.bill('5')
        for bad in ('0', '-5', 'abc', 'NaN', 'Infinity', '10.001'):
            with self.subTest(amount=bad):
                with self.assertRaises(ValidationError):
                    self.pay_with(sale, CASH, bad)
        with self.assertRaises(ValidationError):
            self.pay_with(sale, 'BITCOIN', '1000')
        self.assertFalse(Payment.objects.exists())

    def test_non_members_cannot_record_payments(self):
        sale = self.bill('5')
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.pay_with(sale, user=user)
        self.assertFalse(Payment.objects.exists())

    def test_payment_only_on_open_bills(self):
        sale = self.bill('1')
        self.pay_with(sale, amount='1000')
        complete_sale(sale_id=sale.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            self.pay_with(sale, amount='1')

    def test_empty_bill_cannot_take_payment(self):
        with self.assertRaises(ValidationError):
            self.pay_with(self.new_sale(), amount='100')

    def test_retry_with_same_key_does_not_double_charge(self):
        sale = self.bill('5')
        key = uuid4()
        a = self.pay_with(sale, CASH, '2000', idempotency_key=key)
        b = self.pay_with(sale, CASH, '2000', idempotency_key=key)
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(_net_paid(sale), Decimal('2000'))

    def test_key_cannot_be_reused_by_another_user_or_bill(self):
        sale, other = self.bill('5'), self.bill('5')
        key = uuid4()
        self.pay_with(sale, CASH, '1000', idempotency_key=key)
        with self.assertRaises(ValidationError):
            self.pay_with(
                sale, CASH, '1000', idempotency_key=key, user=self.manager,
            )
        with self.assertRaises(ValidationError):
            self.pay_with(other, CASH, '1000', idempotency_key=key)


class PaymentLocksItemsTests(PaymentTestBase):

    def test_items_cannot_change_once_money_has_been_taken(self):
        sale = self.bill('5')
        item = sale.items.get()
        self.pay_with(sale, amount='1000')
        with self.assertRaises(ValidationError):
            self.add(sale)
        with self.assertRaises(ValidationError):
            remove_sale_item(item_id=item.pk, user=self.employee)
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('5000'))

    def test_items_unlock_after_a_full_refund(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        refund_payment(
            payment_id=payment.pk, user=self.manager, reason='Wrong order',
        )
        self.assertEqual(_net_paid(sale), Decimal('0'))
        self.add(sale)  # no longer locked
        self.assertEqual(sale.items.count(), 2)


class CloseBillTests(PaymentTestBase):

    def test_unpaid_or_partly_paid_bill_cannot_be_closed(self):
        sale = self.bill('5')
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.employee)
        self.pay_with(sale, amount='4000')
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.employee)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.OPEN)
        self.assertEqual(self.stock(), Decimal('20.000'))
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(Receipt.objects.exists())

    def test_fully_paid_bill_closes_and_gets_a_receipt(self):
        sale = self.bill('5')
        self.pay_with(sale, CASH, '2000')
        self.pay_with(sale, MTN, '3000', reference='Z9')
        complete_sale(sale_id=sale.pk, user=self.employee)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.COMPLETED)
        self.assertEqual(sale.receipt.number, 1)
        self.assertEqual(sale.receipt.issued_by, self.employee)
        self.assertEqual(self.stock(), Decimal('15.000'))

    def test_receipt_numbers_are_sequential_per_pub(self):
        numbers = []
        for _ in range(3):
            sale = self.bill('1')
            self.pay_with(sale, amount='1000')
            complete_sale(sale_id=sale.pk, user=self.employee)
            numbers.append(sale.receipt.number)
        self.assertEqual(numbers, [1, 2, 3])

    def test_receipt_number_is_not_reused_after_a_void(self):
        first = self.bill('1')
        self.pay_with(first, amount='1000')
        complete_sale(sale_id=first.pk, user=self.employee)
        void_sale(sale_id=first.pk, user=self.manager, reason='Mistake')
        second = self.bill('1')
        self.pay_with(second, amount='1000')
        complete_sale(sale_id=second.pk, user=self.employee)
        first.refresh_from_db()
        self.assertEqual(first.receipt.number, 1)
        self.assertEqual(second.receipt.number, 2)

    def test_free_bill_needs_no_payment_but_still_gets_a_receipt(self):
        self.snack_unit.current_price = Decimal('0')
        self.snack_unit.save()
        sale = self.new_sale()
        self.add(sale, self.snack_unit, qty='1')
        complete_sale(sale_id=sale.pk, user=self.employee)
        sale.refresh_from_db()
        self.assertEqual(sale.receipt.number, 1)


class RefundTests(PaymentTestBase):

    def test_manager_refunds_by_the_same_method_with_reason(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, MTN, '5000', reference='R1')
        refund = refund_payment(
            payment_id=payment.pk, user=self.manager,
            reason='Customer changed mind', reference='ref-77',
        )
        self.assertEqual(refund.kind, Payment.Kind.REFUND)
        self.assertEqual(refund.method, MTN)
        self.assertEqual(refund.amount, Decimal('5000'))
        self.assertEqual(refund.refunded_payment, payment)
        self.assertEqual(refund.created_by, self.manager)
        self.assertEqual(refund.reason, 'Customer changed mind')
        self.assertEqual(_net_paid(sale), Decimal('0'))

    def test_employee_and_outsiders_cannot_refund(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        for user in (self.employee, self.outsider, self.other_owner,
                     self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    refund_payment(
                        payment_id=payment.pk, user=user, reason='x',
                    )
        self.assertEqual(_net_paid(sale), Decimal('5000'))

    def test_reason_is_required(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        for reason in ('', '  ', None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    refund_payment(
                        payment_id=payment.pk, user=self.manager,
                        reason=reason,
                    )

    def test_partial_refunds_cannot_exceed_the_payment(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        refund_payment(
            payment_id=payment.pk, user=self.manager,
            reason='Part', amount='2000',
        )
        self.assertEqual(_net_paid(sale), Decimal('3000'))
        with self.assertRaises(ValidationError):
            refund_payment(
                payment_id=payment.pk, user=self.manager,
                reason='Too much', amount='3500',
            )
        refund_payment(
            payment_id=payment.pk, user=self.manager, reason='Rest',
        )
        self.assertEqual(_net_paid(sale), Decimal('0'))
        with self.assertRaises(ValidationError):
            refund_payment(
                payment_id=payment.pk, user=self.manager, reason='Again',
            )

    def test_a_refund_cannot_be_refunded(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        refund = refund_payment(
            payment_id=payment.pk, user=self.manager, reason='x',
        )
        with self.assertRaises(ValidationError):
            refund_payment(
                payment_id=refund.pk, user=self.manager, reason='x',
            )

    def test_completed_sales_are_refunded_by_voiding_not_directly(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        complete_sale(sale_id=sale.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            refund_payment(
                payment_id=payment.pk, user=self.manager, reason='x',
            )

    def test_refund_is_audited(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        refund_payment(
            payment_id=payment.pk, user=self.manager,
            reason='Wrong order', amount='1500',
        )
        e = AuditEvent.objects.get(action='payment.refunded')
        self.assertEqual(e.actor, self.manager)
        self.assertEqual(e.reason, 'Wrong order')
        self.assertEqual(Decimal(e.before['net_paid']), Decimal('5000'))
        self.assertEqual(Decimal(e.after['net_paid']), Decimal('3500'))

    def test_unknown_payment_rejected(self):
        with self.assertRaises(ValidationError):
            refund_payment(
                payment_id=uuid4(), user=self.manager, reason='x',
            )


class VoidPaidSaleTests(PaymentTestBase):

    def paid_and_closed(self):
        sale = self.bill('10')  # 10 000
        self.pay_with(sale, CASH, '4000', amount_received='5000')
        self.pay_with(sale, MTN, '6000', reference='V1')
        complete_sale(sale_id=sale.pk, user=self.employee)
        return sale

    def test_void_refunds_every_payment_by_its_own_method(self):
        sale = self.paid_and_closed()
        void_sale(sale_id=sale.pk, user=self.manager, reason='Wrong table')
        refunds = list(sale.payments.filter(kind=Payment.Kind.REFUND))
        self.assertEqual(
            {(r.method, r.amount) for r in refunds},
            {(CASH, Decimal('4000')), (MTN, Decimal('6000'))},
        )
        for r in refunds:
            self.assertEqual(r.created_by, self.manager)
            self.assertIn('Wrong table', r.reason)
        self.assertEqual(_net_paid(sale), Decimal('0'))
        self.assertEqual(self.stock(), Decimal('20.000'))

    def test_void_audit_lists_the_refunds(self):
        sale = self.paid_and_closed()
        void_sale(sale_id=sale.pk, user=self.owner, reason='Fraud check')
        e = AuditEvent.objects.get(action='sale.voided')
        methods = {r['method'] for r in e.after['refunded']}
        self.assertEqual(methods, {CASH, MTN})

    def test_void_after_a_partial_refund_only_refunds_the_rest(self):
        sale = self.bill('5')
        payment = self.pay_with(sale, amount='5000')
        refund_payment(
            payment_id=payment.pk, user=self.manager,
            reason='Part', amount='1000',
        )
        self.pay_with(sale, amount='1000')  # settle again before closing
        complete_sale(sale_id=sale.pk, user=self.employee)
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        self.assertEqual(_net_paid(sale), Decimal('0'))

    def test_a_rejected_void_refunds_nothing(self):
        sale = self.paid_and_closed()
        with self.assertRaises(ValidationError):
            void_sale(sale_id=sale.pk, user=self.employee, reason='x')
        self.assertEqual(_net_paid(sale), Decimal('10000'))
        self.assertFalse(
            sale.payments.filter(kind=Payment.Kind.REFUND).exists()
        )


class ReceiptContentTests(PaymentTestBase):

    def closed_bill(self):
        sale = self.bill('7')  # 7000
        self.pay_with(sale, CASH, '4000', amount_received='5000')
        self.pay_with(sale, ORANGE, '3000', reference='om-55')
        self.pub.name = 'Cave Des Honorables'
        self.pub.address = 'Douala'
        self.pub.phone_number = '699000000'
        self.pub.save()
        sale.table_name = 'Table 3'
        sale.save()
        complete_sale(sale_id=sale.pk, user=self.employee)
        return sale

    def test_receipt_data_is_complete(self):
        sale = self.closed_bill()
        r = build_receipt(sale_id=sale.pk, user=self.employee)
        self.assertEqual(r['pub_name'], 'Cave Des Honorables')
        self.assertEqual(r['receipt_number'], 1)
        self.assertEqual(r['total'], Decimal('7000.00'))
        self.assertEqual(r['served_by'], 'employee')
        self.assertEqual(r['items'][0]['name'], 'Test Beer')
        self.assertEqual(len(r['payments']), 2)
        self.assertEqual(r['payments'][0]['change'], Decimal('1000'))

    def test_whatsapp_text_contains_the_key_facts(self):
        sale = self.closed_bill()
        text = render_receipt_text(
            build_receipt(sale_id=sale.pk, user=self.manager)
        )
        for expected in (
            'Cave Des Honorables', 'Reçu n° 1', 'Table : Table 3',
            '7 x Test Beer', 'TOTAL : 7 000 XAF', 'Espèces : 4 000 XAF',
            'Orange Money : 3 000 XAF (réf. OM-55)',
            'Monnaie rendue : 1 000 XAF', 'Merci',
        ):
            self.assertIn(expected, text)

    def test_voided_receipt_is_marked_and_shows_refunds(self):
        sale = self.closed_bill()
        void_sale(sale_id=sale.pk, user=self.manager, reason='x')
        text = render_receipt_text(
            build_receipt(sale_id=sale.pk, user=self.manager)
        )
        self.assertIn('VENTE ANNULÉE', text)
        self.assertIn('Remboursé (Espèces) : -4 000 XAF', text)

    def test_receipt_needs_a_closed_bill_and_a_member(self):
        open_bill = self.bill('1')
        with self.assertRaises(ValidationError):
            build_receipt(sale_id=open_bill.pk, user=self.employee)
        sale = self.closed_bill()
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    build_receipt(sale_id=sale.pk, user=user)
        with self.assertRaises(ValidationError):
            build_receipt(sale_id=uuid4(), user=self.employee)


class PaymentConstraintTests(PaymentTestBase):
    """The database must hold even if the services have a bug."""

    def raw(self, **overrides):
        sale = self.bill('5')
        data = dict(
            pub=self.pub, sale=sale, kind='PAYMENT', method=CASH,
            amount=Decimal('1000'), amount_received=Decimal('1000'),
            change_given=Decimal('0'), created_by=self.employee,
        )
        data.update(overrides)
        with transaction.atomic():
            return Payment.objects.create(**data)

    def test_database_rejects_bad_payments(self):
        cases = {
            'zero amount': dict(
                amount=Decimal('0'), amount_received=Decimal('0')),
            'received below amount': dict(amount_received=Decimal('500')),
            'wrong change': dict(
                amount_received=Decimal('1500'), change_given=Decimal('1')),
            'mobile without reference': dict(method=MTN),
            'mobile over-tendered': dict(
                method=MTN, reference='X', amount_received=Decimal('2000'),
                change_given=Decimal('1000')),
            'refund without reason': dict(kind='REFUND'),
        }
        for label, overrides in cases.items():
            with self.subTest(label):
                with self.assertRaises(IntegrityError):
                    self.raw(**overrides)

    def test_database_rejects_duplicate_references_and_receipts(self):
        self.raw(method=MTN, reference='DUP')
        with self.assertRaises(IntegrityError):
            self.raw(method=MTN, reference='DUP')
        sale = self.bill('1')
        self.pay_with(sale, amount='1000')
        complete_sale(sale_id=sale.pk, user=self.employee)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Receipt.objects.create(
                    pub=self.pub, sale=self.bill('1'),
                    number=sale.receipt.number,
                )