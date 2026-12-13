"""Screens for expenses and cash movements."""

from decimal import Decimal
from uuid import uuid4

from django.urls import reverse

from core.models import Notification
from finance.models import CashMovement, Expense, ExpenseCategory, Status
from finance.services import ensure_default_categories

from .templatetags.ui import fcfa
from .tests import WebBase


class MoneyBase(WebBase):

    def setUp(self):
        super().setUp()
        ensure_default_categories(self.pub)
        self.cat = ExpenseCategory.objects.get(pub=self.pub, name='Transport')
        self.c = self.login(self.cashier)
        self.m = self.login(self.manager)
        self.o = self.login(self.owner)

    def post_expense(self, client, amount='5000', **extra):
        data = {'category': str(self.cat.pk), 'source': 'CASH',
                'amount': amount, 'description': 'Livreur',
                'key': str(uuid4())}
        data.update(extra)
        return client.post(reverse('web:expense_new'), data)

    def pending(self, user_client=None, amount='30000'):
        self.post_expense(user_client or self.c, amount=amount,
                          reference='F-9')
        return Expense.objects.get(status=Status.PENDING)


class AccessTests(MoneyBase):

    def test_waitress_cannot_open_anything(self):
        w = self.login(self.employee)
        for name in ('money', 'expense_new', 'movement_new'):
            self.assertEqual(w.get(reverse(f'web:{name}')).status_code, 404)
        self.assertEqual(w.post(reverse('web:expense_new'), {}).status_code, 404)
        self.assertNotContains(w.get(reverse('web:sale_list')), '>Dépenses<')

    def test_menu_entry_for_till_staff(self):
        for client in (self.c, self.m, self.o):
            self.assertContains(client.get(reverse('web:sale_list')),
                                reverse('web:money'))

    def test_cashier_sees_no_balances_or_report(self):
        page = self.c.get(reverse('web:money'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Dépenses par catégorie')
        self.assertNotContains(page, 'disponible maintenant')
        self.assertNotContains(page, 'Réglages des dépenses')

    def test_manager_sees_balances_and_report_but_no_settings(self):
        page = self.m.get(reverse('web:money'))
        self.assertContains(page, 'disponible maintenant')
        self.assertContains(page, 'Dépenses par catégorie')
        self.assertNotContains(page, 'Réglages des dépenses')

    def test_only_the_owner_sees_and_uses_settings(self):
        self.assertContains(self.o.get(reverse('web:money')),
                            'Réglages des dépenses')
        r = self.m.post(reverse('web:money_threshold'), {'amount': '1'})
        self.assertEqual(r.status_code, 404)
        r = self.m.post(reverse('web:money_category_add'), {'name': 'X'})
        self.assertEqual(r.status_code, 404)


class ExpenseScreenTests(MoneyBase):

    def test_cashier_records_a_small_expense(self):
        r = self.post_expense(self.c, '5000')
        self.assertEqual(r.status_code, 302)
        page = self.c.get(reverse('web:money'))
        self.assertContains(page, 'Dépense enregistrée.')
        self.assertContains(page, 'Transport')
        self.assertContains(page, fcfa(5000))
        self.assertEqual(Expense.objects.get().status, Status.APPROVED)

    def test_above_the_threshold_it_waits_and_needs_a_reference(self):
        r = self.post_expense(self.c, '30000')
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'référence', status_code=400)
        self.assertFalse(Expense.objects.exists())
        self.post_expense(self.c, '30000', reference='F-9')
        self.assertEqual(Expense.objects.get().status, Status.PENDING)
        page = self.c.get(reverse('web:money'))
        self.assertContains(page, 'attend une approbation')
        self.assertContains(page, 'En attente')
        self.assertNotContains(page, 'Approuver')

    def test_errors_are_in_french_and_keep_the_form(self):
        r = self.post_expense(self.c, 'abc', description='Gaz')
        self.assertContains(r, "pas un nombre valide", status_code=400)
        self.assertContains(r, 'value="Gaz"', status_code=400)
        r = self.post_expense(self.c, '100', description='  ')
        self.assertContains(r, 'description est obligatoire', status_code=400)

    def test_double_submit_records_one_expense(self):
        key = str(uuid4())
        self.post_expense(self.c, key=key)
        self.post_expense(self.c, key=key)
        self.assertEqual(Expense.objects.count(), 1)

    def test_cashier_only_sees_her_own_entries(self):
        self.post_expense(self.m, '1234', description='Du gérant')
        self.post_expense(self.c, '5000', description='De la caissière')
        mine = self.c.get(reverse('web:money')).content.decode()
        self.assertIn('De la caissière', mine)
        self.assertNotIn('Du gérant', mine)
        both = self.m.get(reverse('web:money')).content.decode()
        self.assertIn('De la caissière', both)
        self.assertIn('Du gérant', both)

    def test_report_shows_the_category_total(self):
        self.post_expense(self.c, '5000')
        self.post_expense(self.m, '2500')
        page = self.m.get(reverse('web:money') + '?periode=last_7_days')
        self.assertContains(page, fcfa(7500))
        self.assertContains(page, 'spend-fill')


class DecisionTests(MoneyBase):

    def act(self, client, e, action, **data):
        return client.post(
            reverse('web:money_action', args=['depense', e.pk, action]), data)

    def test_manager_approves_a_cashier_entry(self):
        e = self.pending()
        self.assertContains(self.m.get(reverse('web:money')), 'Approuver')
        self.act(self.m, e, 'approuver')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.APPROVED)
        self.assertContains(self.m.get(reverse('web:money')),
                            'Dépense approuvée.')

    def test_manager_cannot_approve_own_entry_but_owner_can(self):
        self.post_expense(self.m, '30000', reference='R')
        e = Expense.objects.get()
        page = self.m.get(reverse('web:money'))
        self.assertNotContains(page, 'Approuver')
        self.act(self.m, e, 'approuver')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.PENDING)
        self.assertContains(self.m.get(reverse('web:money')),
                            'Seul le propriétaire')
        self.act(self.o, e, 'approuver')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.APPROVED)

    def test_rejecting_needs_a_reason(self):
        e = self.pending()
        self.act(self.m, e, 'refuser', reason='')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.PENDING)
        self.assertContains(self.m.get(reverse('web:money')),
                            'motif est obligatoire')
        self.act(self.m, e, 'refuser', reason='Trop cher')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.REJECTED)
        page = self.c.get(reverse('web:money'))
        self.assertContains(page, 'Refusé')
        self.assertContains(page, 'Trop cher')

    def test_cashier_cannot_decide_or_reverse_by_posting(self):
        e = self.pending()
        self.act(self.c, e, 'approuver')
        e.refresh_from_db()
        self.assertEqual(e.status, Status.PENDING)
        small = self.post_expense(self.c, '2000') and Expense.objects.get(
            amount=Decimal('2000'))
        self.act(self.c, small, 'annuler', reason='oups')
        self.assertFalse(Expense.objects.filter(kind='REVERSAL').exists())

    def test_manager_reverses_with_a_reason_and_money_returns(self):
        self.post_expense(self.c, '5000')
        e = Expense.objects.get()
        self.act(self.m, e, 'annuler', reason='')
        self.assertFalse(Expense.objects.filter(kind='REVERSAL').exists())
        self.act(self.m, e, 'annuler', reason='Erreur de saisie')
        self.assertTrue(Expense.objects.filter(kind='REVERSAL').exists())
        page = self.m.get(reverse('web:money'))
        self.assertContains(page, 'Annulé')
        self.assertContains(page, fcfa(0))

    def test_unknown_action_and_other_pub_are_404(self):
        e = self.pending()
        self.assertEqual(self.act(self.m, e, 'supprimer').status_code, 404)
        other = self.login(self.other_owner, pub=self.other_pub)
        self.assertEqual(self.act(other, e, 'approuver').status_code, 404)
        e.refresh_from_db()
        self.assertEqual(e.status, Status.PENDING)

    def test_get_is_not_allowed_on_actions(self):
        e = self.pending()
        r = self.m.get(reverse('web:money_action',
                               args=['depense', e.pk, 'approuver']))
        self.assertEqual(r.status_code, 405)


