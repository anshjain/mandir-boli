# -*- coding: utf-8 -*-
from __future__ import unicode_literals

from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from account.models import Account, UserProfile
from mandir.models import BoliChoice, Mandir, Receipt, Record
from mandir.receipts import (amount_in_words, build_receipt_pdf, create_receipt, format_rupees, mask_pan,
                             per_record_payment, receipt_context)

PASSWORD = 'Jain@Pathshala42'
PAY = {'payment_mode': 'Cash', 'send_to': 'asha@example.com', 'partial_payment': '', 'id_details': '',
       'pan_card': '', 'remark': ''}


class MoneyHelperTests(TestCase):
    def test_amount_in_words(self):
        cases = {0: 'Rupees Zero Only', 1: 'Rupees One Only', 19: 'Rupees Nineteen Only', 21: 'Rupees Twenty One Only',
                 100: 'Rupees One Hundred Only', 101: 'Rupees One Hundred One Only',
                 1000: 'Rupees One Thousand Only', 5100: 'Rupees Five Thousand One Hundred Only',
                 21000: 'Rupees Twenty One Thousand Only', 100000: 'Rupees One Lakh Only',
                 1234567: 'Rupees Twelve Lakh Thirty Four Thousand Five Hundred Sixty Seven Only',
                 10000000: 'Rupees One Crore Only',
                 123456789: 'Rupees Twelve Crore Thirty Four Lakh Fifty Six Thousand Seven Hundred Eighty Nine Only'}
        for amount, words in cases.items():
            self.assertEqual(amount_in_words(amount), words, amount)

    def test_indian_digit_grouping(self):
        for value, text in [(0, '0'), (999, '999'), (1000, '1,000'), (12345, '12,345'), (100000, '1,00,000'),
                            (1234567, '12,34,567'), (12345678, '1,23,45,678')]:
            self.assertEqual(format_rupees(value), text)

    def test_pan_is_masked(self):
        self.assertEqual(mask_pan('ABCDE1234F'), 'XXXXX1234F')
        self.assertEqual(mask_pan(''), '')
        self.assertEqual(mask_pan(None), '')


class ReceiptCase(TestCase):
    """A temple, a devotee with records, a second devotee, committee users for two temples."""

    @classmethod
    def setUpTestData(cls):
        cls.mandir = Mandir.objects.create(id=1, name='Test Mandir', email='mandir@example.com', status=True,
                                           committee_name='श्री नेमीनाथ ट्रस्ट', contract_number='9552105933')
        cls.other_mandir = Mandir.objects.create(id=2, name='Other Mandir', email='other@example.com', status=True)
        cls.title = BoliChoice.objects.create(name='Shantidhara')
        cls.title_hi = BoliChoice.objects.create(name='अभिषेक')
        cls.acc = Account.objects.create(phone_number='9000000001', description='आशा जैन, Rakesh Jain')
        cls.acc_b = Account.objects.create(phone_number='9000000002', description='Bharat Shah')
        now = timezone.now()
        cls.rec1 = Record.objects.create(mandir=cls.mandir, account=cls.acc, title=cls.title, amount=5100, boli_date=now)
        cls.rec2 = Record.objects.create(mandir=cls.mandir, account=cls.acc, title=cls.title_hi, amount=2100, boli_date=now)
        cls.rec_b = Record.objects.create(mandir=cls.mandir, account=cls.acc_b, title=cls.title, amount=777, boli_date=now)

        cls.devotee = User.objects.create_user('9000000001', password=PASSWORD, first_name='Asha', email='asha@example.com')
        cls.devotee_b = User.objects.create_user('9000000002', password=PASSWORD, first_name='Bharat')
        cls.committee = User.objects.create_user('committee', password=PASSWORD, is_staff=True)
        UserProfile.objects.create(user=cls.committee, mandir=cls.mandir)
        cls.other_committee = User.objects.create_user('othercommittee', password=PASSWORD, is_staff=True)
        UserProfile.objects.create(user=cls.other_committee, mandir=cls.other_mandir)
        cls.root = User.objects.create_superuser('root', 'root@example.com', PASSWORD)

    def login_as(self, username):
        self.assertTrue(self.client.login(username=username, password=PASSWORD))

    def pay(self, record_id, **extra):
        data = dict(PAY, record_id=str(record_id))
        data.update(extra)
        return self.client.post('/payment/done/', data)

    def make_receipt(self, record=None, phone='9000000001'):
        """A receipt created directly (without going through the payment view)."""
        record = record or self.rec1
        rows = per_record_payment([record], 0, record.amount)
        return create_receipt(self.mandir, record.account, 'Asha Jain', phone, 'asha@example.com', 'ABCDE1234F',
                              'Online', 'UPI123', 'thanks', timezone.now(), rows)


