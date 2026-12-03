from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.models import PubMembership
from core.models import AuditEvent, Pub
from customers.models import Customer
from customers.services import (
    approve_customer,
    block_customer,
    find_possible_duplicates,
    normalize_phone,
    register_customer,
    set_credit_terms,
    unblock_customer,
)

User = get_user_model()


class PhoneNormalisationTests(TestCase):

    def test_common_cameroon_formats_normalise_to_the_same_number(self):
        for raw in (
            '699123456', '699 12 34 56', '+237699123456',
            '+237 699 12 34 56', '00237699123456', '237699123456',
            '(699) 123-456', '699.123.456',
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone(raw), '+237699123456')

    def test_landline_numbers_are_accepted(self):
        self.assertEqual(normalize_phone('233421234'), '+237233421234')

    def test_invalid_numbers_are_rejected(self):
        for raw in (
            '', None, 'abc', '12345', '799123456', '69912345',
            '6991234567', '+41791234567', '+237 799123456', '6991234a6',
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError):
                    normalize_phone(raw)


class CustomerTestBase(TestCase):

    def setUp(self):
        self.pub = Pub.objects.create(name='Test Pub')
        self.other_pub = Pub.objects.create(name='Other Pub')

        def make(username, role=None, pub=None, active=True):
            user = User.objects.create_user(
                username=username, password='test-password',
            )
            if role:
                PubMembership.objects.create(
                    pub=pub or self.pub, user=user,
                    role=role, is_active=active,
                )
            return user

        R = PubMembership.Role
        self.owner = make('owner', R.OWNER)
        self.manager = make('manager', R.MANAGER)
        self.employee = make('employee', R.EMPLOYEE)
        self.outsider = make('outsider')
        self.other_owner = make('other_owner', R.OWNER, self.other_pub)
        self.inactive = make('inactive', R.MANAGER, active=False)

    def register(self, name='Jean Dupont', phone='699123456', user=None):
        return register_customer(
            pub_id=self.pub.pk, user=user or self.employee,
            name=name, phone=phone,
        )

    def approved(self, limit='50000', days=14, **kw):
        customer = self.register(**kw)
        return approve_customer(
            customer_id=customer.pk, user=self.owner,
            credit_limit=limit, credit_term_days=days,
        )


