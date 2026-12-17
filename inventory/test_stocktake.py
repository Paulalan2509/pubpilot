"""Counts, incidents, adjustments, history and loss report."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import AuditEvent, Notification, PubSetting
from sales.tests import SalesTestBase

from . import stocktake as st
from .models import (
    StockBalance, StockCount, StockCountItem, StockIncident, StockMovement)

D = Decimal


class Base(SalesTestBase):

    def qty(self, product=None):
        return StockBalance.objects.get(product=product or self.beer).quantity

    def start(self, user=None, **kw):
        return st.start_count(pub_id=self.pub.pk, user=user or self.manager,
                              **kw)

    def fill(self, count, counted, user=None, reason='MISCOUNT'):
        """counted: {product: qty}. Items not listed are counted as expected."""
        for item in count.items.select_related('product'):
            q = counted.get(item.product, item.expected_quantity)
            diff = q != item.expected_quantity
            st.enter_count(count_id=count.pk, item_id=item.pk, quantity=q,
                           user=user or self.manager,
                           reason=reason if diff else '')


class CountTests(Base):

    def test_only_managers_start(self):
        for u in (self.cashier, self.employee, self.outsider):
            with self.assertRaises(ValidationError):
                self.start(u)

    def test_start_snapshots_expected(self):
        c = self.start()
        item = c.items.get(product=self.beer)
        self.assertEqual(item.expected_quantity, D('20'))
        self.assertIsNone(item.counted_quantity)

    def test_only_one_open_count(self):
        self.start()
        with self.assertRaises(ValidationError):
            self.start()

    def test_scope_by_category(self):
        c = self.start(category_id=self.beer.category_id)
        self.assertTrue(all(i.product.category_id == self.beer.category_id
                            for i in c.items.select_related('product')))

    def test_cannot_validate_incomplete(self):
        c = self.start()
        with self.assertRaises(ValidationError):
            st.validate_count(count_id=c.pk, user=self.manager)

    def test_difference_needs_reason(self):
        c = self.start()
        for item in c.items.all():
            st.enter_count(count_id=c.pk, item_id=item.pk,
                           quantity=item.expected_quantity - 1
                           if item.expected_quantity else 0,
                           user=self.manager)
        with self.assertRaises(ValidationError):
            st.validate_count(count_id=c.pk, user=self.manager)

    def test_small_loss_applies_for_manager(self):
        c = self.start()
        self.fill(c, {self.beer: D('19')})
        c = st.validate_count(count_id=c.pk, user=self.manager)
        self.assertEqual(c.status, StockCount.Status.APPROVED)
        self.assertEqual(self.qty(), D('19'))
        m = StockMovement.objects.get(product=self.beer,
                                      movement_type='STOCK_ADJUSTMENT')
        self.assertEqual(m.quantity_delta, D('-1'))

    def test_matching_count_changes_nothing(self):
        c = self.start()
        self.fill(c, {})
        st.validate_count(count_id=c.pk, user=self.manager)
        self.assertEqual(self.qty(), D('20'))
        self.assertFalse(StockMovement.objects.filter(
            movement_type='STOCK_ADJUSTMENT').exists())

    def test_big_percent_goes_to_owner(self):
        c = self.start()
        self.fill(c, {self.beer: D('10')})  # 50 % short
        c = st.validate_count(count_id=c.pk, user=self.manager)
        self.assertEqual(c.status, StockCount.Status.SUBMITTED)
        self.assertEqual(self.qty(), D('20'))
        self.assertTrue(Notification.objects.filter(
            pub=self.pub, title='Inventaire à valider').exists())
        with self.assertRaises(ValidationError):
            st.validate_count(count_id=c.pk, user=self.manager)
        c = st.validate_count(count_id=c.pk, user=self.owner)
        self.assertEqual(c.status, StockCount.Status.APPROVED)
        self.assertEqual(self.qty(), D('10'))

    def test_big_total_goes_to_owner(self):
        PubSetting.objects.get_or_create(pub=self.pub)
        st.set_thresholds(pub_id=self.pub.pk, user=self.owner,
                          total='400', percent='90')
        c = self.start()
        self.fill(c, {self.beer: D('19')})  # 1 x 500 = 500 > 400
        c = st.validate_count(count_id=c.pk, user=self.manager)
        self.assertEqual(c.status, StockCount.Status.SUBMITTED)

    def test_owner_validates_big_count_directly(self):
        c = self.start(self.owner)
        self.fill(c, {self.beer: D('5')}, user=self.owner)
        c = st.validate_count(count_id=c.pk, user=self.owner)
        self.assertEqual(c.status, StockCount.Status.APPROVED)

    def test_owner_returns_count(self):
        c = self.start()
        self.fill(c, {self.beer: D('10')})
        st.validate_count(count_id=c.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            st.return_count(count_id=c.pk, user=self.manager, reason='x')
        c = st.return_count(count_id=c.pk, user=self.owner, reason='Recompter')
        self.assertEqual(c.status, StockCount.Status.RETURNED)
        item = c.items.get(product=self.beer)
        st.enter_count(count_id=c.pk, item_id=item.pk, quantity='19',
                       user=self.manager, reason='MISCOUNT')
        c = st.validate_count(count_id=c.pk, user=self.manager)
        self.assertEqual(c.status, StockCount.Status.APPROVED)

    def test_sales_during_count_are_kept(self):
        c = self.start()
        self.fill(c, {self.beer: D('19')})
        st.adjust_stock(pub_id=self.pub.pk, user=self.manager,
                        product_id=self.beer.pk, delta='-2',
                        reason='Vente pendant le comptage')
        before = self.qty()
        self.assertLess(before, D('20'))
        st.validate_count(count_id=c.pk, user=self.manager)
        self.assertEqual(self.qty(), before - D('1'))

    def test_cancel_count_frees_the_slot(self):
        c = self.start()
        with self.assertRaises(ValidationError):
            st.cancel_count(count_id=c.pk, user=self.manager, reason='')
        st.cancel_count(count_id=c.pk, user=self.manager, reason='Test')
        self.assertEqual(self.start().status, StockCount.Status.DRAFT)

    def test_validated_count_is_locked(self):
        c = self.start()
        self.fill(c, {})
        st.validate_count(count_id=c.pk, user=self.manager)
        item = c.items.first()
        with self.assertRaises(ValidationError):
            st.enter_count(count_id=c.pk, item_id=item.pk, quantity='1',
                           user=self.manager)

    def test_whole_numbers_only_for_bottles(self):
        c = self.start()
        item = c.items.get(product=self.beer)
        with self.assertRaises(ValidationError):
            st.enter_count(count_id=c.pk, item_id=item.pk, quantity='1.5',
                           user=self.manager)
        with self.assertRaises(ValidationError):
            st.enter_count(count_id=c.pk, item_id=item.pk, quantity='-1',
                           user=self.manager)

    def test_review_values_loss(self):
        c = self.start()
        self.fill(c, {self.beer: D('18')})
        review = st.count_review(c)
        self.assertEqual(review['loss'], D('1000'))  # 2 x 500
        self.assertTrue(review['complete'])

    def test_thresholds_owner_only(self):
        with self.assertRaises(ValidationError):
            st.set_thresholds(pub_id=self.pub.pk, user=self.manager,
                              total='1', percent='1')
        with self.assertRaises(ValidationError):
            st.set_thresholds(pub_id=self.pub.pk, user=self.owner,
                              total='-5', percent='10')
        with self.assertRaises(ValidationError):
            st.set_thresholds(pub_id=self.pub.pk, user=self.owner,
                              total='5', percent='0')
        st.set_thresholds(pub_id=self.pub.pk, user=self.owner,
                          total='5000', percent='5')
        self.assertEqual(st.get_thresholds(self.pub), (D('5000'), D('5')))


class IncidentTests(Base):

    def report(self, user, **kw):
        data = dict(pub_id=self.pub.pk, user=user, product_id=self.beer.pk,
                    incident_type='BREAKAGE', quantity='2',
                    description='Tombé du plateau')
        data.update(kw)
        return st.report_incident(**data)

    def test_waitress_report_waits(self):
        i = self.report(self.employee)
        self.assertEqual(i.status, StockIncident.Status.OPEN)
        self.assertEqual(self.qty(), D('20'))

    def test_manager_report_applies_at_once(self):
        i = self.report(self.manager)
        self.assertEqual(i.status, StockIncident.Status.APPLIED)
        self.assertEqual(self.qty(), D('18'))
        m = StockMovement.objects.get(movement_type='BREAKAGE')
        self.assertEqual(m.quantity_delta, D('-2'))

    def test_outsider_cannot_report(self):
        with self.assertRaises(ValidationError):
            self.report(self.outsider)

    def test_accept_applies_and_cannot_repeat(self):
        i = self.report(self.cashier)
        st.review_incident(incident_id=i.pk, user=self.manager, accept=True)
        self.assertEqual(self.qty(), D('18'))
        with self.assertRaises(ValidationError):
            st.review_incident(incident_id=i.pk, user=self.manager,
                               accept=True)
        self.assertEqual(self.qty(), D('18'))

    def test_dismiss_needs_note_and_keeps_stock(self):
        i = self.report(self.employee)
        with self.assertRaises(ValidationError):
            st.review_incident(incident_id=i.pk, user=self.manager,
                               accept=False)
        i = st.review_incident(incident_id=i.pk, user=self.manager,
                               accept=False, note='Faux')
        self.assertEqual(i.status, StockIncident.Status.DISMISSED)
        self.assertEqual(self.qty(), D('20'))

    def test_waitress_cannot_review(self):
        i = self.report(self.employee)
        with self.assertRaises(ValidationError):
            st.review_incident(incident_id=i.pk, user=self.employee,
                               accept=True)

    def test_more_than_stock_is_refused(self):
        with self.assertRaises(ValidationError):
            self.report(self.manager, quantity='500')
        self.assertEqual(self.qty(), D('20'))

    def test_description_required_and_types_checked(self):
        with self.assertRaises(ValidationError):
            self.report(self.manager, description=' ')
        with self.assertRaises(ValidationError):
            self.report(self.manager, incident_type='NOPE')
        with self.assertRaises(ValidationError):
            self.report(self.manager, quantity='0')

    def test_theft_notifies_owner(self):
        self.report(self.employee, incident_type='THEFT')
        self.assertTrue(Notification.objects.filter(
            pub=self.pub, title='Vol suspecté signalé').exists())

    def test_other_pub_product_refused(self):
        other = self.other_pub.products.first() if hasattr(
            self.other_pub, 'products') else None
        if other is None:
            self.skipTest('no product in other pub')
        with self.assertRaises(ValidationError):
            self.report(self.manager, product_id=other.pk)


class AdjustmentTests(Base):

    def test_plus_and_minus(self):
        st.adjust_stock(pub_id=self.pub.pk, user=self.manager,
                        product_id=self.beer.pk, delta='+5', reason='Erreur')
        self.assertEqual(self.qty(), D('25'))
        st.adjust_stock(pub_id=self.pub.pk, user=self.owner,
                        product_id=self.beer.pk, delta='-3', reason='Erreur')
        self.assertEqual(self.qty(), D('22'))
        self.assertTrue(AuditEvent.objects.filter(
            pub=self.pub, action='stock.adjusted').count() == 2)

    def test_rules(self):
        kw = dict(pub_id=self.pub.pk, product_id=self.beer.pk)
        with self.assertRaises(ValidationError):
            st.adjust_stock(user=self.cashier, delta='1', reason='x', **kw)
        with self.assertRaises(ValidationError):
            st.adjust_stock(user=self.manager, delta='1', reason='', **kw)
        with self.assertRaises(ValidationError):
            st.adjust_stock(user=self.manager, delta='0', reason='x', **kw)
        with self.assertRaises(ValidationError):
            st.adjust_stock(user=self.manager, delta='-99', reason='x', **kw)
        self.assertEqual(self.qty(), D('20'))

    def test_two_identical_adjustments_both_apply(self):
        for _ in range(2):
            st.adjust_stock(pub_id=self.pub.pk, user=self.manager,
                            product_id=self.beer.pk, delta='1', reason='x')
        self.assertEqual(self.qty(), D('22'))


class ReportTests(Base):

    def test_history_and_losses(self):
        st.report_incident(pub_id=self.pub.pk, user=self.manager,
                           product_id=self.beer.pk, incident_type='BREAKAGE',
                           quantity='2', description='x')
        st.report_incident(pub_id=self.pub.pk, user=self.manager,
                           product_id=self.beer.pk,
                           incident_type='COMPLIMENTARY', quantity='1',
                           description='Offert')
        hist = st.movement_history(pub_id=self.pub.pk, user=self.manager,
                                   product_id=self.beer.pk)
        self.assertEqual(len(hist), 2)
        now = timezone.localdate()
        rep = st.loss_report(pub_id=self.pub.pk, user=self.manager,
                             year=now.year, month=now.month)
        self.assertEqual(rep['totals']['loss'], D('1000'))
        self.assertEqual(rep['totals']['given'], D('500'))
        self.assertEqual(len(rep['by_type']), 2)

    def test_reports_are_manager_only(self):
        now = timezone.localdate()
        with self.assertRaises(ValidationError):
            st.loss_report(pub_id=self.pub.pk, user=self.cashier,
                           year=now.year, month=now.month)
        with self.assertRaises(ValidationError):
            st.movement_history(pub_id=self.pub.pk, user=self.employee,
                                product_id=self.beer.pk)