class PaymentCreatesReceiptTests(ReceiptCase):
    def setUp(self):
        self.login_as('9000000001')

    def test_full_payment_issues_receipt_and_redirects_to_it(self):
        r = self.pay(self.rec1.id, id_details='UTR998877', payment_mode='Online')
        receipt = Receipt.objects.get()
        self.assertRedirects(r, reverse('receipt-detail', args=[receipt.number]))
        self.assertEqual(receipt.number, 'RCT-{}-{:05d}'.format(timezone.now().year, receipt.pk))
        self.assertEqual((receipt.amount, receipt.phone_number, receipt.payment_mode, receipt.reference),
                         (5100, '9000000001', 'Online', 'UTR998877'))
        self.assertEqual(receipt.paid_by_name, 'आशा जैन')
        self.assertEqual(receipt.created_by, self.devotee)
        item = receipt.items.get()
        self.assertEqual((item.record_id, item.title, item.boli_amount, item.amount_paid, item.balance),
                         (self.rec1.id, 'Shantidhara', 5100, 5100, 0))
        self.rec1.refresh_from_db()
        self.assertTrue(self.rec1.paid)

    def test_receipt_page_shows_details_and_download(self):
        self.pay(self.rec1.id)
        receipt = Receipt.objects.get()
        r = self.client.get(reverse('receipt-detail', args=[receipt.number]))
        self.assertContains(r, receipt.number)
        self.assertContains(r, '₹ 5,100')
        self.assertContains(r, 'Rupees Five Thousand One Hundred Only')
        self.assertContains(r, 'Download PDF')
        self.assertContains(r, 'भुगतान रसीद')
        self.assertContains(r, 'has been emailed to asha@example.com')

    def test_receipt_is_emailed_with_the_pdf_attached(self):
        self.pay(self.rec1.id)
        receipt = Receipt.objects.get()
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertIn(receipt.number, message.subject)
        self.assertIn('asha@example.com', message.to)
        self.assertIn(receipt.number, message.body)           # the Hindi thank-you note mentions it
        filename, content, mimetype = message.attachments[0]
        self.assertEqual((filename, mimetype), (receipt.number + '.pdf', 'application/pdf'))
        self.assertTrue(content.startswith(b'%PDF'))
        receipt.refresh_from_db()
        self.assertIsNotNone(receipt.emailed_at)

    def test_partial_payments_each_get_a_receipt_and_balance(self):
        self.pay(self.rec1.id, partial_payment='2000')
        first = Receipt.objects.get()
        item = first.items.get()
        self.assertEqual((first.amount, item.amount_paid, item.balance), (2000, 2000, 3100))
        self.rec1.refresh_from_db()
        self.assertEqual((self.rec1.paid, self.rec1.remaining_amt), (False, 3100))

        self.pay(self.rec1.id, partial_payment='3100')
        self.assertEqual(Receipt.objects.count(), 2)
        second = Receipt.objects.exclude(pk=first.pk).get()
        self.assertEqual((second.amount, second.items.get().balance), (3100, 0))
        self.rec1.refresh_from_db()
        self.assertTrue(self.rec1.paid)

    def test_pay_all_gives_one_receipt_with_a_line_per_record(self):
        self.pay('01')
        receipt = Receipt.objects.get()
        self.assertEqual(receipt.amount, 5100 + 2100)
        self.assertEqual({i.title for i in receipt.items.all()}, {'Shantidhara', 'अभिषेक'})
        self.assertFalse(Record.objects.filter(account=self.acc, paid=False).exists())
        self.assertFalse(Receipt.objects.filter(items__record=self.rec_b).exists())     # not Bharat's

    def test_pay_selected_records(self):
        self.pay('{},{}'.format(self.rec1.id, self.rec2.id))
        self.assertEqual(Receipt.objects.get().items.count(), 2)

    def test_part_paid_record_receipt_covers_only_what_was_still_due(self):
        Record.objects.filter(pk=self.rec2.pk).update(remaining_amt=1000)
        self.pay(self.rec2.id)
        item = Receipt.objects.get().items.get()
        self.assertEqual((item.boli_amount, item.amount_paid, item.balance), (2100, 1000, 0))

    def test_pan_on_receipt_is_taken_from_account_when_form_is_masked(self):
        Account.objects.filter(pk=self.acc.pk).update(pan_card='ABCDE1234F')
        self.pay(self.rec1.id, pan_card='********')
        self.assertEqual(Receipt.objects.get().pan_card, 'ABCDE1234F')
        self.assertEqual(receipt_context(Receipt.objects.get())['pan'], 'XXXXX1234F')

    def test_new_pan_is_saved_and_printed_masked(self):
        self.pay(self.rec1.id, pan_card='PQRST5678U')
        self.assertEqual(Account.objects.get(pk=self.acc.pk).pan_card, 'PQRST5678U')
        self.assertEqual(Receipt.objects.get().pan_card, 'PQRST5678U')