class RegisterCustomerTests(CustomerTestBase):

    def test_any_member_can_register_a_pending_customer_with_no_credit(self):
        for i, user in enumerate((self.employee, self.manager, self.owner)):
            with self.subTest(user=user.username):
                c = self.register(
                    name=f'Client {i}', phone=f'69900000{i}', user=user,
                )
                self.assertEqual(c.status, Customer.Status.PENDING)
                self.assertEqual(c.credit_limit, Decimal('0'))
                self.assertEqual(c.created_by, user)
                self.assertEqual(c.phone, f'+23769900000{i}')

    def test_non_members_cannot_register(self):
        for user in (self.outsider, self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    self.register(user=user)
        self.assertFalse(Customer.objects.exists())

    def test_name_and_phone_are_required_and_valid(self):
        for kwargs in (
            dict(name='', phone='699123456'),
            dict(name='   ', phone='699123456'),
            dict(name='X', phone=''),
            dict(name='X', phone='12345'),
            dict(name='x' * 201, phone='699123456'),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    register_customer(
                        pub_id=self.pub.pk, user=self.employee, **kwargs,
                    )

    def test_same_phone_in_any_format_is_a_duplicate(self):
        self.register(phone='699123456')
        with self.assertRaises(ValidationError):
            self.register(name='Someone Else', phone='+237 699 12 34 56')
        self.assertEqual(Customer.objects.count(), 1)

    def test_same_phone_is_allowed_in_a_different_pub(self):
        self.register(phone='699123456')
        register_customer(
            pub_id=self.other_pub.pk, user=self.other_owner,
            name='Jean', phone='699123456',
        )
        self.assertEqual(Customer.objects.count(), 2)

    def test_possible_duplicates_are_reported_but_never_merged(self):
        self.register(name='Jean Dupont', phone='699123456')
        found = find_possible_duplicates(
            pub_id=self.pub.pk, user=self.employee,
            name='jean dupont', phone='677000111',
        )
        self.assertEqual(len(found), 1)
        # Same name with another number can still be registered.
        self.register(name='jean dupont', phone='677000111')
        self.assertEqual(Customer.objects.count(), 2)
        with self.assertRaises(ValidationError):
            find_possible_duplicates(
                pub_id=self.pub.pk, user=self.outsider, name='x',
            )


class ApproveCustomerTests(CustomerTestBase):

    def test_owner_approves_with_limit_and_term_and_it_is_audited(self):
        c = self.register()
        approve_customer(
            customer_id=c.pk, user=self.owner,
            credit_limit='75000', credit_term_days=21,
        )
        c.refresh_from_db()
        self.assertEqual(c.status, Customer.Status.APPROVED)
        self.assertEqual(c.credit_limit, Decimal('75000'))
        self.assertEqual(c.credit_term_days, 21)
        self.assertEqual(c.approved_by, self.owner)
        self.assertIsNotNone(c.approved_at)
        e = AuditEvent.objects.get(action='customer.approved')
        self.assertEqual(e.actor, self.owner)
        self.assertEqual(Decimal(e.after['credit_limit']), Decimal('75000'))

    def test_only_the_owner_can_approve(self):
        c = self.register()
        for user in (self.manager, self.employee, self.outsider,
                     self.other_owner, self.inactive):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    approve_customer(
                        customer_id=c.pk, user=user, credit_limit='1000',
                    )
        c.refresh_from_db()
        self.assertEqual(c.status, Customer.Status.PENDING)
        self.assertFalse(AuditEvent.objects.exists())

    def test_invalid_limits_and_terms_are_rejected(self):
        c = self.register()
        for limit, days in (
            ('-1', 14), ('abc', 14), ('NaN', 14), ('Infinity', 14),
            ('100.001', 14), ('1000', 0), ('1000', 366), ('1000', 'x'),
        ):
            with self.subTest(limit=limit, days=days):
                with self.assertRaises(ValidationError):
                    approve_customer(
                        customer_id=c.pk, user=self.owner,
                        credit_limit=limit, credit_term_days=days,
                    )

    def test_cannot_approve_twice_or_unknown_customer(self):
        c = self.approved()
        with self.assertRaises(ValidationError):
            approve_customer(
                customer_id=c.pk, user=self.owner, credit_limit='1',
            )
        from uuid import uuid4
        with self.assertRaises(ValidationError):
            approve_customer(
                customer_id=uuid4(), user=self.owner, credit_limit='1',
            )


class CreditTermsTests(CustomerTestBase):

    def test_owner_changes_terms_with_a_reason_and_it_is_audited(self):
        c = self.approved(limit='50000', days=14)
        set_credit_terms(
            customer_id=c.pk, user=self.owner, reason='Good payer',
            credit_limit='80000', credit_term_days=30,
        )
        c.refresh_from_db()
        self.assertEqual(c.credit_limit, Decimal('80000'))
        self.assertEqual(c.credit_term_days, 30)
        e = AuditEvent.objects.get(action='customer.terms_changed')
        self.assertEqual(e.reason, 'Good payer')
        self.assertEqual(Decimal(e.before['credit_limit']), Decimal('50000'))

    def test_manager_and_employee_cannot_change_terms(self):
        c = self.approved()
        for user in (self.manager, self.employee, self.other_owner):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    set_credit_terms(
                        customer_id=c.pk, user=user, reason='x',
                        credit_limit='999999',
                    )
        c.refresh_from_db()
        self.assertEqual(c.credit_limit, Decimal('50000'))

    def test_reason_required_pending_rejected_and_nothing_to_change(self):
        c = self.approved()
        for reason in ('', '  ', None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    set_credit_terms(
                        customer_id=c.pk, user=self.owner, reason=reason,
                        credit_limit='1',
                    )
        with self.assertRaises(ValidationError):
            set_credit_terms(customer_id=c.pk, user=self.owner, reason='x')
        pending = self.register(name='New', phone='677000222')
        with self.assertRaises(ValidationError):
            set_credit_terms(
                customer_id=pending.pk, user=self.owner, reason='x',
                credit_limit='1',
            )


class BlockCustomerTests(CustomerTestBase):

    def test_owner_blocks_and_unblocks_with_reasons_and_audit(self):
        c = self.approved()
        block_customer(customer_id=c.pk, user=self.owner, reason='Fraud')
        c.refresh_from_db()
        self.assertEqual(c.status, Customer.Status.BLOCKED)
        unblock_customer(customer_id=c.pk, user=self.owner, reason='Cleared')
        c.refresh_from_db()
        self.assertEqual(c.status, Customer.Status.APPROVED)
        self.assertEqual(c.credit_limit, Decimal('50000'))
        self.assertEqual(
            AuditEvent.objects.get(action='customer.blocked').reason,
            'Fraud',
        )
        self.assertTrue(
            AuditEvent.objects.filter(action='customer.unblocked').exists()
        )

    def test_only_owner_can_block_or_unblock_and_reason_is_required(self):
        c = self.approved()
        for user in (self.manager, self.employee, self.outsider):
            with self.subTest(user=user.username):
                with self.assertRaises(ValidationError):
                    block_customer(
                        customer_id=c.pk, user=user, reason='x',
                    )
        with self.assertRaises(ValidationError):
            block_customer(customer_id=c.pk, user=self.owner, reason='')
        block_customer(customer_id=c.pk, user=self.owner, reason='x')
        for user in (self.manager, self.employee):
            with self.assertRaises(ValidationError):
                unblock_customer(customer_id=c.pk, user=user, reason='x')
        with self.assertRaises(ValidationError):
            unblock_customer(customer_id=c.pk, user=self.owner, reason=' ')

    def test_state_rules(self):
        pending = self.register()
        with self.assertRaises(ValidationError):
            block_customer(
                customer_id=pending.pk, user=self.owner, reason='x',
            )
        approved = self.approved(name='B', phone='677000333')
        with self.assertRaises(ValidationError):
            unblock_customer(
                customer_id=approved.pk, user=self.owner, reason='x',
            )


class CustomerConstraintTests(CustomerTestBase):

    def test_database_rejects_bad_customers(self):
        c = self.register()
        for label, change in (
            ('negative limit', dict(credit_limit=Decimal('-1'))),
            ('zero term', dict(credit_term_days=0)),
            ('approved without timestamp', dict(status='APPROVED')),
        ):
            with self.subTest(label):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        Customer.objects.filter(pk=c.pk).update(**change)

    def test_database_rejects_duplicate_phone_in_a_pub(self):
        self.register()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Customer.objects.create(
                    pub=self.pub, name='Dup', phone='+237699123456',
                )