class MovementScreenTests(MoneyBase):

    def post_move(self, client, **extra):
        data = {'kind': 'MONEY_ADDED', 'source': 'CASH', 'amount': '10000',
                'reason': 'Fond de caisse', 'key': str(uuid4())}
        data.update(extra)
        return client.post(reverse('web:movement_new'), data)

    def test_cashier_adds_a_float(self):
        r = self.post_move(self.c)
        self.assertEqual(r.status_code, 302)
        self.assertContains(self.c.get(reverse('web:money')),
                            'Mouvement enregistré.')
        self.assertEqual(CashMovement.objects.get().status, Status.APPROVED)

    def test_balances_follow_the_movements_and_expenses(self):
        self.post_move(self.c, amount='10000')
        self.post_expense(self.c, '4000')
        page = self.m.get(reverse('web:money'))
        self.assertContains(page, fcfa(6000))

    def test_large_removal_waits_and_manager_can_approve_it(self):
        self.post_move(self.c, kind='MONEY_REMOVED', amount='30000',
                       reason='Remis au patron')
        m = CashMovement.objects.get()
        self.assertEqual(m.status, Status.PENDING)
        self.m.post(reverse('web:money_action',
                            args=['mouvement', m.pk, 'approuver']))
        m.refresh_from_db()
        self.assertEqual(m.status, Status.APPROVED)

    def test_owner_gets_a_notice_for_a_large_movement(self):
        self.post_move(self.c, amount='60000')
        self.assertEqual(Notification.objects.filter(
            recipient=self.owner,
            kind=Notification.Kind.SENSITIVE_ACTION).count(), 1)

    def test_transfer_needs_a_different_destination(self):
        r = self.post_move(self.c, kind='TRANSFER', destination='CASH')
        self.assertContains(r, 'deux sources différentes', status_code=400)
        r = self.post_move(self.c, kind='TRANSFER', destination='MTN_MOMO')
        self.assertEqual(r.status_code, 302)

    def test_reason_is_required(self):
        r = self.post_move(self.c, reason='')
        self.assertContains(r, 'motif est obligatoire', status_code=400)

    def test_manager_reverses_a_movement(self):
        self.post_move(self.c)
        m = CashMovement.objects.get()
        self.m.post(reverse('web:money_action',
                            args=['mouvement', m.pk, 'annuler']),
                    {'reason': 'Saisi deux fois'})
        self.assertTrue(CashMovement.objects.filter(kind='REVERSAL').exists())


class OwnerSettingsTests(MoneyBase):

    def test_owner_changes_the_threshold(self):
        self.o.post(reverse('web:money_threshold'), {'amount': '10000'})
        self.post_expense(self.c, '15000', reference='F')
        self.assertEqual(Expense.objects.get().status, Status.PENDING)
        self.assertContains(self.o.get(reverse('web:money')),
                            'value="10000"')

    def test_bad_threshold_shows_a_french_error(self):
        self.o.post(reverse('web:money_threshold'), {'amount': '-5'})
        self.assertContains(self.o.get(reverse('web:money')),
                            'ne peut pas être négatif')

    def test_owner_adds_a_category_used_in_the_form(self):
        self.o.post(reverse('web:money_category_add'), {'name': 'Sécurité'})
        self.assertContains(self.c.get(reverse('web:expense_new')), 'Sécurité')
        self.o.post(reverse('web:money_category_add'), {'name': 'sécurité'})
        self.assertContains(self.o.get(reverse('web:money')),
                            'existe déjà')
