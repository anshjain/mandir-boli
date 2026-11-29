# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import csv
import json
import os
import tempfile
from io import StringIO
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from account.models import Account, UserProfile
from account.utils import normalize_phone, temporary_password
from mandir.models import BoliChoice, Mandir, Receipt, Record

CAPTCHA = {'captcha_0': 'key', 'captcha_1': 'passed'}   # accepted when CAPTCHA_TEST_MODE is on
# django-simple-captcha reads CAPTCHA_TEST_MODE once at import, so override_settings cannot switch it on.
captcha_test_mode = mock.patch('captcha.conf.settings.CAPTCHA_TEST_MODE', True)
PASSWORD = 'Jain@Pathshala42'


class BaseCase(TestCase):
    """A temple, two devotees with records, and a committee user."""

    @classmethod
    def setUpTestData(cls):
        cls.mandir = Mandir.objects.create(id=1, name='Test Mandir', email='mandir@example.com', status=True)
        cls.title = BoliChoice.objects.create(name='Aarti')

        cls.acc_a = Account.objects.create(phone_number='9000000001', description='Asha Jain')
        cls.acc_b = Account.objects.create(phone_number='9000000002', description='Bharat Shah')
        now = timezone.now()
        cls.a_due = Record.objects.create(mandir=cls.mandir, account=cls.acc_a, title=cls.title, amount=501,
                                          description='Asha pending', boli_date=now)
        cls.a_paid = Record.objects.create(mandir=cls.mandir, account=cls.acc_a, title=cls.title, amount=1100,
                                           description='<html><style>td{color:red}</style></html>', paid=True,
                                           boli_date=now, payment_date=now, transaction_id='UTR12345')
        cls.b_due = Record.objects.create(mandir=cls.mandir, account=cls.acc_b, title=cls.title, amount=777,
                                          description='Bharat secret', boli_date=now)

        cls.committee = User.objects.create_user('committee', password=PASSWORD, is_staff=True)
        UserProfile.objects.create(user=cls.committee, mandir=cls.mandir)

    def make_devotee(self, phone='9000000001', name='Asha Jain'):
        return User.objects.create_user(phone, password=PASSWORD, first_name=name)

    def login_as(self, username):
        self.assertTrue(self.client.login(username=username, password=PASSWORD))


class PhoneNormalizeTests(TestCase):
    def test_variants(self):
        for raw in ['9876543210', '+91 98765 43210', '919876543210', '09876543210', '98765-43210', ' 9876543210 ']:
            self.assertEqual(normalize_phone(raw), '9876543210', raw)
        for raw in ['12345', 'abc', '', None, '+1 415 555 2671']:
            self.assertIsNone(normalize_phone(raw), raw)


