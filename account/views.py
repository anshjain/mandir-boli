# -*- coding: utf-8 -*-
from __future__ import unicode_literals

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.models import Group
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import PasswordChangeView
from django.db import IntegrityError
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import FormView, TemplateView

from account import greetings
from account.forms import DifferentPasswordChangeForm, ProfileForm, RegisterForm
from account.models import Account, DevoteeProfile
from account.utils import MUST_CHANGE_PASSWORD_GROUP, get_or_create_account, needs_password_change
from mandir.access import default_mandir, get_user_mandir, is_committee_user


class BrandContextMixin(object):
    """Gives the auth pages the temple branding (logo / name) that base.html expects."""

    def get_context_data(self, **kwargs):
        context = super(BrandContextMixin, self).get_context_data(**kwargs)
        mandir = default_mandir()
        context.update({'mandir': mandir, 'mandirs': [mandir] if mandir else []})
        return context


class RegisterView(BrandContextMixin, FormView):
    """Self-service sign-up. The mobile number is the username."""
    template_name = 'register.html'
    form_class = RegisterForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect('home')
        return super(RegisterView, self).dispatch(request, *args, **kwargs)

    def get_next_url(self):
        target = self.request.POST.get('next') or self.request.GET.get('next') or ''
        safe = url_has_allowed_host_and_scheme(target, allowed_hosts={self.request.get_host()},
                                               require_https=self.request.is_secure())
        return target if (target and safe) else ''

    def get_context_data(self, **kwargs):
        context = super(RegisterView, self).get_context_data(**kwargs)
        context['next'] = self.get_next_url()
        return context

    def form_valid(self, form):
        try:
            user = form.save()
        except IntegrityError:
            # Someone registered the same number a moment ago.
            form.add_error('phone_number', 'This mobile number is already registered. Please log in instead.')
            return self.form_invalid(form)
        login(self.request, user)
        messages.success(self.request, 'Welcome, {}! Your profile is ready.'.format(user.first_name))
        return redirect(self.get_next_url() or 'record-list')


class ProfileView(LoginRequiredMixin, BrandContextMixin, FormView):
    """A devotee views / edits their name, email and PAN."""
    template_name = 'profile.html'
    form_class = ProfileForm
    success_url = reverse_lazy('profile')

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and is_committee_user(request.user):
            return redirect('home')   # committee users manage themselves through the admin
        return super(ProfileView, self).dispatch(request, *args, **kwargs)

    def get_profile(self):
        return DevoteeProfile.objects.filter(user=self.request.user).first()

    def get_initial(self):
        user = self.request.user
        account = Account.objects.filter(phone_number=user.username).order_by('id').first()
        profile = self.get_profile()
        return {'full_name': user.first_name, 'email': user.email,
                'pan_card': (account.pan_card if account else '') or '',
                'date_of_birth': profile.date_of_birth if profile else None,
                'is_married': profile.is_married if profile else False,
                'anniversary': profile.anniversary if profile else None}

    def get_context_data(self, **kwargs):
        context = super(ProfileView, self).get_context_data(**kwargs)
        context['phone_number'] = self.request.user.username
        context['profile'] = self.get_profile()
        return context

    def form_valid(self, form):
        user = self.request.user
        data = form.cleaned_data
        user.first_name = data['full_name']
        user.email = data['email']
        user.save(update_fields=['first_name', 'email'])
        if data['pan_card'] != (self.get_initial()['pan_card'] or ''):
            get_or_create_account(user.username, description=user.first_name)
            Account.objects.filter(phone_number=user.username).update(pan_card=data['pan_card'] or None)

        profile, _created = DevoteeProfile.objects.get_or_create(user=user)
        profile.date_of_birth = data['date_of_birth']
        profile.is_married = bool(data['is_married'])
        profile.anniversary = data['anniversary'] if profile.is_married else None
        if data['remove_photo'] or data['photo']:
            profile.delete_photo()                       # never leave an old photo file behind
        if data['photo']:
            profile.photo.save(data['photo'].name, data['photo'], save=False)
        profile.save()
        messages.success(self.request, 'Your profile has been updated.')
        return super(ProfileView, self).form_valid(form)


class ProfilePasswordChangeView(BrandContextMixin, PasswordChangeView):
    template_name = 'password_change.html'
    form_class = DifferentPasswordChangeForm
    success_url = reverse_lazy('profile')

    def get_context_data(self, **kwargs):
        context = super(ProfilePasswordChangeView, self).get_context_data(**kwargs)
        context['must_change'] = needs_password_change(self.request.user)
        return context

    def form_valid(self, form):
        response = super(ProfilePasswordChangeView, self).form_valid(form)
        # the temporary password is gone: lift the "must change" flag
        self.request.user.groups.remove(*Group.objects.filter(name=MUST_CHANGE_PASSWORD_GROUP))
        messages.success(self.request, 'Your password has been changed.')
        return response


class GreetingsView(LoginRequiredMixin, BrandContextMixin, TemplateView):
    """Committee only: today's and the coming month's birthdays and anniversaries, each with a WhatsApp link."""
    template_name = 'greetings.html'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not is_committee_user(request.user):
            return redirect('home')
        return super(GreetingsView, self).dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super(GreetingsView, self).get_context_data(**kwargs)
        user = self.request.user
        mandir = get_user_mandir(user)
        today = greetings.today_india()
        items = greetings.upcoming(greetings.devotee_profiles_for(user), mandir.name if mandir else '', today, days=30)
        context.update({
            'mandir': mandir, 'mandirs': [mandir] if mandir else [], 'today': today,
            'today_items': [item for item in items if item['days_away'] == 0],
            'upcoming_items': [item for item in items if item['days_away'] > 0],
        })
        return context
