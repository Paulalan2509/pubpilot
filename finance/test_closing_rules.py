"""Closing rules added with the closing screen: tolerance, owner notice,
what the preview lists, and who may read the history."""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError

from core.models import Notification, PubSetting

from .closing_services import (
    SMALL_DIFFERENCE,
    get_closing_tolerance,
    list_closings,
    preview_closing,
    set_closing_tolerance,
)
from .models import DailyClosing
from .test_closing import ClosingBase
from .tests import CASH, K

D = Decimal


class ToleranceTests(ClosingBase):

    def test_default_is_one_thousand(self):
        self.assertEqual(get_closing_tolerance(self.pub), SMALL_DIFFERENCE)
        self.assertEqual(SMALL_DIFFERENCE, D('1000'))

    def test_owner_changes_it_and_it_is_audited(self):
        set_closing_tolerance(
            pub_id=self.pub.pk, user=self.owner, amount='5000',
            reason='Busy nights')
        self.assertEqual(get_closing_tolerance(self.pub), D('5000'))
        event = self.audit('daily_closing.tolerance_changed').get()
        self.assertEqual(event.before['tolerance'], '1000.00')
        self.assertEqual(event.after['tolerance'], '5000.00')

    def test_only_the_owner_may_change_it(self):
        for user in (self.manager, self.cashier, self.employee):
            with self.subTest(user=user.username):
                with self.assertRaises((PermissionDenied, ValidationError)):
                    set_closing_tolerance(
                        pub_id=self.pub.pk, user=user, amount='5000',
                        reason='x')
        self.assertEqual(get_closing_tolerance(self.pub), SMALL_DIFFERENCE)

    def test_bad_values_are_refused(self):
        for bad in ('abc', '-1', '10.555', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    set_closing_tolerance(
                        pub_id=self.pub.pk, user=self.owner, amount=bad,
                        reason='x')
        with self.assertRaises(ValidationError):
            set_closing_tolerance(
                pub_id=self.pub.pk, user=self.owner, amount='100', reason=' ')

    def test_a_higher_tolerance_stops_the_flag(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        set_closing_tolerance(
            pub_id=self.pub.pk, user=self.owner, amount='5000', reason='x')
        c = self.close('6000', reasons={CASH: 'Short by 4000'})
        self.assertFalse(c.needs_review)

    def test_a_lower_tolerance_flags_a_small_difference(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        set_closing_tolerance(
            pub_id=self.pub.pk, user=self.owner, amount='100', reason='x')
        c = self.close('9500', reasons={CASH: 'Short by 500'})
        self.assertTrue(c.needs_review)

    def test_each_pub_has_its_own_tolerance(self):
        set_closing_tolerance(
            pub_id=self.pub.pk, user=self.owner, amount='9000', reason='x')
        self.assertEqual(get_closing_tolerance(self.other_pub), SMALL_DIFFERENCE)
        self.assertEqual(PubSetting.objects.get(pub=self.pub)
                         .closing_tolerance, D('9000'))


class OwnerNoticeTests(ClosingBase):

    def test_owner_is_told_about_a_clean_closing(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        c = self.close('10000')
        note = Notification.objects.get(
            recipient=self.owner, dedupe_key=f'closing_done:{c.pk}')
        self.assertEqual(note.title, 'Journée clôturée')
        self.assertFalse(Notification.objects.filter(
            dedupe_key=f'closing_flagged:{c.pk}').exists())

    def test_flagged_closing_still_sends_the_alert_not_the_plain_notice(self):
        self.move(K.OPENING_FLOAT, amount='10000')
        c = self.close('5000', reasons={CASH: 'Missing'})
        self.assertTrue(Notification.objects.filter(
            recipient=self.owner, dedupe_key=f'closing_flagged:{c.pk}'
        ).exists())
        self.assertFalse(Notification.objects.filter(
            dedupe_key=f'closing_done:{c.pk}').exists())


class PreviewTests(ClosingBase):

    def test_preview_lists_open_notes_and_blocks(self):
        sale = self.new_sale()
        self.add(sale)
        p = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(p['open_bills'], 1)
        self.assertEqual([s.pk for s in p['open_bill_list']], [sale.pk])
        self.assertFalse(p['can_close'])

    def test_preview_counts_pending_entries(self):
        self.spend(user=self.cashier, amount='30000', reference='F-1')
        self.move(K.MONEY_REMOVED, user=self.cashier, amount='60000')
        p = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(p['pending_expenses'], 1)
        self.assertEqual(p['pending_movements'], 1)
        self.assertTrue(p['can_close'])

    def test_preview_reports_the_tolerance(self):
        p = preview_closing(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual(p['tolerance'], SMALL_DIFFERENCE)

    def test_preview_is_for_managers_only(self):
        for user in (self.cashier, self.employee):
            with self.assertRaises((PermissionDenied, ValidationError)):
                preview_closing(pub_id=self.pub.pk, user=user)


class HistoryTests(ClosingBase):

    def test_newest_first_and_managers_only(self):
        self.sell('1')
        first = self.close('1000')
        self.sell('2')
        second = self.close('3000')
        rows = list_closings(pub_id=self.pub.pk, user=self.manager)
        self.assertEqual([c.pk for c in rows], [second.pk, first.pk])
        for user in (self.cashier, self.employee):
            with self.assertRaises((PermissionDenied, ValidationError)):
                list_closings(pub_id=self.pub.pk, user=user)
        self.assertEqual(DailyClosing.objects.count(), 2)

    def test_other_pub_closings_are_not_listed(self):
        self.sell('1')
        self.close('1000')
        self.assertEqual(
            list_closings(pub_id=self.other_pub.pk, user=self.other_owner), [])
