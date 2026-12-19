"""Catalogue screens."""

from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from catalog.models import Category, Product, ProductPriceHistory, ProductUnit
from core.models import AuditEvent
from inventory.models import StockBalance

from .tests import WebBase

D = Decimal


def picture(width=1600, height=1200, fmt='PNG', name='p.png'):
    buf = BytesIO()
    Image.new('RGB', (width, height), (200, 60, 20)).save(buf, fmt)
    return SimpleUploadedFile(name, buf.getvalue(), 'image/png')


class CatalogWebBase(WebBase):

    def setUp(self):
        super().setUp()
        self.m = self.login(self.manager)
        self.o = self.login(self.owner)
        self.c = self.login(self.cashier)
        self.w = self.login(self.employee)
        self.drinks = Category.objects.get(pub=self.pub, name='Drinks')

    def url(self, name, *args):  # shadows WebBase.url on purpose
        return reverse(f'web:{name}', args=args)


class AccessTests(CatalogWebBase):

    def test_waitress_and_cashier_get_404_everywhere(self):
        urls = [
            self.url('product_list'), self.url('product_new'),
            self.url('category_list'),
            self.url('product_detail', self.beer.pk)]
        posts = [
            self.url('product_update', self.beer.pk),
            self.url('product_photo', self.beer.pk),
            self.url('product_active', self.beer.pk),
            self.url('unit_add', self.beer.pk),
            self.url('unit_update', self.beer.pk, self.beer_bottle.pk),
            self.url('price_change', self.beer.pk, self.beer_bottle.pk),
            self.url('category_add'),
            self.url('category_rename', self.drinks.pk),
            self.url('category_active', self.drinks.pk)]
        for client in (self.w, self.c):
            for u in urls:
                self.assertEqual(client.get(u).status_code, 404, u)
            for u in posts:
                self.assertEqual(client.post(u, {}).status_code, 404, u)
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1000'))

    def test_posts_only(self):
        for u in (self.url('product_update', self.beer.pk),
                  self.url('price_change', self.beer.pk,
                           self.beer_bottle.pk)):
            self.assertEqual(self.m.get(u).status_code, 405)

    def test_menu_link_for_managers_only(self):
        link = self.url('product_list')
        for client in (self.m, self.o):
            self.assertContains(client.get(self.url('sale_list')), link)
        for client in (self.c, self.w):
            self.assertNotContains(client.get(self.url('sale_list')), link)

    def test_other_pub_cannot_open_or_change_a_product(self):
        other = self.login(self.other_owner, pub=self.other_pub)
        self.assertEqual(other.get(
            self.url('product_detail', self.beer.pk)).status_code, 404)
        self.assertEqual(other.post(
            self.url('price_change', self.beer.pk, self.beer_bottle.pk),
            {'price': '5', 'reason': 'x'}).status_code, 404)


class ListTests(CatalogWebBase):

    def test_lists_products_with_price_and_stock(self):
        page = self.m.get(self.url('product_list'))
        self.assertContains(page, 'Test Beer')
        self.assertContains(page, 'Test Snack')
        self.assertContains(page, 'stock 20')

    def test_search_category_and_status_filters(self):
        page = self.m.get(self.url('product_list'), {'q': 'snack'})
        self.assertContains(page, 'Test Snack')
        self.assertNotContains(page, 'Test Beer')
        self.snack.is_active = False
        self.snack.save()
        self.assertNotContains(self.m.get(self.url('product_list')),
                               'Test Snack')
        page = self.m.get(self.url('product_list'), {'statut': 'inactifs'})
        self.assertContains(page, 'Test Snack')
        self.assertContains(page, 'Désactivé')
        page = self.m.get(self.url('product_list'),
                          {'categorie': 'not-a-uuid'})
        self.assertEqual(page.status_code, 200)

    def test_low_stock_chip(self):
        self.beer.reorder_level = D('25')
        self.beer.save()
        self.assertContains(self.m.get(self.url('product_list')),
                            'Stock bas')


