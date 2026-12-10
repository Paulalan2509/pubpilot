"""
The waitress / cashier flow: order slips, the provisional invoice,
and the rule that only the till takes payment.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError

from core.models import AuditEvent
from sales.models import OrderSlip, Payment, Sale
from sales.order_services import (
    NOTE_STATUS_LABELS,
    note_status,
    pending_slips,
    print_slip,
    provisional_invoice,
    render_provisional_text,
    render_slip_text,
    send_order,
)
from sales.payment_services import build_receipt, record_payment
from sales.services import (
    cancel_open_sale,
    complete_sale,
    remove_sale_item,
)

from .tests import SalesTestBase


class OrderBase(SalesTestBase):

    def waitress_note(self, items=2, table='T4'):
        sale = self.new_sale(user=self.employee, table_name=table)
        for _ in range(items):
            self.add(sale, user=self.employee)
        sale.refresh_from_db()
        return sale

    def pay(self, sale, user=None, method='CASH', amount=None, **kw):
        sale.refresh_from_db()
        return record_payment(
            sale_id=sale.pk, user=user or self.cashier, method=method,
            amount=amount if amount is not None else sale.total_amount, **kw,
        )

    def audit(self, action):
        return AuditEvent.objects.filter(pub=self.pub, action=action)


class TillRoleTests(OrderBase):

    def test_waitress_cannot_take_payment_or_close(self):
        sale = self.waitress_note()
        with self.assertRaises(ValidationError):
            self.pay(sale, user=self.employee)
        self.pay(sale)
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.employee)
        self.assertEqual(Payment.objects.filter(sale=sale).count(), 1)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.OPEN)

    def test_cashier_manager_and_owner_can_take_payment_and_close(self):
        for user in (self.cashier, self.manager, self.owner):
            with self.subTest(user=user.username):
                sale = self.waitress_note(items=1)
                self.pay(sale, user=user)
                done = complete_sale(sale_id=sale.pk, user=user)
                self.assertEqual(done.status, Sale.Status.COMPLETED)
                self.assertEqual(done.completed_by, user)

    def test_outsider_and_inactive_cannot_pay(self):
        sale = self.waitress_note(items=1)
        for user in (self.outsider, self.inactive, self.other_owner):
            with self.subTest(user=user.username), \
                    self.assertRaises(ValidationError):
                self.pay(sale, user=user)

    def test_waitress_only_works_on_her_own_note(self):
        sale = self.new_sale(user=self.manager)
        with self.assertRaises(ValidationError):
            self.add(sale, user=self.employee)
        mine = self.waitress_note(items=1)
        item = mine.items.first()
        other = self.make_waitress('other_waitress')
        with self.assertRaises(ValidationError):
            remove_sale_item(item_id=item.pk, user=other)
        with self.assertRaises(ValidationError):
            send_order(sale_id=mine.pk, user=other)

    def make_waitress(self, name):
        from django.contrib.auth import get_user_model
        from accounts.models import PubMembership
        user = get_user_model().objects.create_user(
            username=name, password='test-password')
        PubMembership.objects.create(
            pub=self.pub, user=user, role=PubMembership.Role.EMPLOYEE)
        return user

    def test_cashier_can_delete_a_note_with_items_with_a_reason(self):
        sale = self.waitress_note(items=1)
        with self.assertRaises(ValidationError):
            cancel_open_sale(sale_id=sale.pk, user=self.employee,
                             reason='erreur')
        with self.assertRaises(ValidationError):
            cancel_open_sale(sale_id=sale.pk, user=self.cashier)
        cancel_open_sale(sale_id=sale.pk, user=self.cashier, reason='erreur')
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.CANCELLED)


class SendOrderTests(OrderBase):

    def test_send_creates_a_numbered_slip_with_only_the_new_items(self):
        sale = self.waitress_note(items=2)
        first = send_order(sale_id=sale.pk, user=self.employee)
        self.assertEqual(first.number, 1)
        self.assertEqual(first.items.count(), 2)

        self.add(sale, user=self.employee)
        second = send_order(sale_id=sale.pk, user=self.employee)
        self.assertEqual(second.number, 2)
        self.assertEqual(second.items.count(), 1)
        self.assertEqual(sale.items.filter(order_slip__isnull=True).count(), 0)

    def test_nothing_new_to_send_is_an_error(self):
        empty = self.new_sale(user=self.employee)
        with self.assertRaises(ValidationError):
            send_order(sale_id=empty.pk, user=self.employee)
        sale = self.waitress_note(items=1)
        send_order(sale_id=sale.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            send_order(sale_id=sale.pk, user=self.employee)
        self.assertEqual(OrderSlip.objects.filter(pub=self.pub).count(), 1)

    def test_numbers_run_across_notes_and_are_per_pub(self):
        a = self.waitress_note(items=1)
        b = self.waitress_note(items=1)
        self.assertEqual(send_order(sale_id=a.pk, user=self.employee).number, 1)
        self.assertEqual(send_order(sale_id=b.pk, user=self.employee).number, 2)
        # another pub starts at 1 again
        from catalog.models import Category, Product, ProductUnit
        category = Category.objects.create(pub=self.other_pub, name='D')
        product = Product.objects.create(
            pub=self.other_pub, category=category, name='Other',
            stock_unit=self.bottle, track_inventory=False, is_active=True)
        unit = ProductUnit.objects.create(
            product=product, unit=self.bottle, conversion_factor=1,
            current_price=Decimal('500'), is_sellable=True,
            is_default_sale_unit=True)
        from sales.services import add_sale_item, open_sale
        other = open_sale(pub_id=self.other_pub.pk, user=self.other_owner)
        add_sale_item(sale_id=other.pk, product_unit_id=unit.pk,
                      quantity='1', user=self.other_owner)
        self.assertEqual(
            send_order(sale_id=other.pk, user=self.other_owner).number, 1)

    def test_cannot_send_a_closed_note_or_as_an_outsider(self):
        sale = self.waitress_note(items=1)
        with self.assertRaises(ValidationError):
            send_order(sale_id=sale.pk, user=self.outsider)
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        with self.assertRaises(ValidationError):
            send_order(sale_id=sale.pk, user=self.employee)

    def test_sending_is_audited(self):
        sale = self.waitress_note(items=2)
        slip = send_order(sale_id=sale.pk, user=self.employee)
        event = self.audit('order.sent').get()
        self.assertEqual(event.actor, self.employee)
        self.assertEqual(event.after['slip'], slip.number)
        self.assertEqual(event.after['items'], 2)

    def test_sending_does_not_touch_stock_or_total(self):
        sale = self.waitress_note(items=3)
        before = self.stock()
        send_order(sale_id=sale.pk, user=self.employee)
        sale.refresh_from_db()
        self.assertEqual(self.stock(), before)
        self.assertEqual(sale.total_amount, Decimal('3000.00'))


class SentItemLockTests(OrderBase):

    def sent_note(self):
        sale = self.waitress_note(items=2)
        send_order(sale_id=sale.pk, user=self.employee)
        return sale

    def test_waitress_can_still_remove_an_unsent_item(self):
        sale = self.sent_note()
        fresh = self.add(sale, user=self.employee)
        remove_sale_item(item_id=fresh.pk, user=self.employee)
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('2000.00'))

    def test_waitress_cannot_remove_a_sent_item(self):
        sale = self.sent_note()
        item = sale.items.first()
        for reason in ('', 'oups'):
            with self.assertRaises(ValidationError):
                remove_sale_item(item_id=item.pk, user=self.employee,
                                 reason=reason)
        self.assertEqual(sale.items.count(), 2)

    def test_till_roles_need_a_reason_for_a_sent_item(self):
        for user in (self.cashier, self.manager, self.owner):
            with self.subTest(user=user.username):
                sale = self.sent_note()
                item = sale.items.first()
                with self.assertRaises(ValidationError):
                    remove_sale_item(item_id=item.pk, user=user)
                with self.assertRaises(ValidationError):
                    remove_sale_item(item_id=item.pk, user=user, reason='  ')
                remove_sale_item(item_id=item.pk, user=user,
                                 reason='Client a changé')
                sale.refresh_from_db()
                self.assertEqual(sale.total_amount, Decimal('1000.00'))

    def test_removal_of_a_sent_item_is_audited_with_slip_and_reason(self):
        sale = self.sent_note()
        remove_sale_item(item_id=sale.items.first().pk, user=self.cashier,
                         reason='Client a changé')
        event = self.audit('sale_item.removed').get()
        self.assertEqual(event.actor, self.cashier)
        self.assertEqual(event.reason, 'Client a changé')
        self.assertEqual(event.before['removed_item']['slip'], 1)

    def test_nothing_changes_once_a_payment_exists(self):
        sale = self.sent_note()
        self.pay(sale, amount='500')
        with self.assertRaises(ValidationError):
            remove_sale_item(item_id=sale.items.first().pk, user=self.cashier,
                             reason='x')


class PrintTests(OrderBase):

    def test_queue_lists_unprinted_slips_oldest_first(self):
        a = self.waitress_note(items=1)
        b = self.waitress_note(items=1)
        s1 = send_order(sale_id=a.pk, user=self.employee)
        s2 = send_order(sale_id=b.pk, user=self.employee)
        queue = pending_slips(pub_id=self.pub.pk, user=self.cashier)
        self.assertEqual([s.pk for s in queue], [s1.pk, s2.pk])
        print_slip(slip_id=s1.pk, user=self.cashier)
        queue = pending_slips(pub_id=self.pub.pk, user=self.cashier)
        self.assertEqual([s.pk for s in queue], [s2.pk])

    def test_waitress_cannot_see_the_queue_or_print(self):
        sale = self.waitress_note(items=1)
        slip = send_order(sale_id=sale.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            pending_slips(pub_id=self.pub.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            print_slip(slip_id=slip.pk, user=self.employee)

    def test_every_print_is_counted_and_a_reprint_is_marked(self):
        sale = self.waitress_note(items=2)
        slip = send_order(sale_id=sale.pk, user=self.employee)
        first = print_slip(slip_id=slip.pk, user=self.cashier)
        again = print_slip(slip_id=slip.pk, user=self.manager)
        slip.refresh_from_db()
        self.assertEqual(slip.print_count, 2)
        self.assertFalse(first['reprint'])
        self.assertTrue(again['reprint'])
        self.assertEqual(self.audit('order.slip_printed').count(), 2)

    def test_slip_lists_only_its_own_items_without_prices(self):
        sale = self.waitress_note(items=2)
        send_order(sale_id=sale.pk, user=self.employee)
        self.add(sale, unit=self.beer_crate, user=self.employee)
        slip = send_order(sale_id=sale.pk, user=self.employee)
        data = print_slip(slip_id=slip.pk, user=self.cashier)
        self.assertEqual(len(data['items']), 1)
        self.assertEqual(data['items'][0]['unit'], 'Caisse')
        self.assertEqual(data['waitress'], 'employee')
        text = render_slip_text(data)
        self.assertIn('BON DE COMMANDE n° 2', text)
        self.assertNotIn('20000', text.replace(' ', ''))

    def test_slip_of_another_pub_is_refused(self):
        sale = self.waitress_note(items=1)
        slip = send_order(sale_id=sale.pk, user=self.employee)
        with self.assertRaises(ValidationError):
            print_slip(slip_id=slip.pk, user=self.other_owner)


class ProvisionalInvoiceTests(OrderBase):

    def test_waitress_cannot_print_it(self):
        sale = self.waitress_note()
        with self.assertRaises(ValidationError):
            provisional_invoice(sale_id=sale.pk, user=self.employee)

    def test_it_shows_total_and_is_not_numbered(self):
        sale = self.waitress_note(items=3)
        data = provisional_invoice(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(data['total'], Decimal('3000.00'))
        self.assertEqual(data['balance'], Decimal('3000.00'))
        self.assertEqual(data['sale_number'], sale.number)
        self.assertNotIn('receipt_number', data)
        self.assertFalse(hasattr(sale, 'receipt') and
                         Sale.objects.get(pk=sale.pk).status != 'OPEN')
        text = render_provisional_text(data)
        self.assertIn('NON ACQUITTÉE', text)
        self.assertIn('TOTAL : 3 000', text)

    def test_every_print_is_counted_audited_and_a_reprint_is_marked(self):
        sale = self.waitress_note()
        first = provisional_invoice(sale_id=sale.pk, user=self.cashier)
        second = provisional_invoice(sale_id=sale.pk, user=self.cashier)
        sale.refresh_from_db()
        self.assertEqual(sale.provisional_print_count, 2)
        self.assertIsNotNone(sale.provisional_printed_at)
        self.assertFalse(first['reprint'])
        self.assertTrue(second['reprint'])
        self.assertEqual(self.audit('invoice.provisional_printed').count(), 2)

    def test_empty_or_closed_notes_have_none(self):
        empty = self.new_sale(user=self.employee)
        with self.assertRaises(ValidationError):
            provisional_invoice(sale_id=empty.pk, user=self.cashier)
        sale = self.waitress_note(items=1)
        self.pay(sale)
        complete_sale(sale_id=sale.pk, user=self.cashier)
        with self.assertRaises(ValidationError):
            provisional_invoice(sale_id=sale.pk, user=self.cashier)

    def test_after_a_part_payment_it_shows_what_is_left(self):
        sale = self.waitress_note(items=4)
        self.pay(sale, amount='1500')
        data = provisional_invoice(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(data['paid'], Decimal('1500.00'))
        self.assertEqual(data['balance'], Decimal('2500.00'))
        self.assertIn('Reste : 2 500', render_provisional_text(data))

    def test_printing_changes_nothing_about_money_or_stock(self):
        sale = self.waitress_note(items=2)
        before = self.stock()
        provisional_invoice(sale_id=sale.pk, user=self.cashier)
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, Decimal('2000.00'))
        self.assertEqual(sale.status, Sale.Status.OPEN)
        self.assertEqual(self.stock(), before)
        self.assertFalse(Payment.objects.filter(sale=sale).exists())


class SplitPaymentTests(OrderBase):
    """A 4000 bill: 2000 in cash, the rest on mobile money."""

    def bill_4000(self):
        return self.waitress_note(items=4)

    def test_cash_then_mtn_closes_the_note(self):
        sale = self.bill_4000()
        self.assertEqual(sale.total_amount, Decimal('4000.00'))

        self.pay(sale, method='CASH', amount='2000')
        sale.refresh_from_db()
        with self.assertRaises(ValidationError):
            complete_sale(sale_id=sale.pk, user=self.cashier)  # 2000 left

        self.pay(sale, method='MTN_MOMO', amount='2000', reference='mp240601')
        done = complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(done.status, Sale.Status.COMPLETED)

        payments = list(Payment.objects.filter(sale=sale).order_by('created_at'))
        self.assertEqual([p.method for p in payments], ['CASH', 'MTN_MOMO'])
        self.assertEqual([p.amount for p in payments],
                         [Decimal('2000.00'), Decimal('2000.00')])
        self.assertEqual(payments[1].reference, 'MP240601')

    def test_cash_then_orange_money(self):
        sale = self.bill_4000()
        self.pay(sale, method='CASH', amount='2000')
        self.pay(sale, method='ORANGE_MOMO', amount='2000', reference='om-77')
        done = complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(done.status, Sale.Status.COMPLETED)

    def test_the_receipt_lists_both_payments_and_the_total(self):
        sale = self.bill_4000()
        self.pay(sale, method='CASH', amount='2000', amount_received='2500')
        self.pay(sale, method='MTN_MOMO', amount='2000', reference='AB1')
        complete_sale(sale_id=sale.pk, user=self.cashier)
        receipt = build_receipt(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(receipt['total'], Decimal('4000.00'))
        self.assertEqual(
            [(p['method'], p['amount']) for p in receipt['payments']],
            [('CASH', Decimal('2000.00')), ('MTN_MOMO', Decimal('2000.00'))])
        self.assertEqual(receipt['payments'][0]['change'], Decimal('500.00'))
        self.assertEqual(receipt['served_by'], 'cashier')

    def test_the_second_payment_cannot_exceed_what_is_left(self):
        sale = self.bill_4000()
        self.pay(sale, method='CASH', amount='2000')
        with self.assertRaises(ValidationError):
            self.pay(sale, method='MTN_MOMO', amount='2500', reference='X1')

    def test_mobile_money_needs_its_reference_and_the_exact_amount(self):
        sale = self.bill_4000()
        self.pay(sale, method='CASH', amount='2000')
        with self.assertRaises(ValidationError):
            self.pay(sale, method='MTN_MOMO', amount='2000')
        with self.assertRaises(ValidationError):
            self.pay(sale, method='MTN_MOMO', amount='2000',
                     amount_received='2100', reference='X2')

    def test_stock_leaves_only_when_the_note_closes(self):
        sale = self.bill_4000()
        before = self.stock()
        self.pay(sale, method='CASH', amount='2000')
        self.assertEqual(self.stock(), before)
        self.pay(sale, method='MTN_MOMO', amount='2000', reference='S1')
        complete_sale(sale_id=sale.pk, user=self.cashier)
        self.assertEqual(self.stock(), before - 4)
        self.assert_ledger_matches()


class NoteStatusTests(OrderBase):

    def test_status_follows_the_flow(self):
        def state(**kw):
            base = dict(status='OPEN', unsent=0, sent=0, provisional_prints=0)
            return note_status(**{**base, **kw})
        self.assertEqual(state(), 'empty')
        self.assertEqual(state(unsent=2), 'draft')
        self.assertEqual(state(unsent=1, sent=2), 'to_send')
        self.assertEqual(state(sent=2), 'sent')
        self.assertEqual(state(sent=2, provisional_prints=1), 'awaiting')
        self.assertEqual(state(status='COMPLETED', sent=2), 'paid')
        self.assertEqual(state(status='VOIDED', sent=2), 'voided')
        for key in ('empty', 'draft', 'to_send', 'sent', 'awaiting', 'paid',
                    'voided'):
            self.assertIn(key, NOTE_STATUS_LABELS)
