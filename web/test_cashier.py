"""Screens of the waitress / cashier flow."""

from decimal import Decimal
from uuid import uuid4

from django.urls import reverse

from sales.models import OrderSlip, Payment, Sale
from sales.order_services import send_order
from sales.services import complete_sale

from .templatetags.ui import fcfa
from .tests import WebBase


class CashierScreenBase(WebBase):

    def setUp(self):
        super().setUp()
        self.w = self.login(self.employee)
        self.c = self.login(self.cashier)

    def sent_bill(self, items=2):
        sale = self.bill(user=self.employee, items=items)
        send_order(sale_id=sale.pk, user=self.employee)
        return sale


class WaitressScreenTests(CashierScreenBase):

    def test_detail_has_send_but_no_payment_form(self):
        sale = self.bill(user=self.employee)
        page = self.w.get(self.url('sale_detail', sale))
        self.assertContains(page, 'Envoyer à la caisse (2)')
        self.assertNotContains(page, 'Encaisser')
        self.assertNotContains(page, 'Clôturer la note')
        self.assertNotContains(page, 'Facture provisoire')
        self.assertNotContains(page, 'Mettre le reste sur crédit')

    def test_send_creates_slip_and_locks_the_lines(self):
        sale = self.bill(user=self.employee)
        r = self.htmx(self.w, self.url('sale_send', sale))
        self.assertContains(r, 'bon n°1')
        self.assertContains(r, 'Envoyé en caisse')
        self.assertContains(r, 'Envoyée en caisse')
        self.assertNotContains(r, 'Envoyer à la caisse (')
        self.assertEqual(OrderSlip.objects.filter(sale=sale).count(), 1)

    def test_sending_twice_shows_an_error_and_makes_no_second_slip(self):
        sale = self.sent_bill()
        r = self.htmx(self.w, self.url('sale_send', sale))
        self.assertContains(r, 'Aucun nouvel article')
        self.assertEqual(OrderSlip.objects.filter(sale=sale).count(), 1)

    def test_waitress_cannot_pay_or_close_even_by_posting(self):
        sale = self.sent_bill()
        r = self.htmx(self.w, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '2000', 'key': str(uuid4())})
        self.assertContains(r, 'permission')
        self.assertFalse(Payment.objects.filter(sale=sale).exists())
        r = self.htmx(self.w, self.url('sale_complete', sale))
        self.assertContains(r, 'permission')
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.Status.OPEN)

    def test_waitress_cannot_remove_a_sent_line_by_posting(self):
        sale = self.sent_bill()
        item = sale.items.first()
        r = self.htmx(self.w, self.url('sale_remove_item', sale, item.pk),
                      {'reason': 'x'})
        self.assertContains(r, 'déjà parti en caisse')
        self.assertEqual(sale.items.count(), 2)

    def test_she_sees_only_her_own_notes(self):
        mine = self.bill(user=self.employee)
        theirs = self.bill(user=self.manager)
        page = self.w.get(reverse('web:sale_list'))
        self.assertContains(page, f'Note n°{mine.number}')
        self.assertNotContains(page, f'Note n°{theirs.number}</strong>')
        self.assertEqual(
            self.w.get(self.url('sale_detail', theirs)).status_code, 404)
        self.assertEqual(
            self.w.post(self.url('sale_send', theirs)).status_code, 404)

    def test_list_shows_the_status_of_each_note(self):
        draft = self.bill(user=self.employee, items=1)
        sent = self.sent_bill()
        waiting = self.sent_bill()
        self.c.post(self.url('sale_provisional', waiting))
        page = self.w.get(reverse('web:sale_list')).content.decode()
        for label in ('À envoyer', 'Envoyée en caisse',
                      'En attente de paiement'):
            self.assertIn(label, page)

    def test_waitress_has_no_queue_and_cannot_print(self):
        sale = self.sent_bill()
        slip = sale.slips.get()
        self.assertNotContains(self.w.get(reverse('web:sale_list')), 'Bons à imprimer')
        self.assertEqual(self.w.get(reverse('web:slip_queue')).status_code, 404)
        r = self.w.post(reverse('web:slip_print', args=[slip.pk]))
        self.assertEqual(r.status_code, 302)
        slip.refresh_from_db()
        self.assertEqual(slip.print_count, 0)
        self.assertEqual(
            self.w.post(self.url('sale_provisional', sale)).status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.provisional_print_count, 0)

    def test_her_sales_total_counts_notes_the_cashier_closed(self):
        sale = self.sent_bill(items=3)
        self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '3000', 'key': str(uuid4())})
        self.htmx(self.c, self.url('sale_complete', sale))
        page = self.w.get(reverse('web:sale_list'))
        self.assertContains(page, fcfa(3000))
        self.assertContains(page, 'Vos ventes')


