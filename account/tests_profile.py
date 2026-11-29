# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import io
import os
import re
import shutil
import tempfile
from datetime import date
from unittest import mock
from urllib.parse import quote

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from PIL import Image

from account import greetings, photos
from account.models import DevoteeProfile
from account.tests import PASSWORD, BaseCase
from mandir.models import Mandir

TEMP_MEDIA = tempfile.mkdtemp(prefix='mandir-test-media-')


def tearDownModule():
    shutil.rmtree(TEMP_MEDIA, ignore_errors=True)


def image_file(name='me.jpg', size=(800, 600), color='red', fmt='JPEG', mode='RGB', **save_kwargs):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, fmt, **save_kwargs)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/' + fmt.lower())


class PhotoProcessingTests(SimpleTestCase):
    def open_result(self, result):
        return Image.open(io.BytesIO(result.read()))

    def test_result_is_a_400_square_jpeg(self):
        for size in [(800, 600), (600, 800), (50, 50), (4000, 300)]:
            image = self.open_result(photos.process_profile_photo(image_file(size=size)))
            self.assertEqual((image.format, image.size), ('JPEG', (400, 400)), size)

    def test_all_metadata_is_removed(self):
        exif = Image.Exif()
        exif[0x013B] = 'secret-artist'          # Artist
        exif[0x010F] = 'secret-camera'          # Make
        source = image_file(exif=exif)
        self.assertIn(b'secret-artist', source.read())     # the upload really did carry metadata
        source.seek(0)
        result = photos.process_profile_photo(source)
        data = result.read()
        self.assertNotIn(b'secret-artist', data)
        self.assertNotIn(b'secret-camera', data)
        self.assertEqual(len(Image.open(io.BytesIO(data)).getexif()), 0)

    def test_transparent_png_gets_a_white_background(self):
        source = image_file('logo.png', size=(100, 100), color=(0, 0, 0, 0), fmt='PNG', mode='RGBA')
        image = self.open_result(photos.process_profile_photo(source)).convert('RGB')
        r, g, b = image.getpixel((5, 5))
        self.assertTrue(r > 240 and g > 240 and b > 240)

    def test_names_cannot_be_guessed(self):
        first = photos.process_profile_photo(image_file()).name
        second = photos.process_profile_photo(image_file()).name
        self.assertRegex(first, r'^[0-9a-f]{32}\.jpg$')
        self.assertNotEqual(first, second)

    def test_rejects_things_that_are_not_images(self):
        with self.assertRaises(ValidationError):
            photos.process_profile_photo(SimpleUploadedFile('a.jpg', b'definitely not an image'))

    def test_rejects_oversized_files_and_pixel_bombs(self):
        with mock.patch.object(photos, 'MAX_UPLOAD_BYTES', 100):
            with self.assertRaisesMessage(ValidationError, 'too large'):
                photos.process_profile_photo(image_file())
        with mock.patch.object(photos, 'MAX_PIXELS', 1000):
            with self.assertRaisesMessage(ValidationError, 'too many pixels'):
                photos.process_profile_photo(image_file())


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class ProfileFieldsTests(BaseCase):
    def setUp(self):
        self.user = self.make_devotee()
        self.login_as('9000000001')

    def post(self, **extra):
        data = {'full_name': 'Asha Jain', 'email': 'asha@example.com', 'pan_card': ''}
        data.update(extra)
        return self.client.post('/accounts/profile/', data)

    def profile(self):
        return DevoteeProfile.objects.get(user=self.user)

    def test_form_offers_the_new_fields_and_a_consent_note(self):
        r = self.client.get('/accounts/profile/')
        for text in ['Profile photo', 'Date of birth', 'I am married', 'multipart/form-data', 'never share them']:
            self.assertContains(r, text)
        self.assertRegex(r.content.decode(), r'id="anniversary-row"\s+hidden')      # hidden until "married" is ticked

    def test_save_birthday_and_anniversary(self):
        r = self.post(date_of_birth='1980-10-19', is_married='on', anniversary='2005-02-14')
        self.assertRedirects(r, '/accounts/profile/')
        profile = self.profile()
        self.assertEqual((profile.date_of_birth, profile.is_married, profile.anniversary),
                         (date(1980, 10, 19), True, date(2005, 2, 14)))
        page = self.client.get('/accounts/profile/')
        self.assertContains(page, 'value="1980-10-19"')
        self.assertContains(page, 'value="2005-02-14"')
        self.assertNotRegex(page.content.decode(), r'id="anniversary-row"\s+hidden')

    def test_anniversary_is_dropped_when_not_married(self):
        self.post(date_of_birth='1980-10-19', anniversary='2005-02-14')           # "married" not ticked
        profile = self.profile()
        self.assertEqual((profile.is_married, profile.anniversary), (False, None))

    def test_everything_is_optional_and_can_be_removed_again(self):
        self.post(date_of_birth='1980-10-19', is_married='on', anniversary='2005-02-14')
        r = self.post()                                                         # nothing filled in
        self.assertEqual(r.status_code, 302)
        profile = self.profile()
        self.assertEqual((profile.date_of_birth, profile.is_married, profile.anniversary), (None, False, None))

    def test_date_validation(self):
        cases = [({'date_of_birth': '2999-01-01'}, 'cannot be in the future'),
                 ({'date_of_birth': '1850-01-01'}, 'check the year'),
                 ({'date_of_birth': '1980-01-01', 'is_married': 'on', 'anniversary': '2999-01-01'}, 'cannot be in the future'),
                 ({'date_of_birth': '1980-01-01', 'is_married': 'on', 'anniversary': '1975-01-01'}, 'after your date of birth'),
                 ({'date_of_birth': 'not-a-date'}, 'valid date')]
        for fields, message in cases:
            r = self.post(**fields)
            self.assertEqual(r.status_code, 200, fields)
            self.assertContains(r, message)
        self.assertFalse(DevoteeProfile.objects.filter(user=self.user, date_of_birth__isnull=False).exists())

    def test_photo_upload_is_resized_and_stored_under_a_random_name(self):
        self.post(photo=image_file(size=(1200, 900)))
        photo = self.profile().photo
        self.assertRegex(photo.name, r'^profile_pics/[0-9a-f]{32}\.jpg$')
        self.assertTrue(os.path.exists(photo.path))
        with Image.open(photo.path) as stored:
            self.assertEqual(stored.size, (400, 400))
        page = self.client.get('/accounts/profile/')
        self.assertContains(page, photo.url)
        self.assertContains(page, 'Remove my photo')

    def test_replacing_and_removing_a_photo_deletes_the_old_file(self):
        self.post(photo=image_file())
        first = self.profile().photo.path
        self.post(photo=image_file(color='blue'))
        second = self.profile().photo.path
        self.assertNotEqual(first, second)
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.post(remove_photo='on')
        self.assertFalse(os.path.exists(second))
        self.assertFalse(self.profile().photo)

    def test_editing_other_details_keeps_the_photo(self):
        self.post(photo=image_file())
        kept = self.profile().photo.name
        self.post(full_name='Asha K Jain')
        self.assertEqual(self.profile().photo.name, kept)
        self.assertTrue(os.path.exists(self.profile().photo.path))

    def test_bad_upload_changes_nothing_and_shows_an_error(self):
        self.post(photo=image_file(), date_of_birth='1980-10-19')
        before = self.profile().photo.name
        r = self.post(photo=SimpleUploadedFile('virus.jpg', b'not an image', content_type='image/jpeg'),
                      date_of_birth='1990-01-01')
        self.assertContains(r, 'valid image')
        profile = self.profile()
        self.assertEqual((profile.photo.name, profile.date_of_birth), (before, date(1980, 10, 19)))

    def test_prompt_on_records_page_until_a_birthday_is_added(self):
        self.assertContains(self.client.get('/search/'), 'Add your birthday and anniversary')
        self.post(date_of_birth='1980-10-19')
        self.assertNotContains(self.client.get('/search/'), 'Add your birthday and anniversary')

    def test_committee_is_not_prompted(self):
        self.client.logout()
        self.login_as('committee')
        self.assertNotContains(self.client.get('/search/'), 'Add your birthday and anniversary')


