from django.urls import reverse

from finance.register_services import get_open_session, set_require_open_register
from web.tests import WebBase


class RegisterScreenTests(WebBase):

    def counts(self, **extra):
        data = {'count_CASH': '0', 'count_MTN_MOMO': '0', 'count_ORANGE_MOMO': '0'}
        data.update(extra)
        return data

    def test_employee_cannot_open(self):
        c = self.login(self.employee)
        self.assertEqual(c.get(reverse('web:register_open')).status_code, 404)

    def test_cashier_opens_in_two_steps(self):
        c = self.login(self.cashier)
        self.assertContains(c.get(reverse('web:register_open')), 'Comptez')
        r = c.post(reverse('web:register_open'), self.counts(step='compare'))
        self.assertContains(r, 'Confirmer l')
        r = c.post(reverse('web:register_open'), self.counts(step='open'))
        self.assertRedirects(r, reverse('web:sale_list'))
        self.assertIsNotNone(get_open_session(self.pub))
        self.assertContains(c.get(reverse('web:register_open')), 'déjà ouverte')

    def test_missing_count_is_refused_in_french(self):
        c = self.login(self.cashier)
        r = c.post(reverse('web:register_open'), {'step': 'compare', 'count_CASH': ''})
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'Saisissez le montant', status_code=400)

    def test_banner_and_blocked_sale(self):
        set_require_open_register(pub_id=self.pub.pk, user=self.owner, enabled=True)
        c = self.login(self.employee)
        self.assertContains(c.get(reverse('web:sale_list')), 'la vente est bloquée')
        r = c.post(reverse('web:sale_new'), follow=True)
        self.assertContains(r, 'Ouvrez la caisse')

    def test_owner_toggles_requirement(self):
        c = self.login(self.owner)
        c.post(reverse('web:register_requirement'), {'required': 'on'})
        self.assertContains(c.get(reverse('web:closing')), 'checked')
        c.post(reverse('web:register_requirement'), {})
        self.assertNotContains(c.get(reverse('web:closing')), ' checked>')
        self.assertEqual(self.login(self.manager).post(
            reverse('web:register_requirement'), {}).status_code, 404)

    def test_closing_page_shows_state(self):
        c = self.login(self.manager)
        self.assertContains(c.get(reverse('web:closing')), "La caisse n'est pas ouverte")
        c.post(reverse('web:register_open'), self.counts(step='open'))
        self.assertContains(c.get(reverse('web:closing')), 'Caisse ouverte depuis')