class CashierDeskTests(CashierScreenBase):

    def test_queue_shows_waiting_slips_and_empties_after_printing(self):
        sale = self.sent_bill()
        page = self.c.get(reverse('web:sale_list'))
        self.assertContains(page, 'Bons à imprimer')
        self.assertContains(page, 'Bon n°1')
        self.assertContains(page, 'hx-trigger="every 10s"')
        slip = sale.slips.get()
        r = self.c.post(reverse('web:slip_print', args=[slip.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get(reverse('web:slip_queue')).content.decode().count(
            'Imprimer</button>'), 0)

    def test_slip_page_is_a_ticket_without_prices(self):
        sale = self.sent_bill()
        slip = sale.slips.get()
        r = self.c.post(reverse('web:slip_print', args=[slip.pk]))
        self.assertContains(r, 'BON DE COMMANDE')
        self.assertContains(r, 'n° 1')
        self.assertContains(r, 'Serveur(se)')
        self.assertContains(r, 'fmt-ticket')
        self.assertNotContains(r, 'FCFA')
        self.assertContains(r, 'wa.me')
        slip.refresh_from_db()
        self.assertEqual(slip.print_count, 1)

    def test_reprint_is_marked_duplicata(self):
        sale = self.sent_bill()
        slip = sale.slips.get()
        self.c.post(reverse('web:slip_print', args=[slip.pk]))
        r = self.c.post(reverse('web:slip_print', args=[slip.pk]))
        self.assertContains(r, 'DUPLICATA')

    def test_a4_layout_is_requested_with_format(self):
        sale = self.sent_bill()
        slip = sale.slips.get()
        r = self.c.post(reverse('web:slip_print', args=[slip.pk]), {'format': 'a4'})
        self.assertContains(r, 'fmt-a4')

    def test_provisional_invoice_page(self):
        sale = self.sent_bill(items=3)
        r = self.c.post(self.url('sale_provisional', sale))
        self.assertContains(r, 'FACTURE PROVISOIRE')
        self.assertContains(r, 'NON ACQUITTÉE')
        self.assertContains(r, fcfa(3000))
        self.assertContains(r, 'wa.me')
        sale.refresh_from_db()
        self.assertEqual(sale.provisional_print_count, 1)
        again = self.c.post(self.url('sale_provisional', sale))
        self.assertContains(again, 'DUPLICATA')

    def test_provisional_on_an_empty_note_goes_back_with_an_error(self):
        sale = self.bill(user=self.employee, items=0)
        r = self.c.post(self.url('sale_provisional', sale))
        self.assertEqual(r.status_code, 302)

    def test_cashier_detail_has_till_and_slips(self):
        sale = self.sent_bill()
        page = self.c.get(self.url('sale_detail', sale))
        self.assertContains(page, 'Encaisser')
        self.assertContains(page, 'Facture provisoire')
        self.assertContains(page, 'Bon n°1')
        self.assertContains(page, 'Retirer un article envoyé')

    def test_cashier_removes_a_sent_line_with_a_reason(self):
        sale = self.sent_bill()
        item = sale.items.first()
        r = self.htmx(self.c, self.url('sale_remove_item', sale, item.pk),
                      {'reason': 'Client a changé'})
        self.assertNotContains(r, 'role="alert"')
        self.assertEqual(sale.items.count(), 1)
        r = self.htmx(self.c, self.url('sale_remove_item', sale,
                                       sale.items.first().pk), {})
        self.assertContains(r, 'motif')

    def test_split_payment_through_the_screen(self):
        sale = self.sent_bill(items=4)
        r = self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '2000', 'key': str(uuid4())})
        self.assertContains(r, 'Reste à payer')
        self.assertNotContains(r, 'Clôturer la note</button>')
        r = self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'MTN_MOMO', 'amount': '2000', 'reference': 'mp1',
            'key': str(uuid4())})
        self.assertContains(r, 'Clôturer la note')
        r = self.htmx(self.c, self.url('sale_complete', sale))
        self.assertEqual(r.status_code, 204)
        receipt = self.c.get(self.url('sale_receipt', sale))
        self.assertContains(receipt, 'Espèces')
        self.assertContains(receipt, 'MTN MoMo')
        self.assertEqual(
            Payment.objects.filter(sale=sale).count(), 2)

    def test_receipt_print_page_in_both_formats(self):
        sale = self.sent_bill(items=2)
        self.htmx(self.c, self.url('sale_pay', sale), {
            'method': 'CASH', 'amount': '2000', 'key': str(uuid4())})
        complete_sale(sale_id=sale.pk, user=self.cashier)
        for fmt in ('ticket', 'a4'):
            with self.subTest(fmt=fmt):
                r = self.c.get(self.url('sale_receipt_print', sale),
                               {'format': fmt})
                self.assertContains(r, 'REÇU')
                self.assertContains(r, f'fmt-{fmt}')
        page = self.c.get(self.url('sale_receipt', sale))
        self.assertContains(page, 'Imprimer (ticket 80 mm)')
        self.assertContains(page, 'Imprimer (A4)')

    def test_waitress_can_open_her_own_receipt_print_but_not_others(self):
        mine = self.sent_bill(items=1)
        self.htmx(self.c, self.url('sale_pay', mine), {
            'method': 'CASH', 'amount': '1000', 'key': str(uuid4())})
        complete_sale(sale_id=mine.pk, user=self.cashier)
        self.assertEqual(
            self.w.get(self.url('sale_receipt_print', mine)).status_code, 200)
        theirs = self.bill(user=self.manager, items=1)
        self.assertEqual(
            self.w.get(self.url('sale_receipt_print', theirs)).status_code, 404)

    def test_other_pub_cannot_reach_a_slip(self):
        sale = self.sent_bill()
        slip = sale.slips.get()
        other = self.login(self.other_owner, pub=self.other_pub)
        r = other.post(reverse('web:slip_print', args=[slip.pk]))
        self.assertEqual(r.status_code, 404)
        slip.refresh_from_db()
        self.assertEqual(slip.print_count, 0)


class TeamRoleTests(WebBase):

    def test_owner_can_add_a_cashier(self):
        c = self.login(self.owner)
        r = c.post(reverse('web:settings_member_add'), {
            'username': 'caissiere1', 'first_name': 'Aline',
            'password': 'S3cure-passw0rd!', 'role': 'CASHIER'})
        self.assertEqual(r.status_code, 302)
        member = PubMembershipLookup.get(self.pub, 'caissiere1')
        self.assertEqual(member.role, 'CASHIER')
        page = c.get(reverse('web:settings'))
        self.assertContains(page, 'Caissier(ère)')
        self.assertContains(page, 'Serveur(se)')

    def test_labels(self):
        from .templatetags.ui import role_label
        self.assertEqual(role_label('EMPLOYEE'), 'Serveur(se)')
        self.assertEqual(role_label('CASHIER'), 'Caissier(ère)')


class PubMembershipLookup:
    @staticmethod
    def get(pub, username):
        from accounts.models import PubMembership
        return PubMembership.objects.get(pub=pub, user__username=username)
