from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from customers.models import Customer
from customers.services import approve_customer, register_customer
from sales.credit_services import complete_sale_on_credit
from sales.models import CreditWriteOff, Payment, Sale

from .tests import WebBase


class CustomerScreenBase(WebBase):

    def setUp(self):
        super().setUp()
        c = register_customer(pub_id=self.pub.pk, user=self.employee,
                              name='Jean Dupont', phone='699123456')
        self.customer = approve_customer(
            customer_id=c.pk, user=self.owner,
            credit_limit='50000', credit_term_days=14)

    def debt(self, items=3):
        sale = self.bill(items=items)
        complete_sale_on_credit(sale_id=sale.pk, customer_id=self.customer.pk,
                                user=self.manager)
        sale.refresh_from_db()
        return sale

    def go(self, user, name, *args, **kw):
        return self.login(user).get(reverse(f'web:{name}', args=args), kw)

    def do(self, user, name, args, data):
        return self.login(user).post(reverse(f'web:{name}', args=args), data)


class ListAndRegisterTests(CustomerScreenBase):

    def test_list_needs_sign_in(self):
        self.assertEqual(self.client.get(reverse('web:customer_list')).status_code, 302)

    def test_list_shows_customer_and_owner_total_only_for_owner(self):
        self.debt()
        r = self.go(self.owner, 'customer_list')
        self.assertContains(r, 'Jean Dupont')
        self.assertContains(r, 'À recevoir des clients')
        for who in (self.manager, self.employee):
            r = self.go(who, 'customer_list')
            self.assertContains(r, 'Jean Dupont')
            self.assertNotContains(r, 'À recevoir des clients')

    def test_filters(self):
        self.debt()
        c2 = register_customer(pub_id=self.pub.pk, user=self.employee,
                               name='Paul Neuf', phone='677000111')
        self.assertContains(self.go(self.owner, 'customer_list', filtre='doivent'), 'Jean Dupont')
        self.assertNotContains(self.go(self.owner, 'customer_list', filtre='doivent'), 'Paul Neuf')
        self.assertContains(self.go(self.owner, 'customer_list', filtre='approuver'), 'Paul Neuf')
        self.assertNotContains(self.go(self.owner, 'customer_list', filtre='retard'), 'Jean Dupont')
        self.assertEqual(self.go(self.owner, 'customer_list', filtre='nope').status_code, 200)

    def test_overdue_sorted_by_days_late_with_whatsapp_reminder(self):
        s1 = self.debt()
        c2 = approve_customer(
            customer_id=register_customer(pub_id=self.pub.pk, user=self.employee,
                                          name='Zoe Retard', phone='677000222').pk,
            user=self.owner, credit_limit='50000')
        s2 = self.bill()
        complete_sale_on_credit(sale_id=s2.pk, customer_id=c2.pk, user=self.manager)
        today = timezone.localdate()
        Sale.objects.filter(pk=s1.pk).update(due_date=today - timedelta(days=3))
        Sale.objects.filter(pk=s2.pk).update(due_date=today - timedelta(days=20))
        r = self.go(self.owner, 'customer_list', filtre='retard')
        page = r.content.decode()
        self.assertLess(page.index('Zoe Retard'), page.index('Jean Dupont'))
        self.assertContains(r, '20 jours de retard')
        self.assertContains(r, 'https://wa.me/237677000222?text=')

    def test_employee_can_register_and_owner_is_notified(self):
        from core.models import Notification
        r = self.do(self.employee, 'customer_new', (), {
            'name': 'Marie', 'phone': '655 44 33 22'})
        self.assertEqual(r.status_code, 302)
        c = Customer.objects.get(name='Marie')
        self.assertEqual(c.status, 'PENDING')
        self.assertEqual(c.phone, '+237655443322')
        self.assertTrue(Notification.objects.filter(
            dedupe_key=f'customer_pending:{c.pk}').exists())

    def test_register_errors_keep_input(self):
        r = self.do(self.employee, 'customer_new', (), {'name': 'X', 'phone': '123'})
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'value="X"', status_code=400)
        r = self.do(self.employee, 'customer_new', (), {'name': 'Dup', 'phone': '699123456'})
        self.assertEqual(r.status_code, 400)

    def test_other_pubs_customer_is_404(self):
        from core.models import Pub
        other = Pub.objects.create(name='Autre', currency='XAF', timezone='Africa/Douala')
        c = Customer.objects.create(pub=other, name='Ailleurs', phone='+237699000999')
        self.assertEqual(self.go(self.owner, 'customer_detail', c.pk).status_code, 404)
        self.assertEqual(self.do(self.owner, 'customer_block', (c.pk,), {'reason': 'x'}).status_code, 404)


