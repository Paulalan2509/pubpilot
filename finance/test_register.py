from decimal import Decimal

from django.core.exceptions import ValidationError

from core.models import PubSetting
from sales.services import open_sale

from .closing_services import close_day, preview_closing, reopen_closing
from .models import RegisterSession
from .register_services import (
    get_open_session, open_register, set_require_open_register,
)
from .test_closing import ClosingBase
from .tests import CASH, MTN, ORANGE, K

D = Decimal


class RegisterTests(ClosingBase):

    def opening(self, cash='0', mtn='0', orange='0', user=None, reasons=None, **kw):
        return open_register(
            pub_id=self.pub.pk, user=user or self.cashier,
            counted={CASH: cash, MTN: mtn, ORANGE: orange},
            reasons=reasons, **kw)

    def test_open_with_exact_count(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        s = self.opening('10000')
        self.assertFalse(s.needs_review)
        self.assertEqual(s.counted[CASH], '10000.00')
        self.assertIsNotNone(get_open_session(self.pub))
        self.assertTrue(self.audit('register.opened').exists())

    def test_difference_needs_reason_and_big_one_is_flagged(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        with self.assertRaises(ValidationError):
            self.opening('9500')
        s = self.opening('9500', reasons={CASH: 'Billet manquant'})
        self.assertFalse(s.needs_review)

    def test_big_difference_flags_owner(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        s = self.opening('5000', reasons={CASH: 'Perdu'})
        self.assertTrue(s.needs_review)
        self.assertTrue(self.audit('register.opened_flagged').exists())

    def test_only_one_open_at_a_time(self):
        self.opening()
        with self.assertRaises(ValidationError):
            self.opening()

    def test_employee_cannot_open(self):
        with self.assertRaises(Exception):
            self.opening(user=self.employee)

    def test_negative_or_bad_amount_refused(self):
        for bad in ('-1', 'abc', '1.234'):
            with self.assertRaises(ValidationError):
                self.opening(bad)

    def test_idempotent(self):
        key = __import__('uuid').uuid4()
        a = self.opening(idempotency_key=key)
        b = self.opening(idempotency_key=key)
        self.assertEqual(a.pk, b.pk)

    def test_closing_starts_from_opening_and_links_it(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        s = self.opening('10000')
        self.sell('3')
        pv = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(pv['opening'][CASH], D('10000'))
        self.assertEqual(pv['expected'][CASH], D('13000'))
        self.assertEqual(pv['summary']['sales_count'], 1)
        c = self.close('13000')
        s.refresh_from_db()
        self.assertEqual(s.closing_id, c.pk)
        self.assertIsNone(get_open_session(self.pub))

    def test_sales_before_opening_are_in_expected_opening_not_double_counted(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.sell('2')  # sold before the register was opened
        s = self.opening('12000')
        self.assertEqual(s.expected[CASH], '12000.00')
        pv = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(pv['expected'][CASH], D('12000'))
        self.assertEqual(pv['summary']['sales_count'], 0)

    def test_opening_counted_replaces_old_shortage(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        self.opening('9000', reasons={CASH: 'Écart de la veille'})
        pv = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(pv['expected'][CASH], D('9000'))

    def test_reopen_closing_reopens_register(self):
        self.opening()
        c = self.close('0')
        self.assertIsNone(get_open_session(self.pub))
        reopen_closing(closing_id=c.pk, user=self.owner, reason='Erreur')
        self.assertIsNotNone(get_open_session(self.pub))

    def test_cannot_reopen_old_closing_while_new_register_open(self):
        self.opening()
        c = self.close('0')
        self.opening()
        with self.assertRaises(ValidationError):
            reopen_closing(closing_id=c.pk, user=self.owner, reason='Erreur')

    def test_second_day_after_closing(self):
        self.opening()
        self.close('0')
        s2 = self.opening()
        self.assertEqual(RegisterSession.objects.count(), 2)
        self.assertIsNone(s2.closing)


class RequirementTests(ClosingBase):

    def test_off_by_default_selling_works(self):
        open_sale(pub_id=self.pub.pk, user=self.employee)

    def test_on_blocks_selling_until_opened(self):
        set_require_open_register(pub_id=self.pub.pk, user=self.owner, enabled=True)
        with self.assertRaises(ValidationError) as cm:
            open_sale(pub_id=self.pub.pk, user=self.employee)
        self.assertIn('Ouvrez la caisse', cm.exception.messages[0])
        open_register(pub_id=self.pub.pk, user=self.cashier,
                      counted={CASH: '0', MTN: '0', ORANGE: '0'})
        open_sale(pub_id=self.pub.pk, user=self.employee)

    def test_only_owner_can_change_it(self):
        with self.assertRaises(Exception):
            set_require_open_register(
                pub_id=self.pub.pk, user=self.manager, enabled=True)
        set_require_open_register(pub_id=self.pub.pk, user=self.owner, enabled=True)
        self.assertTrue(PubSetting.objects.get(pub=self.pub).require_open_register)
