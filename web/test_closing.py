"""Screens for the daily closing."""

from decimal import Decimal
from uuid import uuid4

from django.urls import reverse

from core.models import Notification
from finance.models import DailyClosing
from finance.services import ensure_default_categories
from sales.payment_services import record_payment
from sales.services import complete_sale

from .templatetags.ui import fcfa, signed_fcfa
from .tests import WebBase

D = Decimal


class ClosingWebBase(WebBase):

    def setUp(self):
        super().setUp()
        ensure_default_categories(self.pub)
        self.c = self.login(self.cashier)
        self.m = self.login(self.manager)
        self.o = self.login(self.owner)
        self.w = self.login(self.employee)

    def sell(self, qty=3):
        """A paid and closed sale of qty bottles at 1000 each, in cash."""
        sale = self.bill(items=0)
        for _ in range(qty):
            self.add(sale)
        record_payment(sale_id=sale.pk, user=self.cashier, method='CASH',
                       amount=str(1000 * qty))
        complete_sale(sale_id=sale.pk, user=self.cashier)
        return sale

    def compare(self, client, cash='3000', mtn='0', orange='0'):
        return client.post(reverse('web:closing'), {
            'step': 'compare', 'count_CASH': cash,
            'count_MTN_MOMO': mtn, 'count_ORANGE_MOMO': orange})

    def close(self, client, cash='3000', mtn='0', orange='0', **extra):
        data = {'step': 'close', 'key': str(uuid4()),
                'count_CASH': cash, 'count_MTN_MOMO': mtn,
                'count_ORANGE_MOMO': orange}
        data.update(extra)
        return client.post(reverse('web:closing'), data)


class AccessTests(ClosingWebBase):

    def test_waitress_and_cashier_get_404_everywhere(self):
        self.sell()
        self.close(self.m)
        closing = DailyClosing.objects.get()
        urls = [reverse('web:closing'),
                reverse('web:closing_detail', args=[closing.pk]),
                reverse('web:closing_print', args=[closing.pk])]
        for client in (self.w, self.c):
            for url in urls:
                self.assertEqual(client.get(url).status_code, 404, url)
            self.assertEqual(client.post(reverse('web:closing'), {}).status_code, 404)
            for name in ('closing_review', 'closing_reopen'):
                self.assertEqual(client.post(
                    reverse(f'web:{name}', args=[closing.pk])).status_code, 404)
            self.assertEqual(client.post(
                reverse('web:closing_tolerance'), {'amount': '1'}).status_code, 404)

    def test_menu_link_only_for_manager_and_owner(self):
        link = reverse('web:closing')
        for client in (self.m, self.o):
            self.assertContains(client.get(reverse('web:sale_list')), link)
        for client in (self.c, self.w):
            self.assertNotContains(client.get(reverse('web:sale_list')), link)

    def test_manager_cannot_review_reopen_or_set_tolerance(self):
        self.sell()
        self.close(self.m, cash='1000', **{'reason_CASH': 'Missing'})
        closing = DailyClosing.objects.get()
        for name in ('closing_review', 'closing_reopen'):
            self.assertEqual(self.m.post(
                reverse(f'web:{name}', args=[closing.pk])).status_code, 404)
        self.assertEqual(self.m.post(
            reverse('web:closing_tolerance'), {'amount': '1'}).status_code, 404)

    def test_other_pub_cannot_open_a_closing(self):
        self.sell()
        self.close(self.m)
        closing = DailyClosing.objects.get()
        other = self.login(self.other_owner, pub=self.other_pub)
        for name in ('closing_detail', 'closing_print'):
            self.assertEqual(other.get(
                reverse(f'web:{name}', args=[closing.pk])).status_code, 404)
        self.assertEqual(other.post(
            reverse('web:closing_review', args=[closing.pk])).status_code, 404)


