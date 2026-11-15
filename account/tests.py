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
from account.utils import MUST_CHANGE_PASSWORD_GROUP, normalize_phone, temporary_password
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


class CreateDevoteeLoginsCommandTests(BaseCase):
    def run_cmd(self, *args):
        out = StringIO()
        call_command('create_devotee_logins', *args, stdout=out)
        return out.getvalue()

    def must_change(self, username):
        return User.objects.get(username=username).groups.filter(name=MUST_CHANGE_PASSWORD_GROUP).exists()

    def test_temporary_password_is_last_five_digits_plus_jain(self):
        self.assertEqual(temporary_password('9876543210'), '43210J@in')

    def test_creates_a_login_for_every_account(self):
        out = self.run_cmd()
        self.assertIn('Created 2 login(s)', out)
        for phone, name in [('9000000001', 'Asha Jain'), ('9000000002', 'Bharat Shah')]:
            user = User.objects.get(username=phone)
            self.assertTrue(user.check_password(phone[-5:] + 'J@in'))
            self.assertEqual((user.first_name, user.is_staff, user.is_superuser), (name, False, False))
            self.assertTrue(self.must_change(phone))

    def test_first_name_is_the_first_of_the_listed_names(self):
        Account.objects.create(phone_number='9000000003', description='  Meena   Jain , Rakesh Jain')
        Account.objects.create(phone_number='9000000004', description=None)
        self.run_cmd()
        self.assertEqual(User.objects.get(username='9000000003').first_name, 'Meena Jain')
        self.assertEqual(User.objects.get(username='9000000004').first_name, '')

    def test_existing_logins_are_never_touched_and_rerun_is_safe(self):
        mine = self.make_devotee('9000000001')
        self.run_cmd()
        mine.refresh_from_db()
        self.assertTrue(mine.check_password(PASSWORD))            # still the password they chose
        self.assertFalse(self.must_change('9000000001'))
        self.assertIn('Created 0 login(s)', self.run_cmd())        # second run does nothing
        self.assertEqual(User.objects.filter(username__in=['9000000001', '9000000002']).count(), 2)

    def test_bad_numbers_skipped_and_duplicate_accounts_get_one_login(self):
        Account.objects.create(phone_number='12345', description='Too short')
        Account.objects.create(phone_number='9000000001', description='Duplicate row')
        out = self.run_cmd()
        self.assertFalse(User.objects.filter(username='12345').exists())
        self.assertEqual(User.objects.filter(username='9000000001').count(), 1)
        self.assertEqual(User.objects.get(username='9000000001').first_name, 'Asha Jain')   # oldest row wins
        self.assertIn("'12345'", out)

    def test_dry_run_changes_nothing(self):
        users, groups = User.objects.count(), Group.objects.count()
        out = self.run_cmd('--dry-run')
        self.assertIn('Would create 2 login(s)', out)
        self.assertEqual((User.objects.count(), Group.objects.count()), (users, groups))

    def test_csv_export(self):
        path = os.path.join(tempfile.mkdtemp(), 'logins.csv')
        self.run_cmd('--csv', path)
        with open(path, encoding='utf-8') as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], ['mobile', 'name', 'temporary_password'])
        self.assertIn(['9000000001', 'Asha Jain', '00001J@in'], rows)

    def test_registering_a_bulk_created_number_says_already_registered(self):
        self.run_cmd()
        with captcha_test_mode:
            r = self.client.post('/accounts/register/', {'full_name': 'X', 'phone_number': '9000000001',
                                                         'password1': PASSWORD, 'password2': PASSWORD, **CAPTCHA})
        self.assertContains(r, 'already registered')