class OwnerActionTests(CustomerScreenBase):

    def pending(self):
        return register_customer(pub_id=self.pub.pk, user=self.employee,
                                 name='Nouveau', phone='677123123')

    def test_only_owner_approves(self):
        c = self.pending()
        self.do(self.manager, 'customer_approve', (c.pk,), {'credit_limit': '1000', 'credit_term_days': '7'})
        c.refresh_from_db()
        self.assertEqual(c.status, 'PENDING')
        self.do(self.owner, 'customer_approve', (c.pk,), {'credit_limit': '1000', 'credit_term_days': '7'})
        c.refresh_from_db()
        self.assertEqual(c.status, 'APPROVED')
        self.assertEqual(c.credit_limit, 1000)

    def test_block_unblock_and_terms_owner_only(self):
        c = self.customer
        self.do(self.manager, 'customer_block', (c.pk,), {'reason': 'x'})
        c.refresh_from_db()
        self.assertEqual(c.status, 'APPROVED')
        self.do(self.owner, 'customer_block', (c.pk,), {'reason': ''})
        c.refresh_from_db()
        self.assertEqual(c.status, 'APPROVED')
        self.do(self.owner, 'customer_block', (c.pk,), {'reason': 'Impayés'})
        c.refresh_from_db()
        self.assertEqual(c.status, 'BLOCKED')
        self.do(self.owner, 'customer_unblock', (c.pk,), {'reason': 'Réglé'})
        c.refresh_from_db()
        self.assertEqual(c.status, 'APPROVED')
        self.do(self.manager, 'customer_terms', (c.pk,), {'credit_limit': '1', 'reason': 'x'})
        c.refresh_from_db()
        self.assertEqual(c.credit_limit, 50000)
        self.do(self.owner, 'customer_terms', (c.pk,), {'credit_limit': '70000', 'reason': 'Fidèle'})
        c.refresh_from_db()
        self.assertEqual(c.credit_limit, 70000)

    def test_owner_controls_hidden_from_manager(self):
        r = self.go(self.manager, 'customer_detail', self.customer.pk)
        self.assertNotContains(r, 'Modifier')
        self.assertNotContains(r, 'Bloquer ce client')

    def test_write_off_owner_only_with_reason(self):
        sale = self.debt()
        args = (self.customer.pk,)
        data = {'sale_id': sale.pk, 'reason': 'Client parti'}
        self.do(self.manager, 'customer_writeoff', args, data)
        self.assertEqual(CreditWriteOff.objects.count(), 0)
        self.do(self.owner, 'customer_writeoff', args, dict(data, reason=''))
        self.assertEqual(CreditWriteOff.objects.count(), 0)
        self.do(self.owner, 'customer_writeoff', args, data)
        self.assertEqual(CreditWriteOff.objects.count(), 1)
        self.assertContains(self.go(self.owner, 'customer_detail', self.customer.pk),
                            'Ce client ne doit rien')

    def test_write_off_sale_must_belong_to_customer(self):
        other = self.bill()
        r = self.do(self.owner, 'customer_writeoff', (self.customer.pk,),
                    {'sale_id': other.pk, 'reason': 'x'})
        self.assertEqual(r.status_code, 404)


class RepaymentScreenTests(CustomerScreenBase):

    def test_manager_repays_oldest_first_and_balance_drops(self):
        sale = self.debt()
        total = sale.total_amount
        c = self.login(self.manager)
        c.post(reverse('web:customer_repay', args=[self.customer.pk]), {
            'method': 'CASH', 'amount': '100', 'key': str(uuid4())})
        r = c.get(reverse('web:customer_detail', args=[self.customer.pk]))
        self.assertContains(r, 'Remboursement enregistré')
        self.assertEqual(Payment.objects.filter(sale=sale, kind='PAYMENT').count(), 1)
        from sales import credit_math
        self.assertEqual(
            credit_math.customer_position(self.customer)['outstanding'], total - 100)

    def test_employee_cannot_repay_and_form_hidden(self):
        sale = self.debt()
        before = Payment.objects.count()
        self.do(self.employee, 'customer_repay', (self.customer.pk,), {
            'method': 'CASH', 'amount': '100', 'key': str(uuid4())})
        self.assertEqual(Payment.objects.count(), before)
        r = self.go(self.employee, 'customer_detail', self.customer.pk)
        self.assertNotContains(r, 'Encaisser un remboursement')

    def test_over_repayment_rejected_and_double_post_idempotent(self):
        sale = self.debt()
        self.do(self.manager, 'customer_repay', (self.customer.pk,), {
            'method': 'CASH', 'amount': str(sale.total_amount + 1), 'key': str(uuid4())})
        self.assertEqual(Payment.objects.filter(sale=sale, kind='PAYMENT').count(), 0)
        key = str(uuid4())
        for _ in range(2):
            self.do(self.manager, 'customer_repay', (self.customer.pk,), {
                'method': 'CASH', 'amount': '100', 'key': key})
        self.assertEqual(Payment.objects.filter(sale=sale, kind='PAYMENT').count(), 1)

    def test_momo_needs_reference(self):
        sale = self.debt()
        self.do(self.manager, 'customer_repay', (self.customer.pk,), {
            'method': 'MTN_MOMO', 'amount': '100', 'key': str(uuid4())})
        self.assertEqual(Payment.objects.filter(sale=sale, kind='PAYMENT').count(), 0)

    def test_statement_whatsapp_link(self):
        self.debt()
        r = self.go(self.manager, 'customer_detail', self.customer.pk)
        self.assertContains(r, 'https://wa.me/237699123456?text=')
        self.assertContains(r, 'Envoyer le relevé')


