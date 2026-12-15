"""Catalogue management: categories, products, units and prices."""

from decimal import Decimal

from django.core.exceptions import ValidationError

from core.models import AuditEvent, Notification
from sales.tests import SalesTestBase

from . import services as cat
from .models import Category, Product, ProductPriceHistory, ProductUnit, Unit

D = Decimal


class CatBase(SalesTestBase):

    def setUp(self):
        super().setUp()
        self.drinks = Category.objects.get(pub=self.pub, name='Drinks')

    def audit(self, action):
        return AuditEvent.objects.filter(pub=self.pub, action=action)

    def update(self, user=None, **kw):
        data = dict(
            pub_id=self.pub.pk, user=user or self.manager,
            product_id=self.beer.pk, name='Test Beer',
            category_id=self.drinks.pk)
        data.update(kw)
        return cat.update_product(**data)


class RoleTests(CatBase):

    def test_waitress_cashier_outsider_and_other_pub_are_refused(self):
        for user in (self.employee, self.cashier, self.outsider):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    cat.add_category(
                        pub_id=self.pub.pk, user=user, name='Wine')
                with self.assertRaises(ValidationError):
                    cat.change_price(
                        pub_id=self.pub.pk, user=user,
                        product_unit_id=self.beer_bottle.pk,
                        new_price='1100', reason='x')
        with self.assertRaises(ValidationError):
            cat.add_category(
                pub_id=self.pub.pk, user=self.other_owner, name='Wine')
        self.assertFalse(Category.objects.filter(name='Wine').exists())

    def test_owner_and_manager_may(self):
        for user, name in ((self.owner, 'Wine'), (self.manager, 'Spirits')):
            cat.add_category(pub_id=self.pub.pk, user=user, name=name)
        self.assertEqual(
            Category.objects.filter(pub=self.pub, name__in=['Wine', 'Spirits']
                                    ).count(), 2)

    def test_a_product_of_another_pub_is_not_reachable(self):
        with self.assertRaises(ValidationError):
            cat.update_product(
                pub_id=self.other_pub.pk, user=self.other_owner,
                product_id=self.beer.pk, name='Hacked',
                category_id=self.drinks.pk)
        self.beer.refresh_from_db()
        self.assertEqual(self.beer.name, 'Test Beer')


class CategoryTests(CatBase):

    def test_duplicates_are_refused_ignoring_case(self):
        with self.assertRaises(ValidationError):
            cat.add_category(pub_id=self.pub.pk, user=self.manager,
                             name=' drinks ')

    def test_rename_and_audit(self):
        cat.rename_category(pub_id=self.pub.pk, user=self.manager,
                            category_id=self.drinks.pk, name='Boissons')
        self.drinks.refresh_from_db()
        self.assertEqual(self.drinks.name, 'Boissons')
        self.assertEqual(self.audit('category.renamed').count(), 1)

    def test_cannot_deactivate_with_active_products(self):
        with self.assertRaises(ValidationError):
            cat.set_category_active(
                pub_id=self.pub.pk, user=self.manager,
                category_id=self.drinks.pk, active=False)

    def test_can_deactivate_an_empty_category_and_back(self):
        empty = cat.add_category(pub_id=self.pub.pk, user=self.manager,
                                 name='Old')
        cat.set_category_active(pub_id=self.pub.pk, user=self.manager,
                                category_id=empty.pk, active=False)
        empty.refresh_from_db()
        self.assertFalse(empty.is_active)
        cat.set_category_active(pub_id=self.pub.pk, user=self.manager,
                                category_id=empty.pk, active=True)
        empty.refresh_from_db()
        self.assertTrue(empty.is_active)


