from django.test import Client

from web.tests import WebBase


class PasswordAndMenuTests(WebBase):

    def test_requires_sign_in(self):
        r = Client().get('/compte/mot-de-passe/')
        self.assertEqual(r.status_code, 302)

    def test_screen_shows_for_every_role(self):
        for user in (self.owner, self.manager, self.employee):
            r = self.login(user).get('/compte/mot-de-passe/')
            self.assertContains(r, 'Ancien mot de passe')

    def test_change_password_keeps_session(self):
        self.employee.set_password('OldPass-4821x')
        self.employee.save()
        c = Client()
        c.login(username=self.employee.get_username(), password='OldPass-4821x')
        s = c.session
        s['pub_id'] = self.pub.pk
        s.save()
        r = c.post('/compte/mot-de-passe/', {
            'old_password': 'OldPass-4821x',
            'new_password1': 'Nouveau-7394zq', 'new_password2': 'Nouveau-7394zq'})
        self.assertRedirects(r, '/compte/mot-de-passe/?ok=1')
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.check_password('Nouveau-7394zq'))
        self.assertContains(c.get('/compte/mot-de-passe/?ok=1'), 'Mot de passe changé')

    def test_wrong_old_password_is_refused(self):
        self.owner.set_password('OldPass-4821x')
        self.owner.save()
        c = self.login(self.owner)
        r = c.post('/compte/mot-de-passe/', {
            'old_password': 'wrong', 'new_password1': 'Nouveau-7394zq',
            'new_password2': 'Nouveau-7394zq'})
        self.assertEqual(r.status_code, 200)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password('OldPass-4821x'))

    def test_weak_or_mismatched_password_is_refused(self):
        self.owner.set_password('OldPass-4821x')
        self.owner.save()
        c = self.login(self.owner)
        for new1, new2 in (('12345678', '12345678'), ('Nouveau-7394zq', 'Autre-1111aa')):
            r = c.post('/compte/mot-de-passe/', {
                'old_password': 'OldPass-4821x', 'new_password1': new1, 'new_password2': new2})
            self.assertEqual(r.status_code, 200)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password('OldPass-4821x'))

    def test_plus_sheet_lists_links_by_role(self):
        own = self.login(self.owner).get('/tableau-de-bord/').content.decode()
        emp = self.login(self.employee).get('/tableau-de-bord/').content.decode()
        for text in ('Plus', 'more-sheet', 'Clôture de caisse', 'Réglages', 'Produits'):
            self.assertIn(text, own)
        self.assertIn('Casse et pertes', emp)
        self.assertIn('Changer mon mot de passe', emp)
        for text in ('Clôture de caisse', 'Réglages', 'Produits', 'Livraisons'):
            self.assertNotIn(text, emp.split('id="more-sheet"')[1].split('</nav>')[0])
