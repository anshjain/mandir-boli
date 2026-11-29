# -*- coding: utf-8 -*-
"""
Create a login for every existing Account that does not have one yet.

    python manage.py create_devotee_logins --dry-run      # see what would happen
    python manage.py create_devotee_logins                # create the logins
    python manage.py create_devotee_logins --csv new.csv  # ...and save mobile / name / password for sending out

The username is the 10-digit mobile number.  The temporary password is made from the account's PAN and
mobile number: the first four letters of the PAN (first letter capital), then "SusJain", then the last two
digits of the number.

    PAN ABCD1928J, mobile 9515535398  ->  AbcdSusJain98

An account with no usable PAN (it must start with four letters) uses the first four digits of the mobile
number in place of the PAN letters:

    no PAN,        mobile 9515535398  ->  9515SusJain98

Existing users are never touched, so the command is safe to run again whenever new accounts have been added.

Devotees are NOT forced to change the temporary password, so please ask them to change it from
Profile > Change password.  A password built from the mobile number alone can be worked out by anyone who
knows the number.
"""
import csv
import re

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from account.models import Account
from account.utils import pan_prefix, temporary_password

PHONE = re.compile(r'^\d{10}$')


def first_name_from(description):
    """The first name in an Account description such as "Asha Jain, Rakesh Jain"."""
    return ' '.join((description or '').split(',')[0].split())[:60]


def shorten(values, limit=10):
    return ', '.join(repr(v) for v in values[:limit]) + (' ...' if len(values) > limit else '')


class Command(BaseCommand):
    help = 'Create logins (mobile number + temporary password) for all existing accounts that have none.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Show what would be created without changing anything.')
        parser.add_argument('--csv', metavar='FILE',
                            help='Write mobile number, name and temporary password of the new logins to this file.')

    def handle(self, *args, **options):
        dry_run = options['dry_run']

        # One entry per mobile number (Account.phone_number is not unique): the first description and the first
        # usable PAN found, oldest account first.
        phones, invalid = {}, []
        for account in Account.objects.order_by('id').only('phone_number', 'description', 'pan_card'):
            phone = (account.phone_number or '').strip()
            if not PHONE.match(phone):
                invalid.append(account.phone_number)
                continue
            entry = phones.setdefault(phone, {'description': None, 'pan': None})
            if not entry['description']:
                entry['description'] = account.description
            if not entry['pan'] and pan_prefix(account.pan_card):
                entry['pan'] = account.pan_card

        existing = set(User.objects.values_list('username', flat=True))
        todo, mobile_based = [], []
        for phone, entry in phones.items():
            if phone in existing:
                continue
            todo.append((phone, entry['description'], temporary_password(entry['pan'], phone)))
            if not pan_prefix(entry['pan']):
                mobile_based.append(phone)

        created = []
        if todo and not dry_run:
            with transaction.atomic():
                for number, (phone, description, password) in enumerate(todo, 1):
                    user = User(username=phone, first_name=first_name_from(description))
                    user.set_password(password)
                    user.save()
                    created.append((phone, user.first_name, password))
                    if number % 100 == 0:
                        self.stdout.write('  ... {} / {}'.format(number, len(todo)))

        if options['csv'] and created:
            with open(options['csv'], 'w', newline='', encoding='utf-8') as handle:
                writer = csv.writer(handle)
                writer.writerow(['mobile', 'name', 'temporary_password'])
                writer.writerows(created)

        verb = 'Would create' if dry_run else 'Created'
        self.stdout.write(self.style.SUCCESS('{} {} login(s).'.format(verb, len(todo))))
        self.stdout.write('Already had a login (left untouched): {}'.format(sum(1 for p in phones if p in existing)))
        if mobile_based:
            self.stdout.write(self.style.WARNING(
                '{} of these have no usable PAN, so their password uses the first 4 digits of the mobile number '
                'instead (anyone who knows the number can work it out): {}'.format(
                    len(mobile_based), shorten(mobile_based))))
        if invalid:
            self.stdout.write(self.style.WARNING(
                'Skipped {} account(s) whose phone number is not exactly 10 digits: {}'.format(
                    len(invalid), shorten(invalid))))
        if todo and not dry_run:
            self.stdout.write('Temporary password = first 4 letters of the PAN (first letter capital), or the first 4 '
                              'digits of the mobile number if there is no PAN, + "SusJain" + last 2 digits of the '
                              'mobile number (e.g. AbcdSusJain98 / 9515SusJain98).')
            self.stdout.write('Devotees are not forced to change it: ask them to use Profile > Change password.')
            if options['csv']:
                self.stdout.write('Saved the new logins to {}'.format(options['csv']))