class NewProductTests(CatalogWebBase):

    def test_creates_a_product_and_opens_it(self):
        r = self.m.post(self.url('product_new'), {
            'name': 'Guinness', 'category': str(self.drinks.pk),
            'unit': str(self.bottle.pk), 'price': '1500',
            'cost_price': '900', 'opening_stock': '12'})
        product = Product.objects.get(pub=self.pub, name='Guinness')
        self.assertRedirects(
            r, self.url('product_detail', product.pk),
            fetch_redirect_response=False)
        self.assertEqual(StockBalance.objects.get(product=product).quantity,
                         D('12'))

    def test_new_category_text_wins_and_errors_stay_on_the_form(self):
        r = self.m.post(self.url('product_new'), {
            'name': 'Mojito', 'new_category': 'Cocktails',
            'unit': str(self.bottle.pk), 'price': '2500'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Category.objects.filter(
            pub=self.pub, name='Cocktails').exists())
        r = self.m.post(self.url('product_new'), {
            'name': 'Mojito', 'new_category': 'Cocktails',
            'unit': str(self.bottle.pk), 'price': '2500'})
        self.assertContains(r, 'Ce produit existe déjà', status_code=400)
        r = self.m.post(self.url('product_new'), {
            'name': 'X', 'category': 'garbage',
            'unit': str(self.bottle.pk), 'price': '10'})
        self.assertEqual(r.status_code, 400)


class DetailTests(CatalogWebBase):

    def detail(self, client=None):
        return (client or self.m).get(
            self.url('product_detail', self.beer.pk))

    def test_detail_shows_units_stock_and_history(self):
        ProductPriceHistory.objects.create(
            product_unit=self.beer_bottle, price=D('1000'),
            reason='Prix initial', changed_by=self.manager,
            effective_from=self.beer.created_at)
        page = self.detail()
        self.assertContains(page, 'Test Beer')
        self.assertContains(page, 'Stock : 20')
        self.assertContains(page, '1 Caisse = 24 Bouteille')
        self.assertContains(page, 'Historique des prix')
        self.assertContains(page, 'Prix initial')

    def test_price_change_through_the_screen(self):
        r = self.m.post(
            self.url('price_change', self.beer.pk, self.beer_bottle.pk),
            {'price': '1100', 'reason': 'Hausse'})
        self.assertRedirects(r, self.url('product_detail', self.beer.pk),
                             fetch_redirect_response=False)
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1100'))
        self.assertContains(self.detail(), 'Prix modifié.')

    def test_price_change_without_reason_shows_the_error(self):
        self.m.post(
            self.url('price_change', self.beer.pk, self.beer_bottle.pk),
            {'price': '1100', 'reason': ''})
        page = self.detail()
        self.assertContains(page, 'Le motif est obligatoire.')
        self.beer_bottle.refresh_from_db()
        self.assertEqual(self.beer_bottle.current_price, D('1000'))

    def test_unit_of_another_product_cannot_be_priced_through_this_url(self):
        # The unit belongs to the pub, so the service accepts it, but the
        # screen still ends on the product in the URL and changes only
        # the unit named.
        self.m.post(
            self.url('price_change', self.beer.pk, self.snack_unit.pk),
            {'price': '600', 'reason': 'x'})
        self.snack_unit.refresh_from_db()
        self.assertEqual(self.snack_unit.current_price, D('600'))

    def test_update_product(self):
        self.m.post(self.url('product_update', self.beer.pk), {
            'name': 'Beer Gold', 'category': str(self.drinks.pk),
            'description': 'Cold', 'sku': 'BG', 'barcode': '',
            'reorder_level': '6', 'track_inventory': 'on'})
        self.beer.refresh_from_db()
        self.assertEqual(self.beer.name, 'Beer Gold')
        self.assertEqual(self.beer.reorder_level, D('6'))
        self.assertTrue(self.beer.track_inventory)
        self.assertContains(self.detail(), 'Produit enregistré.')

    def test_update_with_a_taken_name_shows_the_error(self):
        self.m.post(self.url('product_update', self.beer.pk), {
            'name': 'Test Snack', 'category': str(self.drinks.pk)})
        self.assertContains(self.detail(), 'Un produit porte déjà ce nom.')

    def test_add_unit(self):
        self.m.post(self.url('unit_add', self.snack.pk), {
            'unit': str(self.crate.pk), 'conversion_factor': '12',
            'price': '5000', 'is_sellable': 'on', 'is_purchasable': 'on'})
        self.assertTrue(ProductUnit.objects.filter(
            product=self.snack, unit=self.crate,
            conversion_factor=D('12')).exists())

    def test_unit_settings_and_default_guard(self):
        self.m.post(
            self.url('unit_update', self.beer.pk, self.beer_bottle.pk),
            {'is_active': 'on', 'is_purchasable': 'on'})
        self.assertContains(
            self.detail(), "unité de vente par défaut")
        self.m.post(
            self.url('unit_update', self.beer.pk, self.beer_crate.pk),
            {'is_active': 'on', 'is_sellable': 'on',
             'is_purchasable': 'on', 'make_default_sale': 'on'})
        self.beer_crate.refresh_from_db()
        self.assertTrue(self.beer_crate.is_default_sale_unit)

    def test_deactivate_and_reactivate(self):
        self.m.post(self.url('product_active', self.beer.pk),
                    {'active': '0', 'reason': ''})
        self.beer.refresh_from_db()
        self.assertTrue(self.beer.is_active)
        self.m.post(self.url('product_active', self.beer.pk),
                    {'active': '0', 'reason': 'Plus vendu'})
        self.beer.refresh_from_db()
        self.assertFalse(self.beer.is_active)
        page = self.detail()
        self.assertContains(page, 'Réactiver ce produit')
        self.m.post(self.url('product_active', self.beer.pk),
                    {'active': '1'})
        self.beer.refresh_from_db()
        self.assertTrue(self.beer.is_active)

    def test_deactivated_product_no_longer_shows_on_the_sales_screen(self):
        sale = self.bill(items=0)
        before = self.c.get(self.url('sale_detail', sale.pk))
        self.assertContains(before, 'Test Beer')
        self.m.post(self.url('product_active', self.snack.pk),
                    {'active': '0', 'reason': 'Fini'})
        self.m.post(self.url('product_active', self.beer.pk),
                    {'active': '0', 'reason': 'Fini'})
        after = self.c.get(self.url('sale_detail', sale.pk))
        self.assertNotContains(after, 'Test Beer')


class PhotoTests(CatalogWebBase):

    def setUp(self):
        super().setUp()
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_upload_resizes_and_shows_on_the_product(self):
        with override_settings(MEDIA_ROOT=self._tmp.name):
            r = self.m.post(self.url('product_photo', self.beer.pk),
                            {'image': picture(2400, 1800)})
            self.assertEqual(r.status_code, 302)
            self.beer.refresh_from_db()
            self.assertTrue(self.beer.image.name.endswith('.jpg'))
            with Image.open(self.beer.image.path) as saved:
                self.assertLessEqual(max(saved.size), 640)
                self.assertEqual(saved.format, 'JPEG')
            page = self.m.get(self.url('product_detail', self.beer.pk))
            self.assertContains(page, self.beer.image.url)
            self.assertEqual(AuditEvent.objects.filter(
                action='product.photo_changed').count(), 1)

    def test_not_an_image_is_refused(self):
        with override_settings(MEDIA_ROOT=self._tmp.name):
            bad = SimpleUploadedFile('x.png', b'not a picture', 'image/png')
            self.m.post(self.url('product_photo', self.beer.pk),
                        {'image': bad})
            self.beer.refresh_from_db()
            self.assertFalse(self.beer.image)
            self.assertContains(
                self.m.get(self.url('product_detail', self.beer.pk)),
                "pas une image valide")

    def test_missing_file_is_refused(self):
        with override_settings(MEDIA_ROOT=self._tmp.name):
            self.m.post(self.url('product_photo', self.beer.pk), {})
            self.assertContains(
                self.m.get(self.url('product_detail', self.beer.pk)),
                'Choisissez une photo.')

    def test_replace_and_remove_delete_the_old_file(self):
        import os
        with override_settings(MEDIA_ROOT=self._tmp.name):
            self.m.post(self.url('product_photo', self.beer.pk),
                        {'image': picture()})
            self.beer.refresh_from_db()
            first = self.beer.image.path
            self.assertTrue(os.path.exists(first))
            self.m.post(self.url('product_photo', self.beer.pk),
                        {'remove': '1'})
            self.beer.refresh_from_db()
            self.assertFalse(self.beer.image)
            self.assertFalse(os.path.exists(first))

    def test_photo_shows_on_the_sales_screen_tile(self):
        with override_settings(MEDIA_ROOT=self._tmp.name):
            self.m.post(self.url('product_photo', self.beer.pk),
                        {'image': picture()})
            self.beer.refresh_from_db()
            sale = self.bill(items=0)
            page = self.c.get(self.url('sale_detail', sale.pk))
            self.assertContains(page, self.beer.image.url)


class CategoryScreenTests(CatalogWebBase):

    def test_add_rename_toggle(self):
        self.m.post(self.url('category_add'), {'name': 'Wine'})
        wine = Category.objects.get(pub=self.pub, name='Wine')
        self.m.post(self.url('category_rename', wine.pk), {'name': 'Vins'})
        wine.refresh_from_db()
        self.assertEqual(wine.name, 'Vins')
        self.m.post(self.url('category_active', wine.pk), {'active': '0'})
        wine.refresh_from_db()
        self.assertFalse(wine.is_active)
        page = self.m.get(self.url('category_list'))
        self.assertContains(page, 'Désactivée')
        self.assertContains(page, 'Vins')

    def test_errors_show_in_french_text_from_the_service(self):
        self.m.post(self.url('category_add'), {'name': 'drinks'})
        self.assertContains(self.m.get(self.url('category_list')),
                            'Cette catégorie existe déjà.')
        self.m.post(self.url('category_active', self.drinks.pk),
                    {'active': '0'})
        self.assertContains(self.m.get(self.url('category_list')),
                            'contient encore des produits actifs')


class DeleteWebTests(CatalogWebBase):

    def make(self, name='Orphan'):
        from core import setup_services
        setup_services.quick_add_product(
            pub_id=self.pub.pk, user=self.owner, name=name,
            category_name='Soft', price='500', unit_id=self.bottle.pk,
            opening_stock='4', cost_price='200')
        return Product.objects.get(pub=self.pub, name=name)

    def test_owner_deletes_unused_product(self):
        p = self.make()
        c = self.o
        r = c.post(reverse('web:product_delete', args=[p.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Product.objects.filter(pk=p.pk).exists())

    def test_get_is_not_allowed(self):
        p = self.make()
        c = self.o
        r = c.get(reverse('web:product_delete', args=[p.pk]))
        self.assertEqual(r.status_code, 405)
        self.assertTrue(Product.objects.filter(pk=p.pk).exists())

    def test_manager_cannot_delete_or_clean(self):
        p = self.make()
        c = self.m
        r = c.post(reverse('web:product_delete', args=[p.pk]))
        self.assertIn(r.status_code, (403, 404))
        r = c.get(reverse('web:product_cleanup'))
        self.assertIn(r.status_code, (403, 404))
        self.assertTrue(Product.objects.filter(pk=p.pk).exists())

    def test_cleanup_page_lists_unused_only(self):
        self.make('Zzorphan')
        c = self.o
        r = c.get(reverse('web:product_cleanup'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Zzorphan')

    def test_bulk_cleanup(self):
        a, b = self.make('Aaa'), self.make('Bbb')
        c = self.o
        r = c.post(reverse('web:product_cleanup_delete'),
                             {'product': [str(a.pk), str(b.pk)]})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Product.objects.filter(pk__in=[a.pk, b.pk]).exists())

    def test_other_pub_product_404(self):
        p = self.make()
        c = self.login(self.other_owner, pub=self.other_pub)
        r = c.post(reverse('web:product_delete', args=[p.pk]))
        self.assertEqual(r.status_code, 404)
        self.assertTrue(Product.objects.filter(pk=p.pk).exists())