class PaymentFailureTests(ReceiptCase):
    def setUp(self):
        self.login_as('9000000001')

    def test_email_failure_does_not_undo_the_payment(self):
        with mock.patch.object(EmailMessage, 'send', side_effect=RuntimeError('smtp down')):
            r = self.pay(self.rec1.id)
        receipt = Receipt.objects.get()
        # (don't let assertRedirects fetch the page: that would use up the one-time flash message)
        self.assertRedirects(r, reverse('receipt-detail', args=[receipt.number]), fetch_redirect_response=False)
        self.rec1.refresh_from_db()
        self.assertTrue(self.rec1.paid)
        self.assertIsNone(receipt.emailed_at)
        page = self.client.get(reverse('receipt-detail', args=[receipt.number]))
        self.assertContains(page, 'could not email it')
        self.assertContains(page, 'Download PDF')

    def test_overpayment_leaves_no_receipt_and_no_change(self):
        r = self.pay(self.rec1.id, partial_payment='999999')
        self.assertEqual(Receipt.objects.count(), 0)
        self.rec1.refresh_from_db()
        self.assertEqual((self.rec1.paid, self.rec1.remaining_amt), (False, 0))
        self.assertRedirects(r, reverse('record-list') + '#record', fetch_redirect_response=False)

    def test_zero_or_negative_amounts_are_rejected(self):
        for bad in ('0', '-500'):
            self.pay(self.rec1.id, partial_payment=bad)
        self.assertEqual(Receipt.objects.count(), 0)
        self.rec1.refresh_from_db()
        self.assertEqual((self.rec1.paid, self.rec1.remaining_amt), (False, 0))

    def test_cannot_pay_someone_elses_record(self):
        self.pay(self.rec_b.id)
        self.assertEqual(Receipt.objects.count(), 0)
        self.rec_b.refresh_from_db()
        self.assertFalse(self.rec_b.paid)


class CommitteePaymentTests(ReceiptCase):
    def test_committee_payment_for_a_devotee_issues_receipt_with_back_link(self):
        self.login_as('committee')
        r = self.client.post('/payment/done/', dict(PAY, record_id=str(self.rec_b.id), phone_number='9000000002',
                                                    send_to='bharat@example.com'))
        receipt = Receipt.objects.get()
        self.assertRedirects(r, reverse('receipt-detail', args=[receipt.number]))
        self.assertEqual((receipt.phone_number, receipt.created_by), ('9000000002', self.committee))
        page = self.client.get(reverse('receipt-detail', args=[receipt.number]))
        self.assertContains(page, '?phone_number=9000000002')


class ReceiptAccessTests(ReceiptCase):
    def setUp(self):
        self.receipt = self.make_receipt()
        self.urls = [reverse('receipt-detail', args=[self.receipt.number]),
                     reverse('receipt-pdf', args=[self.receipt.number])]

    def test_anonymous_is_sent_to_login(self):
        for url in self.urls + [reverse('receipt-list')]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn('/accounts/login/', r['Location'])

    def test_owner_can_open_and_download(self):
        self.login_as('9000000001')
        for url in self.urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_another_devotee_gets_404_everywhere(self):
        self.login_as('9000000002')
        for url in self.urls:
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post(reverse('receipt-email', args=[self.receipt.number])).status_code, 404)

    def test_committee_of_the_same_temple_can_open(self):
        self.login_as('committee')
        for url in self.urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_committee_of_another_temple_cannot(self):
        self.login_as('othercommittee')
        for url in self.urls:
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_superuser_can_open(self):
        self.login_as('root')
        self.assertEqual(self.client.get(self.urls[0]).status_code, 200)


class ReceiptDownloadAndEmailTests(ReceiptCase):
    def setUp(self):
        self.receipt = self.make_receipt()
        self.login_as('9000000001')

    def test_pdf_download(self):
        r = self.client.get(reverse('receipt-pdf', args=[self.receipt.number]))
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertEqual(r['Content-Disposition'], 'attachment; filename="{}.pdf"'.format(self.receipt.number))
        self.assertTrue(r.content.startswith(b'%PDF'))

    def test_pdf_can_be_viewed_inline(self):
        r = self.client.get(reverse('receipt-pdf', args=[self.receipt.number]) + '?inline=1')
        self.assertTrue(r['Content-Disposition'].startswith('inline'))

    def test_email_again_goes_to_the_receipt_address_with_pdf(self):
        r = self.client.post(reverse('receipt-email', args=[self.receipt.number]), follow=True)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['asha@example.com'])
        self.assertTrue(mail.outbox[0].attachments[0][1].startswith(b'%PDF'))
        self.assertContains(r, 'Receipt emailed to asha@example.com')

    def test_email_again_needs_post(self):
        self.assertEqual(self.client.get(reverse('receipt-email', args=[self.receipt.number])).status_code, 405)

    def test_email_again_reports_failure(self):
        with mock.patch.object(EmailMessage, 'send', side_effect=RuntimeError('smtp down')):
            r = self.client.post(reverse('receipt-email', args=[self.receipt.number]), follow=True)
        self.assertContains(r, 'could not send the email')


