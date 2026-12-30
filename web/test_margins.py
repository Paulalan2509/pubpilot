from django.urls import reverse

from inventory import purchasing as pur
from inventory.models import PriceSuggestion
from web.tests import WebBase


class MarginScreenTests(WebBase):

    def delivery_with_price(self):
        sup = pur.create_supplier(pub_id=self.pub.pk, user=self.manager, name='SABC')
        d = pur.create_delivery(pub_id=self.pub.pk, user=self.manager,
                                supplier_id=sup.pk)
        pur.add_delivery_item(
            delivery_id=d.pk, user=self.manager,
            product_unit_id=self.beer_crate.pk, quantity='1',
            unit_cost='12000', selling_price='1200')
        return d

    def test_screens_open_for_managers_only(self):
        for name in ('web:margins', 'web:price_suggestions'):
            self.assertEqual(self.login(self.owner).get(reverse(name)).status_code, 200)
            self.assertEqual(self.login(self.manager).get(reverse(name)).status_code, 200)
            for user in (self.cashier, self.employee):
                self.assertEqual(self.login(user).get(reverse(name)).status_code, 404)

    def test_price_field_on_delivery_and_suggestion_flow(self):
        d = self.delivery_with_price()
        c = self.login(self.manager)
        page = c.get(reverse('web:delivery_detail', args=[d.pk]))
        self.assertContains(page, 'Vente prévue')
        c.post(reverse('web:delivery_receive', args=[d.pk]), {'pay_method': ''})
        self.assertContains(c.get(reverse('web:delivery_list')), 'prix de vente suggéré')
        sugg = PriceSuggestion.objects.get()
        self.assertContains(c.get(reverse('web:price_suggestions')), 'Appliquer')
        c.post(reverse('web:price_suggestion_apply', args=[sugg.pk]))
        self.beer_bottle.refresh_from_db()
        self.assertEqual(int(self.beer_bottle.current_price), 1200)
        self.assertContains(c.get(reverse('web:price_suggestions')), 'Aucun prix')

    def test_margins_page_renders_periods(self):
        c = self.login(self.owner)
        for q in ('', '?periode=7j', '?periode=mois-dernier',
                  '?periode=perso&du=2026-01-01&au=2026-01-31',
                  '?periode=perso&du=nope&au=bad'):
            r = c.get(reverse('web:margins') + q)
            self.assertContains(r, 'Marge brute')

    def test_menu_links_for_managers_only(self):
        own = self.login(self.owner).get(reverse('web:dashboard')).content.decode()
        emp = self.login(self.employee).get(reverse('web:dashboard')).content.decode()
        self.assertIn('Marges', own)
        self.assertNotIn('Prix suggérés', emp)