@captcha_test_mode
class RegistrationTests(BaseCase):
    url = '/accounts/register/'

    def payload(self, **kw):
        data = {'full_name': 'Asha  Jain', 'phone_number': '9000000001', 'email': 'asha@example.com',
                'password1': PASSWORD, 'password2': PASSWORD, **CAPTCHA}
        data.update(kw)
        return data

    def test_page_renders(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Create your account')

    def test_register_links_existing_records_and_logs_in(self):
        accounts_before = Account.objects.count()
        r = self.client.post(self.url, self.payload(), follow=True)
        self.assertRedirects(r, reverse('record-list'))
        user = User.objects.get(username='9000000001')
        self.assertEqual((user.first_name, user.email, user.is_staff), ('Asha Jain', 'asha@example.com', False))
        self.assertEqual(Account.objects.count(), accounts_before)          # linked, not duplicated
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        self.assertContains(r, 'Asha pending')
        self.assertContains(r, 'Welcome, Asha Jain')

    def test_register_new_number_creates_account(self):
        r = self.client.post(self.url, self.payload(phone_number='+91 97000 00003', full_name='New Devotee'))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(User.objects.filter(username='9700000003').exists())
        self.assertEqual(Account.objects.get(phone_number='9700000003').description, 'New Devotee')

    def test_duplicate_phone_rejected(self):
        self.make_devotee()
        r = self.client.post(self.url, self.payload())
        self.assertContains(r, 'already registered')
        self.assertEqual(User.objects.filter(username='9000000001').count(), 1)

    def test_validation_errors(self):
        for field, value, text in [
            ('phone_number', '12345', 'valid 10-digit'),
            ('password2', 'Different@123', 'do not match'),
            ('password1', '12345678', 'entirely numeric'),
            ('captcha_1', 'wrong', 'Invalid CAPTCHA'),
        ]:
            data = self.payload(**{field: value})
            if field == 'password1':
                data['password2'] = value
            r = self.client.post(self.url, data)
            self.assertEqual(r.status_code, 200, field)
            self.assertContains(r, text)
        self.assertFalse(User.objects.filter(username='9000000001').exists())

    def test_logged_in_user_is_redirected_away(self):
        self.make_devotee()
        self.login_as('9000000001')
        self.assertRedirects(self.client.get(self.url), '/', fetch_redirect_response=False)

    def test_next_is_honoured_only_when_safe(self):
        r = self.client.post(self.url, self.payload(next='/raise-request/'))
        self.assertRedirects(r, '/raise-request/')
        self.client.logout()
        User.objects.all().exclude(username='committee').delete()
        r = self.client.post(self.url, self.payload(next='https://evil.example.com/'))
        self.assertRedirects(r, reverse('record-list'), fetch_redirect_response=False)


class LoginTests(BaseCase):
    def test_devotee_logs_in_with_mobile_number_in_any_format(self):
        self.make_devotee()
        for typed in ['9000000001', '+91 90000 00001', '09000000001']:
            self.client.logout()
            r = self.client.post('/accounts/login/', {'username': typed, 'password': PASSWORD})
            self.assertEqual(r.status_code, 302, typed)
            self.assertIn('_auth_user_id', self.client.session, typed)

    def test_wrong_password_rejected(self):
        self.make_devotee()
        r = self.client.post('/accounts/login/', {'username': '9000000001', 'password': 'nope'})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertContains(r, 'Incorrect mobile number')

    def test_committee_username_still_works(self):
        r = self.client.post('/accounts/login/', {'username': 'committee', 'password': PASSWORD})
        self.assertEqual(r.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)

    def test_redirect_after_login_lands_on_records(self):
        self.make_devotee()
        r = self.client.post('/accounts/login/', {'username': '9000000001', 'password': PASSWORD}, follow=True)
        self.assertRedirects(r, reverse('record-list'))

    def test_next_survives_login(self):
        self.make_devotee()
        r = self.client.get('/raise-request/')
        self.assertRedirects(r, '/accounts/login/?next=/raise-request/')
        self.assertContains(self.client.get('/accounts/login/?next=/raise-request/'), 'name="next" value="/raise-request/"')
        r = self.client.post('/accounts/login/', {'username': '9000000001', 'password': PASSWORD, 'next': '/raise-request/'})
        self.assertRedirects(r, '/raise-request/')


class AnonymousAccessTests(BaseCase):
    def test_records_are_not_public_any_more(self):
        for url in ['/search/', '/search/?phone_number=9000000001']:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn('/accounts/login/', r['Location'])

    def test_other_endpoints_require_login(self):
        self.assertEqual(self.client.get('/raise-request/').status_code, 302)
        r = self.client.post('/payment/done/', {'phone_number': '9000000001', 'record_id': str(self.a_due.id)})
        self.assertEqual(r.status_code, 302)
        self.assertIn('/accounts/login/', r['Location'])
        self.a_due.refresh_from_db()
        self.assertFalse(self.a_due.paid)

    def test_description_lookup_is_closed(self):
        r = self.client.get('/get/description/', {'phone_number': '9000000001'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r.status_code, 403)
        self.assertNotContains(r, 'Asha', status_code=403)

    def test_public_pages_still_open(self):
        for name in ['home', 'about', 'return', 'contact-us', 'login', 'register', 'jain-calendar']:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_home_offers_login_and_register(self):
        r = self.client.get('/')
        self.assertContains(r, 'Login to see my records')
        self.assertContains(r, reverse('register'))
        self.assertNotContains(r, 'name="phone_number"')      # no public search box any more


class DevoteeRecordsTests(BaseCase):
    def setUp(self):
        self.make_devotee()
        self.login_as('9000000001')

    def test_sees_own_records_only(self):
        r = self.client.get('/search/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Asha pending')
        self.assertContains(r, 'UTR12345')
        self.assertNotContains(r, 'Bharat secret')
        self.assertEqual({rec.id for rec in r.context['records']}, {self.a_due.id, self.a_paid.id})

    def test_pending_first_then_paid_and_total_is_pending_only(self):
        r = self.client.get('/search/')
        self.assertEqual([rec.paid for rec in r.context['records']], [False, True])
        self.assertEqual(r.context['total_amt'], 501)
        self.assertContains(r, 'Your Boli records')

    def test_phone_number_in_url_cannot_reveal_someone_else(self):
        r = self.client.get('/search/?phone_number=9000000002')
        self.assertNotContains(r, 'Bharat secret')
        self.assertNotContains(r, '777')
        self.assertEqual({rec.account.phone_number for rec in r.context['records']}, {'9000000001'})

    def test_paid_receipt_html_is_not_injected(self):
        r = self.client.get('/search/')
        self.assertNotContains(r, 'td{color:red}')

    def test_no_committee_only_ui(self):
        r = self.client.get('/search/')
        self.assertNotContains(r, 'id="piechart_3d"')
        self.assertNotContains(r, 'id="pNumber"')
        self.assertNotContains(r, 'wa.me')
        self.assertEqual(r.context['month_data'], [])
        self.assertContains(r, 'My Records')
        self.assertContains(r, reverse('profile'))

    def test_empty_state(self):
        Record.objects.filter(account=self.acc_a).delete()
        self.assertContains(self.client.get('/search/'), 'No Boli records yet')

    def test_receipt_email_prefilled_from_profile(self):
        User.objects.filter(username='9000000001').update(email='asha@example.com')
        self.assertContains(self.client.get('/search/'), 'value="asha@example.com"')

    def test_pages_that_assumed_committee_do_not_crash(self):
        for name in ['about', 'return', 'contact-us', 'jain-calendar', 'profile']:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertRedirects(self.client.get('/'), reverse('record-list'), fetch_redirect_response=False)

    def test_cannot_use_committee_entry_form(self):
        self.assertRedirects(self.client.get('/add/'), reverse('raise-request'), fetch_redirect_response=False)


PAY = {'payment_mode': 'Cash', 'send_to': 'asha@example.com', 'partial_payment': '', 'id_details': '', 'pan_card': '', 'remark': ''}


class PaymentSecurityTests(BaseCase):
    def test_devotee_can_settle_own_record(self):
        self.make_devotee()
        self.login_as('9000000001')
        r = self.client.post('/payment/done/', {**PAY, 'record_id': str(self.a_due.id)})
        receipt = Receipt.objects.get()                  # payment now ends on the receipt page
        self.assertRedirects(r, reverse('receipt-detail', args=[receipt.number]), fetch_redirect_response=False)
        self.a_due.refresh_from_db()
        self.assertTrue(self.a_due.paid)
        self.assertEqual(len(mail.outbox), 1)

    def test_devotee_cannot_settle_someone_elses_record(self):
        self.make_devotee()
        self.login_as('9000000001')
        # spoof both the record id and the phone number
        self.client.post('/payment/done/', {**PAY, 'record_id': str(self.b_due.id), 'phone_number': '9000000002'})
        self.b_due.refresh_from_db()
        self.assertFalse(self.b_due.paid)

    def test_pay_all_with_spoofed_phone_only_touches_own_records(self):
        self.make_devotee()
        self.login_as('9000000001')
        self.client.post('/payment/done/', {**PAY, 'record_id': '01', 'phone_number': '9000000002'})
        self.a_due.refresh_from_db(); self.b_due.refresh_from_db()
        self.assertTrue(self.a_due.paid)
        self.assertFalse(self.b_due.paid)

    def test_committee_can_still_settle_for_a_phone_number(self):
        self.login_as('committee')
        r = self.client.post('/payment/done/', {**PAY, 'record_id': str(self.b_due.id), 'phone_number': '9000000002'})
        receipt = Receipt.objects.get()
        self.assertRedirects(r, reverse('receipt-detail', args=[receipt.number]), fetch_redirect_response=False)
        self.assertEqual(receipt.phone_number, '9000000002')
        self.b_due.refresh_from_db()
        self.assertTrue(self.b_due.paid)

    def test_committee_cannot_settle_record_under_wrong_phone(self):
        self.login_as('committee')
        self.client.post('/payment/done/', {**PAY, 'record_id': str(self.b_due.id), 'phone_number': '9000000001'})
        self.b_due.refresh_from_db()
        self.assertFalse(self.b_due.paid)

    def test_get_request_no_longer_crashes(self):
        self.make_devotee()
        self.login_as('9000000001')
        self.assertEqual(self.client.get('/payment/done/').status_code, 302)

    def test_description_lookup_scoped(self):
        self.make_devotee()
        self.login_as('9000000001')
        ajax = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
        own = self.client.get('/get/description/', {'phone_number': '9000000001'}, **ajax)
        self.assertEqual(json.loads(own.content)['description'], 'Asha Jain')
        other = self.client.get('/get/description/', {'phone_number': '9000000002'}, **ajax)
        self.assertEqual(other.status_code, 403)
        self.client.logout()
        self.login_as('committee')
        self.assertEqual(self.client.get('/get/description/', {'phone_number': '9000000002'}, **ajax).status_code, 200)


class CommitteeUnchangedTests(BaseCase):
    def setUp(self):
        self.login_as('committee')

    def test_default_view_shows_todays_records_with_chart_and_search(self):
        r = self.client.get('/search/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="piechart_3d"')
        self.assertContains(r, 'id="pNumber"')
        self.assertContains(r, 'wa.me')
        self.assertContains(r, 'Bharat secret')           # whole temple's records for today

    def test_phone_search_shows_unpaid_for_that_number(self):
        r = self.client.get('/search/?phone_number=9000000001')
        self.assertEqual({rec.id for rec in r.context['records']}, {self.a_due.id})   # paid ones excluded, as before
        self.assertEqual(r.context['total_amt'], 501)
        self.assertEqual(r.context['phone_number'], '9000000001')

    def test_committee_entry_form_and_pages(self):
        for name in ['add-record', 'about', 'contact-us', 'return']:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_profile_page_is_for_devotees_only(self):
        self.assertRedirects(self.client.get('/accounts/profile/'), '/', fetch_redirect_response=False)

    def test_home_redirects_committee_to_records(self):
        self.assertRedirects(self.client.get('/'), reverse('record-list'), fetch_redirect_response=False)


@captcha_test_mode
class RaiseRequestTests(BaseCase):
    def setUp(self):
        self.make_devotee()
        self.login_as('9000000001')

    def data(self, **kw):
        from mandir.models import VratDetail
        vrat = VratDetail.objects.create(name='Mahavir Jayanti', enabled=True, vrat_date=timezone.now())
        req = BoliChoice.objects.create(name='Pooja', request_choice=True)
        d = {'phone_number': '9000000001', 'vrat_name': vrat.id, 'title': req.id, 'description': 'Asha and family',
             'amount': '501', **CAPTCHA}
        d.update(kw)
        return d

    def test_form_is_prefilled_and_locked(self):
        r = self.client.get('/raise-request/')
        self.assertContains(r, 'value="9000000001"')
        self.assertContains(r, 'readonly')
        self.assertContains(r, 'registered mobile number')

    def test_request_is_always_for_own_number(self):
        r = self.client.post('/raise-request/', self.data(phone_number='9000000002'))
        self.assertRedirects(r, reverse('record-list') + '#record', fetch_redirect_response=False)
        new = Record.objects.filter(request_by_user=True).get()
        self.assertEqual(new.account.phone_number, '9000000001')
        self.assertFalse(Record.objects.filter(account=self.acc_b, request_by_user=True).exists())

    def test_duplicate_request_does_not_crash(self):
        data = self.data()
        self.client.post('/raise-request/', data)
        r = self.client.post('/raise-request/', data)
        self.assertEqual(r.status_code, 302)


class ProfileTests(BaseCase):
    def setUp(self):
        self.user = self.make_devotee()
        self.login_as('9000000001')

    def test_requires_login(self):
        self.client.logout()
        self.assertIn('/accounts/login/', self.client.get('/accounts/profile/')['Location'])

    def test_shows_current_details(self):
        r = self.client.get('/accounts/profile/')
        self.assertContains(r, 'Asha Jain')
        self.assertContains(r, '+91 9000000001')

    def test_update_name_email_pan(self):
        r = self.client.post('/accounts/profile/', {'full_name': 'Asha  K Jain', 'email': 'new@example.com', 'pan_card': 'abcde1234f'})
        self.assertRedirects(r, '/accounts/profile/')
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.email), ('Asha K Jain', 'new@example.com'))
        self.assertEqual(Account.objects.get(phone_number='9000000001').pan_card, 'ABCDE1234F')

    def test_invalid_pan_rejected(self):
        r = self.client.post('/accounts/profile/', {'full_name': 'Asha', 'email': '', 'pan_card': '12345'})
        self.assertContains(r, 'valid PAN')
        self.assertIsNone(Account.objects.get(phone_number='9000000001').pan_card)

    def test_legacy_pan_value_does_not_block_other_edits(self):
        Account.objects.filter(phone_number='9000000001').update(pan_card='legacy')
        r = self.client.post('/accounts/profile/', {'full_name': 'Asha J', 'email': '', 'pan_card': 'legacy'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Account.objects.get(phone_number='9000000001').pan_card, 'legacy')   # left untouched

    def test_change_password_keeps_session(self):
        r = self.client.post('/accounts/password/change/', {'old_password': PASSWORD, 'new_password1': 'Another@Pass77', 'new_password2': 'Another@Pass77'})
        self.assertRedirects(r, '/accounts/profile/')
        self.assertEqual(self.client.get('/accounts/profile/').status_code, 200)   # still signed in
        self.client.logout()
        self.assertTrue(self.client.login(username='9000000001', password='Another@Pass77'))

    def test_change_password_wrong_current(self):
        r = self.client.post('/accounts/password/change/', {'old_password': 'bad', 'new_password1': 'Another@Pass77', 'new_password2': 'Another@Pass77'})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(User.objects.get(username='9000000001').check_password(PASSWORD))


class AdminTests(BaseCase):
    def test_account_admin_shows_registered_flag(self):
        self.make_devotee()
        User.objects.create_superuser('root', 'r@example.com', PASSWORD)
        self.login_as('root')
        r = self.client.get('/admin/account/account/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Registered')


class TemporaryPasswordRuleTests(TestCase):
    def test_rule_matches_the_agreed_example(self):
        self.assertEqual(temporary_password('ABCD1928J', '9515535398'), 'AbcdSusJain98')

    def test_first_four_letters_capitalised_then_last_two_digits(self):
        self.assertEqual(temporary_password('ABCDE1234F', '9876543210'), 'AbcdSusJain10')
        self.assertEqual(temporary_password('pqrst5678u', '9000000002'), 'PqrsSusJain02')
        self.assertEqual(temporary_password('  ab cd1234 ', '9876543210'), 'AbcdSusJain10')    # stray spaces are ignored

    def test_without_a_usable_pan_the_first_four_digits_of_the_mobile_are_used(self):
        self.assertEqual(temporary_password(None, '9515535398'), '9515SusJain98')
        for pan in [None, '', '   ', 'ABC', 'AB1D1234F', '********', '12345']:
            self.assertEqual(temporary_password(pan, '9876543210'), '9876SusJain10', pan)

    def test_needs_a_ten_digit_mobile_number(self):
        for phone in [None, '', '98765', '98765432101', 'abcdefghij']:
            self.assertIsNone(temporary_password('ABCDE1234F', phone), phone)
            self.assertIsNone(temporary_password(None, phone), phone)


class CreateDevoteeLoginsCommandTests(BaseCase):
    PASSWORDS = {'9000000001': 'AbcdSusJain01', '9000000002': 'PqrsSusJain02'}

    def setUp(self):
        Account.objects.filter(pk=self.acc_a.pk).update(pan_card='ABCDE1234F')
        Account.objects.filter(pk=self.acc_b.pk).update(pan_card='PQRST5678U')

    def run_cmd(self, *args):
        out = StringIO()
        call_command('create_devotee_logins', *args, stdout=out)
        return out.getvalue()

    def test_creates_a_login_for_every_account_with_a_pan(self):
        out = self.run_cmd()
        self.assertIn('Created 2 login(s)', out)
        for phone, name in [('9000000001', 'Asha Jain'), ('9000000002', 'Bharat Shah')]:
            user = User.objects.get(username=phone)
            self.assertTrue(user.check_password(self.PASSWORDS[phone]))
            self.assertEqual((user.first_name, user.is_staff, user.is_superuser), (name, False, False))

    def test_devotees_are_not_forced_to_change_the_password(self):
        self.run_cmd()
        self.assertEqual(Group.objects.count(), 0)                         # no "must change" flag exists any more
        r = self.client.post('/accounts/login/', {'username': '9000000001', 'password': 'AbcdSusJain01'}, follow=True)
        self.assertRedirects(r, reverse('record-list'))                    # straight to their records
        for url in ['/search/', reverse('about'), '/raise-request/', '/accounts/profile/']:
            self.assertEqual(self.client.get(url).status_code, 200, url)   # nothing sends them to change the password
        self.assertContains(self.client.get('/accounts/password/change/'), 'Change password')
        self.assertNotContains(self.client.get('/accounts/password/change/'), 'temporary password')
        self.assertIn('Asha pending', self.client.get('/search/').content.decode())

    def test_mobile_number_in_any_format_still_logs_in(self):
        self.run_cmd()
        r = self.client.post('/accounts/login/', {'username': '+91 90000 00002', 'password': 'PqrsSusJain02'})
        self.assertEqual(r.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)

    def test_devotee_can_still_change_the_temporary_password(self):
        self.run_cmd()
        self.assertTrue(self.client.login(username='9000000001', password='AbcdSusJain01'))
        r = self.client.post('/accounts/password/change/', {'old_password': 'AbcdSusJain01', 'new_password1': 'Mera@Naya99',
                                                            'new_password2': 'Mera@Naya99'})
        self.assertRedirects(r, '/accounts/profile/')
        self.client.logout()
        self.assertFalse(self.client.login(username='9000000001', password='AbcdSusJain01'))
        self.assertTrue(self.client.login(username='9000000001', password='Mera@Naya99'))

    def test_accounts_without_a_usable_pan_use_the_first_four_digits_of_the_mobile(self):
        Account.objects.create(phone_number='9000000003', description='No Pan At All')
        Account.objects.create(phone_number='9000000004', description='Masked', pan_card='********')
        Account.objects.create(phone_number='9000000005', description='Short', pan_card='AB1')
        out = self.run_cmd()
        self.assertIn('Created 5 login(s)', out)                           # nobody is skipped any more
        for phone in ['9000000003', '9000000004', '9000000005']:
            user = User.objects.get(username=phone)
            self.assertTrue(user.check_password('9000SusJain' + phone[-2:]), phone)
            self.assertIn(phone, out)                                      # listed so the committee knows who they are
        self.assertIn('3 of these have no usable PAN', out)
        # the accounts that do have a PAN are unaffected
        self.assertTrue(User.objects.get(username='9000000001').check_password('AbcdSusJain01'))

    def test_the_summary_is_quiet_when_every_account_has_a_pan(self):
        self.assertNotIn('no usable PAN', self.run_cmd())

    def test_mobile_based_login_works_like_any_other(self):
        Account.objects.create(phone_number='9515535398', description='No Pan', pan_card=None)
        self.run_cmd()
        r = self.client.post('/accounts/login/', {'username': '9515535398', 'password': '9515SusJain98'}, follow=True)
        self.assertRedirects(r, reverse('record-list'))
        self.assertEqual(self.client.get('/accounts/profile/').status_code, 200)       # and nothing forces a change

    def test_duplicate_rows_without_any_pan_fall_back_to_the_mobile(self):
        Account.objects.create(phone_number='9000000007', description='Row one')
        Account.objects.create(phone_number='9000000007', description='Row two')
        self.run_cmd()
        self.assertTrue(User.objects.get(username='9000000007').check_password('9000SusJain07'))
        self.assertEqual(User.objects.filter(username='9000000007').count(), 1)

    def test_pan_is_taken_from_whichever_duplicate_row_has_one(self):
        Account.objects.create(phone_number='9000000006', description='First row, no PAN')
        Account.objects.create(phone_number='9000000006', description='Second row', pan_card='LMNOP1234Q')
        self.run_cmd()
        user = User.objects.get(username='9000000006')
        self.assertTrue(user.check_password('LmnoSusJain06'))
        self.assertEqual(user.first_name, 'First row')                      # oldest description wins, as before
        self.assertEqual(User.objects.filter(username='9000000006').count(), 1)

    def test_first_name_is_the_first_of_the_listed_names(self):
        Account.objects.create(phone_number='9000000003', description='  Meena   Jain , Rakesh Jain', pan_card='ABCDE1234F')
        self.run_cmd()
        self.assertEqual(User.objects.get(username='9000000003').first_name, 'Meena Jain')

    def test_existing_logins_are_never_touched_and_rerun_is_safe(self):
        mine = self.make_devotee('9000000001')
        out = self.run_cmd()
        mine.refresh_from_db()
        self.assertTrue(mine.check_password(PASSWORD))                    # still the password they chose
        self.assertIn('Created 1 login(s)', out)                          # only 9000000002
        self.assertIn('Already had a login (left untouched): 1', out)
        self.assertIn('Created 0 login(s)', self.run_cmd())               # second run does nothing

    def test_bad_phone_numbers_are_skipped(self):
        Account.objects.create(phone_number='12345', description='Too short', pan_card='ABCDE1234F')
        out = self.run_cmd()
        self.assertFalse(User.objects.filter(username='12345').exists())
        self.assertIn("'12345'", out)

    def test_dry_run_changes_nothing(self):
        users = User.objects.count()
        out = self.run_cmd('--dry-run')
        self.assertIn('Would create 2 login(s)', out)
        self.assertEqual(User.objects.count(), users)

    def test_csv_export_has_the_passwords_to_send_out(self):
        path = os.path.join(tempfile.mkdtemp(), 'logins.csv')
        self.run_cmd('--csv', path)
        with open(path, encoding='utf-8') as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], ['mobile', 'name', 'temporary_password'])
        self.assertIn(['9000000001', 'Asha Jain', 'AbcdSusJain01'], rows)
        self.assertEqual(len(rows), 3)                                    # header + the two accounts

    def test_registering_a_bulk_created_number_says_already_registered(self):
        self.run_cmd()
        with captcha_test_mode:
            r = self.client.post('/accounts/register/', {'full_name': 'X', 'phone_number': '9000000001',
                                                         'password1': PASSWORD, 'password2': PASSWORD, **CAPTCHA})
        self.assertContains(r, 'already registered')

    def test_old_scheme_is_gone(self):
        self.run_cmd()
        self.assertFalse(User.objects.get(username='9000000001').check_password('00001J@in'))
        self.assertFalse(self.client.login(username='9000000001', password='00001J@in'))

    def test_logins_flagged_by_the_old_scheme_are_no_longer_held_back(self):
        """A "Must change password" group left over from the previous version has no effect any more."""
        user = self.make_devotee('9000000001')
        user.groups.add(Group.objects.create(name='Must change password'))
        self.login_as('9000000001')
        for url in ['/search/', reverse('about'), '/accounts/profile/']:
            self.assertEqual(self.client.get(url).status_code, 200, url)