class ForcedPasswordChangeTests(BaseCase):
    """The journey of a devotee who was given a temporary password."""
    TEMP = '00001J@in'

    def setUp(self):
        call_command('create_devotee_logins', stdout=StringIO())
        self.assertTrue(self.client.login(username='9000000001', password=self.TEMP))

    def test_every_page_sends_them_to_set_a_password(self):
        for url in ['/search/', '/about/', '/', '/raise-request/', '/accounts/profile/']:
            r = self.client.get(url)
            self.assertRedirects(r, '/accounts/password/change/', fetch_redirect_response=False)

    def test_change_password_page_and_logout_stay_available(self):
        r = self.client.get('/accounts/password/change/')
        self.assertContains(r, 'Set a new password')
        self.assertContains(r, 'temporary password')
        self.assertEqual(self.client.get('/accounts/logout/').status_code, 302)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_static_files_are_not_blocked(self):
        self.assertNotEqual(self.client.get('/static/css/base.css').status_code, 302)

    def test_cannot_keep_the_temporary_password(self):
        r = self.client.post('/accounts/password/change/', {'old_password': self.TEMP, 'new_password1': self.TEMP, 'new_password2': self.TEMP})
        self.assertContains(r, 'must be different')
        self.assertTrue(User.objects.get(username='9000000001').groups.filter(name=MUST_CHANGE_PASSWORD_GROUP).exists())

    def test_after_choosing_a_password_everything_works_and_records_are_theirs(self):
        r = self.client.post('/accounts/password/change/', {'old_password': self.TEMP, 'new_password1': 'Mera@Naya99', 'new_password2': 'Mera@Naya99'})
        self.assertRedirects(r, '/accounts/profile/')
        self.assertFalse(User.objects.get(username='9000000001').groups.filter(name=MUST_CHANGE_PASSWORD_GROUP).exists())
        r = self.client.get('/search/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Asha pending')
        self.assertNotContains(r, 'Bharat secret')
        # the temporary password no longer works
        self.client.logout()
        self.assertFalse(self.client.login(username='9000000001', password=self.TEMP))
        self.assertTrue(self.client.login(username='9000000001', password='Mera@Naya99'))

    def test_login_form_end_to_end(self):
        self.client.logout()
        r = self.client.post('/accounts/login/', {'username': '+91 90000 00001', 'password': self.TEMP}, follow=True)
        self.assertRedirects(r, '/accounts/password/change/')

    def test_committee_users_are_never_forced(self):
        self.client.logout()
        self.login_as('committee')
        self.assertEqual(self.client.get('/search/').status_code, 200)


class DefaultPasswordRuleTests(BaseCase):
    """Signing in with the default password (last 5 digits + J@in) always forces a new password."""

    def login_form(self, username, password):
        return self.client.post('/accounts/login/', {'username': username, 'password': password}, follow=True)

    def test_forced_even_when_the_login_was_not_made_by_the_command(self):
        User.objects.create_user('9000000005', password='00005J@in', first_name='Hand Made')   # no flag set
        r = self.login_form('9000000005', '00005J@in')
        self.assertRedirects(r, '/accounts/password/change/')
        self.assertContains(r, 'Set a new password')

    def test_forced_again_if_an_admin_lifts_the_flag_while_the_default_is_still_in_use(self):
        call_command('create_devotee_logins', stdout=StringIO())
        User.objects.get(username='9000000001').groups.clear()
        self.assertRedirects(self.login_form('9000000001', '00001J@in'), '/accounts/password/change/')

    def test_own_password_is_never_forced(self):
        self.make_devotee()
        self.assertRedirects(self.login_form('9000000001', PASSWORD), reverse('record-list'))

    def test_committee_login_is_never_flagged(self):
        r = self.login_form('committee', PASSWORD)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.get(username='committee').groups.exists())

    def test_default_password_cannot_be_chosen_when_registering(self):
        with captcha_test_mode:
            r = self.client.post('/accounts/register/', {'full_name': 'Asha', 'phone_number': '9700000007',
                                                         'password1': '00007J@in', 'password2': '00007J@in', **CAPTCHA})
        self.assertContains(r, 'too easy to guess')
        self.assertFalse(User.objects.filter(username='9700000007').exists())

    def test_default_password_cannot_be_chosen_when_changing(self):
        self.make_devotee()
        self.login_as('9000000001')
        r = self.client.post('/accounts/password/change/', {'old_password': PASSWORD, 'new_password1': '00001J@in', 'new_password2': '00001J@in'})
        self.assertContains(r, 'too easy to guess')
        self.assertTrue(User.objects.get(username='9000000001').check_password(PASSWORD))