class ProductTests(CatBase):

    def test_update_changes_fields_and_is_audited(self):
        self.update(name='Beer Premium', description='Cold', sku='B1',
                    barcode='123', reorder_level='6')
        self.beer.refresh_from_db()
        self.assertEqual(self.beer.name, 'Beer Premium')
        self.assertEqual(self.beer.sku, 'B1')
        self.assertEqual(self.beer.reorder_level, D('6'))
        event = self.audit('product.updated').get()
        self.assertEqual(event.before['name'], 'Test Beer')
        self.assertEqual(event.after['name'], 'Beer Premium')

    def test_no_change_writes_no_audit(self):
        self.update()
        self.assertEqual(self.audit('product.updated').count(), 0)

    def test_name_sku_and_barcode_must_be_unique_in_the_pub(self):
        with self.assertRaises(ValidationError):
            self.update(name='test snack')
        self.snack.sku = 'S1'
        self.snack.barcode = 'BC'
        self.snack.save()
        with self.assertRaises(ValidationError):
            self.update(sku='S1')
        with self.assertRaises(ValidationError):
            self.update(barcode='BC')

    def test_bad_values_are_refused(self):
        for kw in ({'name': ' '}, {'reorder_level': 'abc'},
                   {'reorder_level': '-1'}, {'category_id': None}):
            with self.subTest(kw=kw):
                with self.assertRaises(ValidationError):
                    self.update(**kw)

    def test_category_of_another_pub_is_refused(self):
        other = Category.objects.create(pub=self.other_pub, name='X')
        with self.assertRaises(ValidationError):
            self.update(category_id=other.pk)

    def test_deactivate_needs_a_reason_and_keeps_history(self):
        with self.assertRaises(ValidationError):
            cat.set_product_active(pub_id=self.pub.pk, user=self.manager,
                                   product_id=self.beer.pk, active=False)
        cat.set_product_active(pub_id=self.pub.pk, user=self.manager,
                               product_id=self.beer.pk, active=False,
                               reason='Plus vendu')
        self.beer.refresh_from_db()
        self.assertFalse(self.beer.is_active)
        self.assertTrue(Product.objects.filter(pk=self.beer.pk).exists())
        cat.set_product_active(pub_id=self.pub.pk, user=self.manager,
                               product_id=self.beer.pk, active=True)
        self.beer.refresh_from_db()
        self.assertTrue(self.beer.is_active)

    def test_cannot_deactivate_a_product_on_an_open_note(self):
        sale = self.new_sale()
        self.add(sale)
        with self.assertRaises(ValidationError):
            cat.set_product_active(pub_id=self.pub.pk, user=self.manager,
                                   product_id=self.beer.pk, active=False,
                                   reason='x')