class CountScreenTests(ClosingWebBase):

    def test_first_screen_hides_the_expected_amounts(self):
        self.sell(3)
        page = self.m.get(reverse('web:closing'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Comptez la caisse')
        self.assertContains(page, 'Espèces compté')
        self.assertNotContains(page, 'Attendu')
        self.assertContains(page, fcfa(3000))  # sales total is fine to show

    def test_comparison_shows_expected_and_difference(self):
        self.sell(3)
        page = self.compare(self.m, cash='2500')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Attendu')
        self.assertContains(page, fcfa(3000))
        self.assertContains(page, signed_fcfa(-500))
        self.assertContains(page, "Motif de l'écart")
        self.assertEqual(DailyClosing.objects.count(), 0)

    def test_no_reason_field_when_the_count_is_exact(self):
        self.sell(3)
        page = self.compare(self.m, cash='3000')
        self.assertNotContains(page, "Motif de l'écart")

    def test_blank_or_bad_counts_are_refused_in_french(self):
        self.sell(3)
        page = self.m.post(reverse('web:closing'), {
            'step': 'compare', 'count_CASH': '', 'count_MTN_MOMO': 'abc',
            'count_ORANGE_MOMO': '-5'})
        self.assertEqual(page.status_code, 400)
        self.assertContains(page, 'Saisissez le montant compté', status_code=400)
        self.assertContains(page, 'Montant invalide', status_code=400)

    def test_amounts_with_spaces_and_commas_are_read(self):
        self.sell(3)
        page = self.compare(self.m, cash='3 000', mtn='0,00', orange='0')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Confirmer la clôture')

    def test_open_notes_block_and_are_listed_with_links(self):
        sale = self.bill()
        page = self.m.get(reverse('web:closing'))
        self.assertContains(page, '1 note encore ouverte')
        self.assertContains(page, self.url('sale_detail', sale))
        self.assertNotContains(page, 'Comptez la caisse')

    def test_pending_entries_warn_but_do_not_block(self):
        from finance.services import record_expense
        from finance.models import ExpenseCategory
        cat = ExpenseCategory.objects.get(pub=self.pub, name='Transport')
        record_expense(pub_id=self.pub.pk, user=self.cashier,
                       category_id=cat.pk, source='CASH', amount='30000',
                       description='Livreur', reference='F-1')
        page = self.m.get(reverse('web:closing'))
        self.assertContains(page, "en attente d'approbation")
        self.assertContains(page, 'Comptez la caisse')


class CloseTests(ClosingWebBase):

    def test_exact_close_redirects_to_the_sheet(self):
        self.sell(3)
        r = self.close(self.m, cash='3000')
        closing = DailyClosing.objects.get()
        self.assertRedirects(
            r, reverse('web:closing_detail', args=[closing.pk]),
            fetch_redirect_response=False)
        self.assertFalse(closing.needs_review)
        page = self.m.get(reverse('web:closing_detail', args=[closing.pk]))
        self.assertContains(page, 'Journée clôturée.')
        self.assertContains(page, 'Clôturée')

    def test_difference_without_reason_is_refused_and_shows_the_comparison(self):
        self.sell(3)
        r = self.close(self.m, cash='2500')
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'Un motif est obligatoire pour chaque écart',
                            status_code=400)
        self.assertContains(r, 'Confirmer la clôture', status_code=400)
        self.assertEqual(DailyClosing.objects.count(), 0)

    def test_large_difference_flags_and_alerts_the_owner(self):
        self.sell(3)
        r = self.close(self.m, cash='500', **{'reason_CASH': 'Missing money'})
        closing = DailyClosing.objects.get()
        self.assertTrue(closing.needs_review)
        self.assertTrue(Notification.objects.filter(
            recipient=self.owner,
            dedupe_key=f'closing_flagged:{closing.pk}').exists())
        page = self.m.get(r['Location'])
        self.assertContains(page, 'À vérifier par le propriétaire')

    def test_double_submit_closes_once(self):
        self.sell(3)
        key = str(uuid4())
        self.close(self.m, key=key)
        self.close(self.m, key=key)
        self.assertEqual(DailyClosing.objects.count(), 1)

    def test_closing_with_open_notes_is_refused(self):
        self.bill()
        r = self.close(self.m)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(DailyClosing.objects.count(), 0)

    def test_second_closing_starts_from_the_counted_amount(self):
        self.sell(3)
        self.close(self.m, cash='3000')
        self.sell(2)
        page = self.compare(self.m, cash='5000')
        self.assertContains(page, fcfa(5000))
        self.assertContains(page, 'Départ')

    def test_history_lists_the_closings(self):
        self.sell(3)
        self.close(self.m, cash='500', **{'reason_CASH': 'Missing'})
        page = self.m.get(reverse('web:closing'))
        self.assertContains(page, 'Dernières clôtures')
        self.assertContains(page, 'À vérifier')
        self.assertContains(page, signed_fcfa(-2500))


class SheetTests(ClosingWebBase):

    def make(self, cash='3000', **extra):
        self.sell(3)
        self.close(self.m, cash=cash, **extra)
        return DailyClosing.objects.get()

    def test_sheet_shows_the_lines_and_figures(self):
        closing = self.make()
        page = self.m.get(reverse('web:closing_detail', args=[closing.pk]))
        self.assertContains(page, 'Espèces')
        self.assertContains(page, 'Attendu')
        self.assertContains(page, fcfa(3000))
        self.assertContains(page, 'Imprimer la fiche')

    def test_print_page_has_no_auto_print_and_a_whatsapp_link(self):
        closing = self.make()
        page = self.m.get(reverse('web:closing_print', args=[closing.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'CLÔTURE DE CAISSE')
        self.assertContains(page, 'data-auto="0"')
        self.assertContains(page, 'https://wa.me/?text=')
        a4 = self.m.get(reverse('web:closing_print', args=[closing.pk]),
                        {'format': 'a4'})
        self.assertContains(a4, 'fmt-a4')

    def test_owner_reviews_a_flagged_closing_once(self):
        closing = self.make(cash='500', **{'reason_CASH': 'Missing'})
        url = reverse('web:closing_review', args=[closing.pk])
        page = self.o.get(reverse('web:closing_detail', args=[closing.pk]))
        self.assertContains(page, 'Marquer comme vérifiée')
        self.o.post(url)
        closing.refresh_from_db()
        self.assertIsNotNone(closing.reviewed_at)
        self.assertEqual(closing.reviewed_by, self.owner)
        self.o.post(url)  # second time: an error message, no crash
        page = self.o.get(reverse('web:closing_detail', args=[closing.pk]))
        self.assertContains(page, 'Vérifiée par')
        self.assertNotContains(page, 'Marquer comme vérifiée')

    def test_manager_does_not_see_owner_buttons(self):
        closing = self.make(cash='500', **{'reason_CASH': 'Missing'})
        page = self.m.get(reverse('web:closing_detail', args=[closing.pk]))
        self.assertNotContains(page, 'Marquer comme vérifiée')
        self.assertNotContains(page, 'Rouvrir cette clôture')

    def test_owner_reopens_the_latest_closing_with_a_reason(self):
        closing = self.make()
        url = reverse('web:closing_reopen', args=[closing.pk])
        self.o.post(url, {'reason': ''})
        closing.refresh_from_db()
        self.assertEqual(closing.status, DailyClosing.Status.CLOSED)
        r = self.o.post(url, {'reason': 'Counted the wrong drawer'})
        self.assertRedirects(r, reverse('web:closing'),
                             fetch_redirect_response=False)
        closing.refresh_from_db()
        self.assertEqual(closing.status, DailyClosing.Status.REOPENED)
        page = self.o.get(reverse('web:closing_detail', args=[closing.pk]))
        self.assertContains(page, 'Rouverte')
        self.assertNotContains(page, 'Rouvrir cette clôture')

    def test_only_the_latest_closing_has_the_reopen_form(self):
        first = self.make()
        self.sell(2)
        self.close(self.m, cash='5000')
        page = self.o.get(reverse('web:closing_detail', args=[first.pk]))
        self.assertNotContains(page, 'Rouvrir cette clôture')

    def test_a_closed_day_cannot_be_edited_only_followed_by_new_sales(self):
        closing = self.make()
        before = closing.summary['sales_count']
        self.sell(1)
        closing.refresh_from_db()
        self.assertEqual(closing.summary['sales_count'], before)


class ToleranceScreenTests(ClosingWebBase):

    def test_owner_sets_it_and_it_changes_the_flag(self):
        page = self.o.get(reverse('web:closing'))
        self.assertContains(page, 'Réglages de la clôture')
        r = self.o.post(reverse('web:closing_tolerance'), {'amount': '5000'})
        self.assertEqual(r.status_code, 302)
        self.sell(3)
        self.close(self.m, cash='1000', **{'reason_CASH': 'Short by 2000'})
        self.assertFalse(DailyClosing.objects.get().needs_review)

    def test_bad_value_shows_a_french_error(self):
        self.o.post(reverse('web:closing_tolerance'), {'amount': '-3'})
        page = self.o.get(reverse('web:closing'))
        self.assertContains(page, 'ne peut pas être négatif')

    def test_manager_does_not_see_the_settings(self):
        page = self.m.get(reverse('web:closing'))
        self.assertNotContains(page, 'Réglages de la clôture')
