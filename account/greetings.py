# -*- coding: utf-8 -*-
"""Who has a birthday / anniversary coming up, and a ready-to-send WhatsApp greeting for each."""
from datetime import date
from urllib.parse import quote

from django.utils import timezone

from account.models import DevoteeProfile
from mandir.access import get_user_mandir
from mandir.models import Mandir, Record
from mandir.receipts import localize

BIRTHDAY = 'birthday'
ANNIVERSARY = 'anniversary'

BIRTHDAY_MESSAGE = (
    "जय जिनेन्द्र {name} जी 🙏\n\n"
    "{mandir} परिवार की ओर से आपको जन्मदिन की हार्दिक शुभकामनाएँ! "
    "आपका जीवन धर्म, स्वास्थ्य और सुख से परिपूर्ण रहे।")
ANNIVERSARY_MESSAGE = (
    "जय जिनेन्द्र {name} जी 🙏\n\n"
    "{mandir} परिवार की ओर से आपको विवाह वर्षगाँठ की हार्दिक शुभकामनाएँ! "
    "आपका दाम्पत्य जीवन सुखमय और धर्ममय रहे।")


def today_india():
    """Today's date in India (the server clock is UTC)."""
    return localize(timezone.now()).date()


def occurrence_in_year(original, year):
    """The day/month of ``original`` in ``year``; a 29 February celebration moves to 28 February in other years."""
    try:
        return date(year, original.month, original.day)
    except ValueError:
        return date(year, 2, 28)


def next_occurrence(original, today):
    """The first date on or after ``today`` that falls on the day and month of ``original``."""
    this_year = occurrence_in_year(original, today.year)
    return this_year if this_year >= today else occurrence_in_year(original, today.year + 1)


def devotee_profiles_for(user):
    """
    Profiles with a date set, for the devotees this committee user looks after. With a single temple that is
    every registered devotee; with several, those who have a boli record at the user's temple. Superusers see all.
    """
    profiles = (DevoteeProfile.objects.select_related('user')
                .filter(user__is_staff=False, user__is_superuser=False))
    if not user.is_superuser and Mandir.objects.count() > 1:
        phones = Record.objects.filter(mandir=get_user_mandir(user)).values('account__phone_number')
        profiles = profiles.filter(user__username__in=phones)
    return profiles


def whatsapp_link(phone, text):
    if not (phone and phone.isdigit() and len(phone) == 10):
        return ''
    return 'https://wa.me/91{}?text={}'.format(phone, quote(text))


def upcoming(profiles, mandir_name, today, days=30):
    """Birthdays and anniversaries from ``today`` to ``today + days``, soonest first."""
    items = []
    for profile in profiles:
        user = profile.user
        name = user.first_name or user.username
        for kind, original, template in ((BIRTHDAY, profile.date_of_birth, BIRTHDAY_MESSAGE),
                                         (ANNIVERSARY, profile.anniversary if profile.is_married else None,
                                          ANNIVERSARY_MESSAGE)):
            if not original:
                continue
            on = next_occurrence(original, today)
            away = (on - today).days
            if away > days:
                continue
            items.append({
                'kind': kind, 'name': name, 'phone': user.username, 'on': on, 'days_away': away,
                'years': on.year - original.year if kind == ANNIVERSARY else None,
                'photo': profile.photo.url if profile.photo else '',
                'whatsapp': whatsapp_link(user.username, template.format(name=name, mandir=mandir_name)),
            })
    items.sort(key=lambda item: (item['on'], item['kind'], item['name'].lower()))
    return items