class CreditAtPaymentTests(CustomerScreenBase):

    def test_manager_puts_note_on_credit(self):
        sale = self.bill()
        r = self.do(self.manager, 'sale_credit', (sale.pk,), {'customer_id': self.customer.pk})
        self.assertEqual(r.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'COMPLETED')
        self.assertEqual(sale.customer_id, self.customer.pk)
        self.assertEqual(sale.credit_amount, sale.total_amount)

    def test_partial_payment_then_rest_on_credit(self):
        sale = self.bill()
        self.login(self.manager).post(reverse('web:sale_pay', args=[sale.pk]), {
            'method': 'CASH', 'amount': '100', 'key': str(uuid4())})
        self.do(self.manager, 'sale_credit', (sale.pk,), {'customer_id': self.customer.pk})
        sale.refresh_from_db()
        self.assertEqual(sale.credit_amount, sale.total_amount - 100)

    def test_employee_cannot_and_sale_stays_open(self):
        sale = self.bill()
        self.do(self.employee, 'sale_credit', (sale.pk,), {'customer_id': self.customer.pk})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')
        r = self.go(self.employee, 'sale_credit_page', sale.pk)
        self.assertContains(r, 'Demandez à un gérant')
        self.assertNotContains(r, 'Choisir')

    def test_pending_blocked_overdue_and_over_limit_are_refused_with_reason(self):
        sale = self.bill()
        pending = register_customer(pub_id=self.pub.pk, user=self.employee,
                                    name='Pending', phone='677111222')
        r = self.go(self.manager, 'sale_credit_page', sale.pk)
        self.assertContains(r, 'En attente d’approbation')
        self.do(self.manager, 'sale_credit', (sale.pk,), {'customer_id': pending.pk})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')
        Customer.objects.filter(pk=self.customer.pk).update(credit_limit=Decimal('10'))
        self.assertContains(self.go(self.manager, 'sale_credit_page', sale.pk),
                            'dépasse sa limite')
        Customer.objects.filter(pk=self.customer.pk).update(
            credit_limit=Decimal('50000'), status='BLOCKED')
        self.assertContains(self.go(self.manager, 'sale_credit_page', sale.pk), 'Client bloqué')
        Customer.objects.filter(pk=self.customer.pk).update(status='APPROVED')
        old = self.debt()
        Sale.objects.filter(pk=old.pk).update(due_date=timezone.localdate() - timedelta(days=2))
        self.assertContains(self.go(self.manager, 'sale_credit_page', sale.pk), 'en retard')
        self.do(self.manager, 'sale_credit', (sale.pk,), {'customer_id': self.customer.pk})
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'OPEN')

    def test_credit_button_only_while_something_is_owed(self):
        sale = self.bill()
        r = self.login(self.manager).get(reverse('web:sale_detail', args=[sale.pk]))
        self.assertContains(r, 'Mettre le reste sur crédit')
        empty = self.bill(items=0)
        r = self.login(self.manager).get(reverse('web:sale_detail', args=[empty.pk]))
        self.assertNotContains(r, 'Mettre le reste sur crédit')

    def test_completed_sale_redirects_away_from_credit_page(self):
        sale = self.debt()
        r = self.go(self.manager, 'sale_credit_page', sale.pk)
        self.assertEqual(r.status_code, 302)

    def test_menu_links_clients(self):
        r = self.go(self.employee, 'sale_list')
        self.assertContains(r, reverse('web:customer_list'))
