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

Accounts without a usable PAN (it must start with four letters) are skipped and listed, rather than being
given a weaker password: those devotees can register themselves, or you can add the PAN in the admin and run
the command again.  Existing users are never touched, so the command is safe to run again whenever new accounts
have been added.

Devotees are NOT forced to change the temporary password, so please ask them to change it from
Profile > Change password.
"""
import csv
import re

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from account.models import Account
from account.utils import temporary_password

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
            if not entry['pan'] and temporary_password(account.pan_card, phone):
                entry['pan'] = account.pan_card

        existing = set(User.objects.values_list('username', flat=True))
        todo, without_pan = [], []
        for phone, entry in phones.items():
            if phone in existing:
                continue
            password = temporary_password(entry['pan'], phone)
            if password is None:
                without_pan.append(phone)
            else:
                todo.append((phone, entry['description'], password))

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
        if without_pan:
            self.stdout.write(self.style.WARNING(
                'Skipped {} account(s) with no usable PAN (needs four letters first): {}'.format(
                    len(without_pan), shorten(without_pan))))
            self.stdout.write('  They can register themselves, or add the PAN in the admin and run this again.')
        if invalid:
            self.stdout.write(self.style.WARNING(
                'Skipped {} account(s) whose phone number is not exactly 10 digits: {}'.format(
                    len(invalid), shorten(invalid))))
        if todo and not dry_run:
            self.stdout.write('Temporary password = first 4 letters of the PAN (first letter capital) + "SusJain" '
                              '+ last 2 digits of the mobile number (e.g. AbcdSusJain98).')
            self.stdout.write('Devotees are not forced to change it: ask them to use Profile > Change password.')
            if options['csv']:
                self.stdout.write('Saved the new logins to {}'.format(options['csv']))
