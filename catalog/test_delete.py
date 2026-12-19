"""Deleting products that have no history."""

from decimal import Decimal

from django.core.exceptions import ValidationError

from core import setup_services
from core.models import AuditEvent
from inventory import stocktake as st
from inventory.models import StockBalance, StockMovement
from sales.tests import SalesTestBase

from . import services as cat
from .models import Product, ProductPriceHistory, ProductUnit

D = Decimal


class DeleteBase(SalesTestBase):

    def fresh(self, stock='0', name='Test Tonic'):
        """A product made from the screen: one unit, a price, opening stock."""
        result = setup_services.quick_add_product(
            pub_id=self.pub.pk, user=self.owner, name=name,
            category_name='Soft', price='500', unit_id=self.bottle.pk,
            opening_stock=stock, cost_price='200')
        return Product.objects.get(pub=self.pub, name=name)

    def delete(self, product, user=None):
        return cat.delete_product(pub_id=self.pub.pk, user=user or self.owner,
                                  product_id=product.pk)


class DeleteTests(DeleteBase):

    def test_unused_product_is_deleted_with_its_leftovers(self):
        p = self.fresh(stock='12')
        self.assertTrue(StockMovement.objects.filter(product=p).exists())
        self.delete(p)
        self.assertFalse(Product.objects.filter(pk=p.pk).exists())
        self.assertFalse(ProductUnit.objects.filter(product_id=p.pk).exists())
        self.assertFalse(StockBalance.objects.filter(product_id=p.pk).exists())
        self.assertFalse(StockMovement.objects.filter(product_id=p.pk).exists())
        self.assertFalse(ProductPriceHistory.objects.filter(
            product_unit__product_id=p.pk).exists())

    def test_deletion_is_audited_with_the_name(self):
        p = self.fresh()
        self.delete(p)
        event = AuditEvent.objects.get(pub=self.pub, action='product.deleted')
        self.assertEqual(event.before['name'], 'Test Tonic')

    def test_sold_product_is_refused(self):
        sale = self.new_sale()
        self.add(sale, self.snack_unit, qty='1')
        with self.assertRaises(ValidationError):
            self.delete(self.snack)
        self.assertTrue(Product.objects.filter(pk=self.snack.pk).exists())

    def test_product_with_a_delivery_movement_is_refused(self):
        p = self.fresh()
        st.adjust_stock(pub_id=self.pub.pk, user=self.manager,
                        product_id=p.pk, delta='5', reason='Test')
        with self.assertRaises(ValidationError):
            self.delete(p)
        self.assertTrue(Product.objects.filter(pk=p.pk).exists())

    def test_counted_product_is_refused(self):
        p = self.fresh(stock='3')
        st.start_count(pub_id=self.pub.pk, user=self.manager)
        with self.assertRaises(ValidationError):
            self.delete(p)

    def test_only_the_owner_deletes(self):
        p = self.fresh()
        for user in (self.manager, self.cashier, self.employee, self.outsider):
            with self.assertRaises(ValidationError):
                self.delete(p, user)
        self.assertTrue(Product.objects.filter(pk=p.pk).exists())

    def test_other_pub_product_cannot_be_reached(self):
        p = self.fresh()
        with self.assertRaises(ValidationError):
            cat.delete_product(pub_id=self.other_pub.pk, user=self.other_owner,
                               product_id=p.pk)
        self.assertTrue(Product.objects.filter(pk=p.pk).exists())

    def test_usage_lists_what_blocks(self):
        sale = self.new_sale()
        self.add(sale, self.snack_unit, qty='1')
        self.assertTrue(cat.product_usage(self.snack))
        self.assertEqual(cat.product_usage(self.fresh()), [])

    def test_unused_list_and_bulk_delete(self):
        a, b = self.fresh(name='Alpha'), self.fresh(name='Beta')
        names = [p.name for p in cat.unused_products(self.pub)]
        self.assertIn('Alpha', names)
        sale = self.new_sale()
        self.add(sale, self.snack_unit, qty='1')
        names = [p.name for p in cat.unused_products(self.pub)]
        self.assertNotIn(self.snack.name, names)
        done, skipped = cat.delete_products(
            pub_id=self.pub.pk, user=self.owner,
            product_ids=[a.pk, b.pk, self.snack.pk])
        self.assertEqual(sorted(done), ['Alpha', 'Beta'])
        self.assertEqual(len(skipped), 1)
        self.assertTrue(Product.objects.filter(pk=self.snack.pk).exists())