class UnitTests(CatBase):

    def add_litre(self, **kw):
        data = dict(pub_id=self.pub.pk, user=self.manager,
                    product_id=self.snack.pk, unit_id=self.crate.pk,
                    conversion_factor='12', price='5000')
        data.update(kw)
        return cat.add_product_unit(**data)

    def test_adds_a_crate_with_a_price_history_row(self):
        pu = self.add_litre()
        self.assertEqual(pu.conversion_factor, D('12'))
        self.assertEqual(pu.current_price, D('5000'))
        self.assertEqual(
            ProductPriceHistory.objects.filter(product_unit=pu).count(), 1)
        self.assertFalse(pu.is_default_sale_unit)

    def test_duplicate_unit_and_bad_factors_are_refused(self):
        self.add_litre()
        with self.assertRaises(ValidationError):
            self.add_litre()
        for bad in ('0', '-2', 'abc', '2.5', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.add_litre(unit_id=self.litre.pk,
                                   conversion_factor=bad)

    def test_a_sellable_unit_needs_a_price(self):
        with self.assertRaises(ValidationError):
            self.add_litre(price='0')

    def test_purchase_only_unit_needs_no_price(self):
        pu = self.add_litre(price='0', is_sellable=False)
        self.assertFalse(pu.is_sellable)
        self.assertEqual(pu.current_price, D('0'))

    def test_must_serve_for_selling_or_buying(self):
        with self.assertRaises(ValidationError):
            self.add_litre(is_sellable=False, is_purchasable=False)

    def test_default_sale_unit_cannot_be_switched_off(self):
        with self.assertRaises(ValidationError):
            cat.update_product_unit(
                pub_id=self.pub.pk, user=self.manager,
                product_unit_id=self.beer_bottle.pk, is_sellable=False,
                is_purchasable=True, is_active=True)
        with self.assertRaises(ValidationError):
            cat.update_product_unit(
                pub_id=self.pub.pk, user=self.manager,
                product_unit_id=self.beer_bottle.pk, is_sellable=True,
                is_purchasable=True, is_active=False)

    def test_changing_the_default_moves_it(self):
        cat.update_product_unit(
            pub_id=self.pub.pk, user=self.manager,
            product_unit_id=self.beer_crate.pk, is_sellable=True,
            is_purchasable=True, is_active=True, make_default_sale=True)
        self.beer_bottle.refresh_from_db()
        self.beer_crate.refresh_from_db()
        self.assertTrue(self.beer_crate.is_default_sale_unit)
        self.assertFalse(self.beer_bottle.is_default_sale_unit)
        cat.update_product_unit(
            pub_id=self.pub.pk, user=self.manager,
            product_unit_id=self.beer_bottle.pk, is_sellable=False,
            is_purchasable=True, is_active=True)
        self.beer_bottle.refresh_from_db()
        self.assertFalse(self.beer_bottle.is_sellable)

    def test_factor_cannot_be_edited_through_the_service(self):
        import inspect
        self.assertNotIn(
            'conversion_factor',
            inspect.signature(cat.update_product_unit).parameters)


class PriceTests(CatBase):

    def change(self, price, user=None, reason='Hausse fournisseur', pu=None):
        return cat.change_price(
            pub_id=self.pub.pk, user=user or self.manager,
            product_unit_id=(pu or self.beer_bottle).pk, new_price=price,
            reason=reason)

    def test_change_updates_price_history_and_audit(self):
        self.change('1100')
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1100'))
        entry = ProductPriceHistory.objects.get(
            product_unit=self.beer_bottle)
        self.assertEqual(entry.price, D('1100'))
        self.assertEqual(entry.changed_by, self.manager)
        self.assertEqual(entry.reason, 'Hausse fournisseur')
        event = self.audit('product.price_changed').get()
        self.assertEqual(event.before['price'], '1000.00')

    def test_reason_is_required_and_price_must_be_new_and_valid(self):
        for kw in ({'reason': ' '}, {'price': '1000'}, {'price': '0'},
                   {'price': 'abc'}, {'price': '-5'}, {'price': '10.555'}):
            with self.subTest(kw=kw):
                args = {'price': '1100'}
                args.update(kw)
                with self.assertRaises(ValidationError):
                    self.change(args.pop('price'), **args)
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1000'))

    def test_open_note_keeps_the_price_it_was_sold_at(self):
        sale = self.new_sale()
        item = self.add(sale)
        self.change('1500')
        item.refresh_from_db()
        self.assertEqual(item.unit_price, D('1000'))

    def test_big_change_by_a_manager_alerts_the_owner(self):
        entry = self.change('1300')
        note = Notification.objects.get(
            recipient=self.owner, dedupe_key=f'price_change:{entry.pk}')
        self.assertEqual(note.title, 'Gros changement de prix')

    def test_small_change_or_owner_change_does_not_alert(self):
        self.change('1100')            # +10%
        self.change('1300', user=self.owner)   # big, but by the owner
        self.assertFalse(Notification.objects.filter(
            title='Gros changement de prix').exists())

    def test_price_of_a_non_sellable_unit_cannot_change(self):
        pu = cat.add_product_unit(
            pub_id=self.pub.pk, user=self.manager, product_id=self.snack.pk,
            unit_id=self.crate.pk, conversion_factor='12', price='0',
            is_sellable=False)
        with self.assertRaises(ValidationError):
            self.change('5000', pu=pu)
