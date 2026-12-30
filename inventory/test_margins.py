from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from finance.margins import margin_report
from sales.models import SaleItem
from sales.services import complete_sale

from . import pricing
from .models import PriceSuggestion
from .test_purchasing import PurchBase
from . import purchasing as pur

D = Decimal


class PriceSuggestionTests(PurchBase):

    def received(self, selling='1200', cost='12000', qty='2'):
        d = self.draft()
        pur.add_delivery_item(
            delivery_id=d.pk, user=self.manager,
            product_unit_id=self.beer_crate.pk, quantity=qty,
            unit_cost=cost, selling_price=selling)
        pur.receive(delivery_id=d.pk, user=self.manager)
        return d

    def test_different_price_becomes_a_pending_suggestion(self):
        self.received('1200')
        s = PriceSuggestion.objects.get()
        self.assertEqual(s.sale_unit, self.beer_bottle)
        self.assertEqual((s.old_price, s.new_price), (D('1000'), D('1200')))
        self.assertEqual(s.status, 'PENDING')
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1000'))

    def test_same_or_blank_price_makes_none(self):
        self.received('1000')
        self.received('')
        self.assertEqual(PriceSuggestion.objects.count(), 0)

    def test_cashier_selling_price_ignored(self):
        d = self.draft(user=self.cashier)
        it = pur.add_delivery_item(
            delivery_id=d.pk, user=self.cashier,
            product_unit_id=self.beer_crate.pk, quantity='1',
            unit_cost='5', selling_price='1500')
        self.assertIsNone(it.selling_price)

    def test_bad_selling_price_refused(self):
        d = self.draft()
        with self.assertRaises(ValidationError):
            pur.add_delivery_item(
                delivery_id=d.pk, user=self.manager,
                product_unit_id=self.beer_crate.pk, quantity='1',
                unit_cost='5', selling_price='abc')

    def test_apply_changes_price_with_history(self):
        self.received('1200')
        s = PriceSuggestion.objects.get()
        pricing.apply_suggestion(pub_id=self.pub.pk, user=self.owner,
                                 suggestion_id=s.pk)
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1200'))
        self.assertEqual(self.beer_bottle.price_history.count(), 1)
        s.refresh_from_db()
        self.assertEqual(s.status, 'APPLIED')
        with self.assertRaises(ValidationError):
            pricing.apply_suggestion(pub_id=self.pub.pk, user=self.owner,
                                     suggestion_id=s.pk)

    def test_dismiss_keeps_price(self):
        self.received('1200')
        s = PriceSuggestion.objects.get()
        pricing.dismiss_suggestion(pub_id=self.pub.pk, user=self.manager,
                                   suggestion_id=s.pk)
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1000'))
        s.refresh_from_db()
        self.assertEqual(s.status, 'DISMISSED')

    def test_newer_batch_replaces_waiting_suggestion(self):
        self.received('1200')
        self.received('1300')
        states = sorted(PriceSuggestion.objects.values_list('status', 'new_price'))
        self.assertEqual(states, [('DISMISSED', D('1200')), ('PENDING', D('1300'))])

    def test_only_managers_decide(self):
        self.received('1200')
        s = PriceSuggestion.objects.get()
        for user in (self.cashier, self.employee, self.outsider):
            with self.assertRaises(Exception):
                pricing.apply_suggestion(pub_id=self.pub.pk, user=user,
                                         suggestion_id=s.pk)

    def test_other_pub_cannot_touch(self):
        self.received('1200')
        s = PriceSuggestion.objects.get()
        with self.assertRaises(Exception):
            pricing.apply_suggestion(pub_id=self.pub.pk, user=self.other_owner,
                                     suggestion_id=s.pk)


class MarginTests(PurchBase):

    def sell(self, unit=None, qty='4'):
        sale = self.new_sale()
        self.add(sale, unit=unit, qty=qty)
        self.pay(sale)
        return complete_sale(sale_id=sale.pk, user=self.cashier)

    def report(self, user=None):
        today = timezone.localdate()
        return margin_report(pub_id=self.pub.pk, user=user or self.manager,
                             start=today - timedelta(days=1), end=today)

    def test_cost_saved_on_the_line(self):
        self.sell(qty='4')
        item = SaleItem.objects.get()
        self.assertEqual(item.cost_total, D('2000.00'))  # 4 x 500

    def test_later_cost_change_does_not_alter_old_sale(self):
        self.sell(qty='4')
        self.balance.average_unit_cost = D('900')
        self.balance.save()
        self.assertEqual(SaleItem.objects.get().cost_total, D('2000.00'))

    def test_report_totals_and_margin(self):
        self.sell(qty='4')   # sales 4000, cost 2000
        r = self.report()
        t = r['totals']
        self.assertEqual((t['sales'], t['cost'], t['margin']),
                         (D('4000'), D('2000'), D('2000')))
        self.assertEqual(t['percent'], D('50'))
        self.assertEqual(t['uncosted'], D('0'))
        self.assertEqual(len(r['rows']), 1)

    def test_product_without_cost_is_left_out_and_listed(self):
        self.sell(qty='2')
        self.sell(unit=self.snack_unit, qty='2')   # untracked: no cost
        r = self.report()
        self.assertEqual(r['totals']['sales'], D('3000'))
        self.assertEqual(r['totals']['costed_sales'], D('2000'))
        self.assertEqual(r['totals']['uncosted'], D('1000'))
        self.assertEqual([m['product_name'] for m in r['missing']], ['Test Snack'])

    def test_purchases_counted_on_reception_day(self):
        d = self.draft()
        pur.add_delivery_item(
            delivery_id=d.pk, user=self.manager,
            product_unit_id=self.beer_crate.pk, quantity='2', unit_cost='12000')
        pur.receive(delivery_id=d.pk, user=self.manager)
        self.assertEqual(self.report()['totals']['purchases'], D('24000'))

    def test_voided_sale_not_counted(self):
        from sales.services import void_sale
        s = self.sell(qty='4')
        void_sale(sale_id=s.pk, user=self.manager, reason='Erreur')
        self.assertEqual(self.report()['totals']['sales'], D('0'))

    def test_managers_only_and_swapped_dates(self):
        for user in (self.cashier, self.employee, self.outsider):
            with self.assertRaises(Exception):
                self.report(user)
        today = timezone.localdate()
        r = margin_report(pub_id=self.pub.pk, user=self.owner,
                          start=today, end=today - timedelta(days=3))
        self.assertLess(r['start'], r['end'])