class OccurrenceTests(SimpleTestCase):
    def test_next_occurrence(self):
        today = date(2026, 10, 19)
        self.assertEqual(greetings.next_occurrence(date(1980, 10, 19), today), date(2026, 10, 19))     # today
        self.assertEqual(greetings.next_occurrence(date(1980, 10, 25), today), date(2026, 10, 25))
        self.assertEqual(greetings.next_occurrence(date(1980, 3, 1), today), date(2027, 3, 1))        # already passed
        self.assertEqual(greetings.next_occurrence(date(1980, 12, 31), date(2026, 12, 31)), date(2026, 12, 31))

    def test_29_february_moves_to_the_28th_in_other_years(self):
        leap_day = date(1984, 2, 29)
        self.assertEqual(greetings.next_occurrence(leap_day, date(2027, 1, 10)), date(2027, 2, 28))
        self.assertEqual(greetings.next_occurrence(leap_day, date(2028, 1, 10)), date(2028, 2, 29))


class GreetingsViewTests(BaseCase):
    TODAY = date(2026, 10, 19)

    @classmethod
    def setUpTestData(cls):
        super(GreetingsViewTests, cls).setUpTestData()

        def devotee(phone, name, dob=None, married=False, anniversary=None):
            user = User.objects.create_user(phone, password=PASSWORD, first_name=name)
            DevoteeProfile.objects.create(user=user, date_of_birth=dob, is_married=married, anniversary=anniversary)
            return user

        cls.today_birthday = devotee('9100000001', 'Today Birthday', dob=date(1980, 10, 19))
        cls.soon_anniversary = devotee('9100000002', 'Soon Couple', dob=date(1975, 1, 5), married=True,
                                       anniversary=date(2001, 10, 25))
        cls.far_birthday = devotee('9100000003', 'Far Away', dob=date(1990, 12, 25))
        cls.unmarried_with_date = devotee('9100000004', 'Not Married', anniversary=date(2001, 10, 20))
        cls.nothing = devotee('9100000005', 'Shares Nothing')

    def setUp(self):
        patcher = mock.patch('account.greetings.today_india', return_value=self.TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get_page(self, username='committee'):
        self.login_as(username)
        return self.client.get('/greetings/')

    def test_today_and_upcoming_sections(self):
        r = self.get_page()
        self.assertEqual([i['name'] for i in r.context['today_items']], ['Today Birthday'])
        self.assertEqual([i['name'] for i in r.context['upcoming_items']], ['Soon Couple'])
        self.assertContains(r, 'Today Birthday')
        self.assertContains(r, 'Anniversary · 25 years')
        self.assertContains(r, '+91 9100000002')
        for hidden in ['Far Away', 'Not Married', 'Shares Nothing']:
            self.assertNotContains(r, hidden)

    def test_whatsapp_link_carries_a_ready_greeting(self):
        item = self.get_page().context['today_items'][0]
        self.assertTrue(item['whatsapp'].startswith('https://wa.me/919100000001?text='))
        self.assertIn(quote('जन्मदिन की हार्दिक शुभकामनाएँ'), item['whatsapp'])
        self.assertIn(quote('Today Birthday'), item['whatsapp'])

    def test_birthday_year_is_never_shown(self):
        self.assertNotContains(self.get_page(), '1980')

    def test_devotees_and_visitors_cannot_open_it(self):
        self.client.logout()
        self.assertIn('/accounts/login/', self.client.get('/greetings/')['Location'])
        self.make_devotee()
        self.login_as('9000000001')
        self.assertRedirects(self.client.get('/greetings/'), '/', fetch_redirect_response=False)

    def test_committee_staff_and_superusers_are_not_listed_as_devotees(self):
        DevoteeProfile.objects.create(user=self.committee, date_of_birth=date(1970, 10, 19))
        names = [i['name'] for i in self.get_page().context['today_items']]
        self.assertNotIn('committee', names)

    def test_with_several_temples_a_committee_sees_only_their_own_devotees(self):
        # 9000000001 already has boli records at the main temple (see BaseCase)
        User.objects.filter(pk=self.today_birthday.pk).update(username='9000000001')
        Mandir.objects.create(id=2, name='Other Mandir', email='o@example.com', status=True)
        r = self.get_page('committee')
        self.assertEqual([i['phone'] for i in r.context['today_items']], ['9000000001'])
        self.assertEqual(r.context['upcoming_items'], [])                  # the other devotees have no record here
        self.client.logout()
        User.objects.create_superuser('root', 'root@example.com', PASSWORD)
        root = self.get_page('root')                                       # superusers see everyone
        self.assertEqual(len(root.context['today_items']) + len(root.context['upcoming_items']), 2)

    def test_menu_link_is_for_committee_only(self):
        self.assertContains(self.get_page(), reverse_greetings())
        self.client.logout()
        self.make_devotee()
        self.login_as('9000000001')
        self.assertNotContains(self.client.get('/search/'), reverse_greetings())


def reverse_greetings():
    from django.urls import reverse
    return reverse('greetings')


class DevoteeProfileAdminTests(BaseCase):
    def test_admin_lists_profiles(self):
        user = self.make_devotee()
        DevoteeProfile.objects.create(user=user, date_of_birth=date(1980, 10, 19))
        User.objects.create_superuser('root', 'r@example.com', PASSWORD)
        self.login_as('root')
        r = self.client.get('/admin/account/devoteeprofile/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, '9000000001')