class ReceiptListTests(ReceiptCase):
    def setUp(self):
        self.mine = self.make_receipt(self.rec1)
        self.his = self.make_receipt(self.rec_b, phone='9000000002')

    def test_devotee_sees_only_their_own(self):
        self.login_as('9000000001')
        r = self.client.get(reverse('receipt-list'))
        self.assertContains(r, self.mine.number)
        self.assertNotContains(r, self.his.number)

    def test_committee_sees_the_temples_receipts_and_can_search(self):
        self.login_as('committee')
        r = self.client.get(reverse('receipt-list'))
        self.assertContains(r, self.mine.number)
        self.assertContains(r, self.his.number)
        r = self.client.get(reverse('receipt-list'), {'q': '9000000002'})
        self.assertNotContains(r, self.mine.number)
        self.assertContains(r, self.his.number)

    def test_empty_state(self):
        Receipt.objects.all().delete()
        self.login_as('9000000001')
        self.assertContains(self.client.get(reverse('receipt-list')), 'No receipts yet')

    def test_records_page_links_to_the_receipt(self):
        self.login_as('9000000001')
        self.assertContains(self.client.get('/search/'), reverse('receipt-detail', args=[self.mine.number]))

    def test_nav_has_receipts_link(self):
        self.login_as('9000000001')
        self.assertContains(self.client.get('/search/'), reverse('receipt-list'))


class ReceiptPdfTests(ReceiptCase):
    def test_pdf_builds_with_hindi_text(self):
        receipt = self.make_receipt(self.rec2)          # Hindi boli title, Hindi committee name on the mandir
        pdf = build_receipt_pdf(receipt)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 5000)

    def test_missing_logo_file_does_not_break_the_pdf(self):
        Mandir.objects.filter(pk=self.mandir.pk).update(logo='logos/does-not-exist.png')
        receipt = self.make_receipt()
        receipt.mandir.refresh_from_db()
        self.assertTrue(build_receipt_pdf(receipt).startswith(b'%PDF'))

    def test_many_records_still_build(self):
        records = [Record.objects.create(mandir=self.mandir, account=self.acc, title=self.title, amount=501 + i,
                                         boli_date=timezone.now()) for i in range(40)]
        rows = per_record_payment(records, 0, 0)
        receipt = create_receipt(self.mandir, self.acc, 'Asha', '9000000001', '', '', 'Cash', '', '', timezone.now(), rows)
        self.assertEqual(receipt.items.count(), 40)
        self.assertTrue(build_receipt_pdf(receipt).startswith(b'%PDF'))

    def test_receipt_is_a_snapshot(self):
        receipt = self.make_receipt()
        Record.objects.filter(pk=self.rec1.pk).update(amount=1)
        BoliChoice.objects.filter(pk=self.title.pk).update(name='Renamed')
        self.rec1.delete()                               # deleting the record must not break the receipt
        receipt = Receipt.objects.get(pk=receipt.pk)
        item = receipt.items.get()
        self.assertEqual((item.title, item.boli_amount, item.record_id), ('Shantidhara', 5100, None))
        self.assertTrue(build_receipt_pdf(receipt).startswith(b'%PDF'))

    def test_times_are_shown_in_indian_time(self):
        receipt = self.make_receipt()
        Receipt.objects.filter(pk=receipt.pk).update(paid_on=timezone.datetime(2026, 10, 19, 18, 45, tzinfo=timezone.utc))
        context = receipt_context(Receipt.objects.get(pk=receipt.pk))
        self.assertEqual((context['date'], context['time']), ('20 Oct 2026', '12:15 AM'))


class ReceiptAdminTests(ReceiptCase):
    def test_admin_lists_and_shows_receipts_read_only(self):
        receipt = self.make_receipt()
        self.login_as('root')
        r = self.client.get('/admin/mandir/receipt/')
        self.assertContains(r, receipt.number)
        self.assertContains(r, 'Download PDF')
        self.assertEqual(self.client.get('/admin/mandir/receipt/{}/change/'.format(receipt.pk)).status_code, 200)
        self.assertEqual(self.client.get('/admin/mandir/receipt/add/').status_code, 403)
        self.assertEqual(self.client.post('/admin/mandir/receipt/{}/delete/'.format(receipt.pk)).status_code, 403)
        self.assertTrue(Receipt.objects.filter(pk=receipt.pk).exists())
