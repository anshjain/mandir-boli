# -*- coding: utf-8 -*-
from __future__ import unicode_literals

from datetime import datetime
from itertools import groupby

import simplejson as json

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.contrib import messages
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.urls import reverse_lazy
from django.template.loader import get_template
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView
from django.views.generic.list import ListView
from django.views.generic.edit import FormView

from account.forms import PhoneOrUsernameAuthenticationForm
from account.models import Account, DevoteeProfile
from account.utils import get_or_create_account

from mandir.access import get_user_mandir, is_devotee
from mandir.constants import DAILE_MSG, WHATSAPP_MSG
from mandir.models import Mandir, Record, Promotion
from mandir.receipts import create_receipt, email_receipt, format_rupees, per_record_payment
from mandir.forms import SearchForm, EntryForm, ContactForm, PaymentForm, BoliRequestForm
from mandir.utils import (
    send_normal_sms,
    redirect_to_record,
    build_payment_detail,
    build_email_recipients,
    compute_paid_amount,
    update_records,
    update_pan_card,
)

from mandir.jain_calendar_views import (
    events_on, FESTIVALS_2026, KALYANAKS_2026,
    format_kalyanak, parse_date
)

Month_dict = {1: 'Jan', 2: 'Feb', 3: 'Mar', 4: 'Apr', 5: 'May', 6: "Jun",
              7: 'Jul', 8: 'Aug', 9: 'Sep', 10: 'Oct', 11: 'Nov', 12: 'Dec'}


class CustomLoginView(LoginView):
    """LoginView extended to pass active promotions to the login template."""
    template_name = 'login.html'
    authentication_form = PhoneOrUsernameAuthenticationForm
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from datetime import date as _d
        _today = _d.today()
        _mandir = Mandir.objects.filter(status=True, id=1).first()
        context['promotions'] = Promotion.objects.filter(
            mandir=_mandir,
            is_active=True,
            start_date__lte=_today,
            end_date__gte=_today,
        ).order_by('-priority', '-start_date')[:3] if _mandir else []
        context['mandirs'] = [_mandir] if _mandir else []
        return context


class HomeView(ListView):
    model = Mandir
    context_object_name = 'mandirs'
    template_name = 'temple_info.html'

    def get_context_data(self, **kwargs):
        context = super(HomeView, self).get_context_data(**kwargs)

        # Mandir object into the context
        if self.request.user.is_authenticated and not self.request.user.is_superuser:
            context['mandir'] = get_user_mandir(self.request.user)

        # Add upcoming Jain Calendar events (next 5)
        from datetime import date as _date
        _today = _date.today()
        _upcoming = []
        for ds, name, ftype in FESTIVALS_2026:
            d = parse_date(ds)
            if d >= _today:
                _upcoming.append({'date': ds, 'weekday': d.strftime('%A'), 'name': name, 'type': ftype})
        for ds, tirthankar, types in KALYANAKS_2026:
            d = parse_date(ds)
            if d >= _today:
                _upcoming.append({'date': ds, 'weekday': d.strftime('%A'), 'name': tirthankar + ' — ' + format_kalyanak(types), 'type': 'kalyanak'})
        _upcoming.sort(key=lambda x: parse_date(x['date']))
        context['upcoming_events'] = _upcoming[:6]
        context['today_events'] = events_on(_today)

        # Active promotions for the home page sidebar
        from datetime import date as _date_cls
        _today_date = _date_cls.today()
        # Get mandirs from context (queryset already set by get_queryset)
        _mandir_qs = self.get_queryset()
        _mandir_ids = list(_mandir_qs.values_list('id', flat=True))
        context['promotions'] = Promotion.objects.filter(
            mandir_id__in=_mandir_ids,
            is_active=True,
            start_date__lte=_today_date,
            end_date__gte=_today_date,
        ).order_by('-priority', '-start_date')[:3]

        return context

    def get_queryset(self):
        """
        Return 1 random mandir records registered.
        """
        return self.model.objects.filter(status=True).order_by('?')[:1]

    def render_to_response(self, context):
        """
        Override based on login user
        """
        if self.request.user.is_superuser:
            return redirect('admin:index')
        elif self.request.user.is_authenticated:
            return redirect('record-list')

        return super(HomeView, self).render_to_response(context)


class RecordListView(LoginRequiredMixin, ListView):
    """
    The Boli records page. Visitors must be logged in.

    * Devotee: always their own records (matched on the mobile number they log in with),
      pending first and paid history after. Any ``phone_number`` in the URL is ignored,
      so nobody can look at somebody else's records.
    * Committee: today's records for the temple, or the unpaid records of the mobile
      number typed into the search box (used to collect and mark payments at the temple).
    """
    model = Record
    form_class = SearchForm
    context_object_name = 'records'
    template_name = 'records.html'

    def get_mandir_info(self):
        """Get the mandir info."""
        return get_user_mandir(self.request.user)

    def get_search_phone(self):
        """Committee search: the 10-digit number in ?phone_number=, otherwise None."""
        form = self.form_class(self.request.GET)
        if form.is_valid():
            phone_number = form.cleaned_data['phone_number']
            if len(phone_number) == 10:
                return phone_number
        return None

    def get_pending_total(self, phone_number, exact):
        """Total still to be paid: unpaid records in full plus what remains on partly paid ones."""
        lookup = 'account__phone_number' if exact else 'account__phone_number__icontains'
        unpaid = self.model.objects.filter(paid=False, **{lookup: phone_number})
        full = unpaid.filter(remaining_amt=0).aggregate(Sum('amount'))['amount__sum'] or 0
        remaining = unpaid.aggregate(Sum('remaining_amt'))['remaining_amt__sum'] or 0
        return full + remaining

    def get_context_data(self, *args, **kwargs):
        context = super(RecordListView, self).get_context_data(*args, **kwargs)
        user = self.request.user
        devotee = is_devotee(user)

        phone_number = user.username if devotee else self.get_search_phone()
        if phone_number:
            context.update({'phone_number': phone_number,
                            'total_amt': self.get_pending_total(phone_number, exact=devotee)})

        mandir = self.get_mandir_info()
        month_data, month_range = [], ''

        # The monthly paid / not-paid chart covers the whole temple: committee only.
        if mandir and not devotee:
            month_data, month_range = self.get_month_details(mandir)

        if devotee:
            context['profile_incomplete'] = not DevoteeProfile.objects.filter(
                user=user, date_of_birth__isnull=False).exists()

        payment_form = PaymentForm(initial={'send_to': user.email} if devotee and user.email else None)
        context.update({'form': self.form_class(), 'mandir': mandir, 'mandirs': [mandir] if mandir else [],
                        'payment_form': payment_form, 'month_data': month_data, 'month_range': month_range,
                        "sms_message": WHATSAPP_MSG})

        return context

    def get_month_details(self, mandir):
        """
        Will return list of grouped by month and count of paid and not paid records..
        """
        records = self.model.objects.filter(mandir=mandir).only('boli_date', 'paid').order_by('boli_date')
        month_data = [[str('Month'), str('Paid'), str('Not Paid')]]
        if not records.exists():
            return month_data, ''
        first_month = str(Month_dict.get(records[0].boli_date.month))

        for k, g in groupby(records, key=lambda i: i.boli_date.month):
            paid = not_paid = 0
            month = str(Month_dict.get(k))
            for x in g:
                paid += 1 if x.paid else 0
                not_paid += 1 if not x.paid else 0
            month_data.append([month, paid, not_paid])

        return month_data, "{}-{}".format(first_month, month)

    def get_queryset(self):
        user = self.request.user
        if is_devotee(user):
            return (self.model.objects.filter(account__phone_number=user.username, paid=False)
                    .select_related('mandir', 'account', 'title')
                    .prefetch_related('receipt_items__receipt')
                    .order_by('paid', '-boli_date'))

        phone_number = self.get_search_phone()
        if phone_number:
            return self.model.objects.filter(account__phone_number__icontains=phone_number,
                                             paid=False).prefetch_related('receipt_items__receipt').order_by('-boli_date')

        # Default data will be displayed for two hours only after creation.
        mandir = self.get_mandir_info()
        return self.model.objects.filter(boli_date__date=datetime.today(), mandir=mandir).order_by('-boli_date')


@method_decorator(login_required, name='dispatch')
class EntryCreateView(LoginRequiredMixin, FormView):
    form_class = EntryForm
    model = Record
    template_name = 'entry.html'
    success_url = '/add/#entry'

    def dispatch(self, request, *args, **kwargs):
        if is_devotee(request.user):
            return redirect('raise-request')   # devotees add their own request instead
        return super(EntryCreateView, self).dispatch(request, *args, **kwargs)

    def get_context_data(self, *args, **kwargs):
        context = super(EntryCreateView, self).get_context_data(*args, **kwargs)

        # Mandir object into the context
        mandir = get_user_mandir(self.request.user)
        context.update({'mandir': mandir, 'mandirs': [mandir]})

        if 'phone_number' not in context:
            context['phone_number'] = ''
        if 'message' not in context:
            context['message'] = ''

        return context

    def form_valid(self, form):
        # check account present with phone number or not.
        account, created = Account.objects.get_or_create(
            phone_number=form.cleaned_data['phone_number'],
        )
        if created:
            account.description = form.cleaned_data['description']
            account.save()

        # hard code as of now
        mandir = get_user_mandir(self.request.user)
        amount = form.cleaned_data['amount']
        boil_date = form.cleaned_data['boli_date']
        title = form.cleaned_data['title']

        _, record_created = self.model.objects.get_or_create(
            mandir=mandir,
            account=account,
            title=title,
            description=form.cleaned_data['description'],
            amount=amount,
            boli_date=boil_date
        )
        context = self.get_context_data(form=EntryForm())

        if record_created:
            success_message = "Record saved successfully"
            sms_message = WHATSAPP_MSG.format(title, amount, boil_date, account.phone_number)
            context['phone_number'] = account.phone_number
            context['sms_message'] = sms_message

            if account.phone_number != '9999988888' and settings.SEND_SMS:
                message = DAILE_MSG.format(amount, boil_date)
                response = send_normal_sms(account.phone_number, message, sender='SHRSJM')
                if not response:
                    success_message += ", but message not sent"
            messages.success(self.request, "{} !!".format(success_message))

        return self.render_to_response(context)

    def form_invalid(self, form):
        # If the form is invalid, just render the form with errors
        return self.render_to_response(self.get_context_data(form=form))


class RaiseBoliCreateView(LoginRequiredMixin, FormView):
    form_class = BoliRequestForm
    model = Record
    template_name = 'raise_boli_request.html'
    error_url = '/raise-request/#entry'
    success_url = reverse_lazy('record-list')

    def get_initial(self):
        initial = super(RaiseBoliCreateView, self).get_initial()
        user = self.request.user
        if is_devotee(user):
            account = Account.objects.filter(phone_number=user.username).order_by('id').first()
            initial['phone_number'] = user.username
            initial['description'] = (account.description if account and account.description else user.first_name)
        return initial

    def get_form(self, form_class=None):
        form = super(RaiseBoliCreateView, self).get_form(form_class)
        if is_devotee(self.request.user):
            form.fields['phone_number'].widget.attrs['readonly'] = True
        return form

    def get_context_data(self, *args, **kwargs):
        context = super(RaiseBoliCreateView, self).get_context_data(*args, **kwargs)

        # Mandir object into the context
        mandir = Mandir.objects.filter(status=True, id=1).first()
        context.update({'mandir': mandir, 'mandirs': [mandir]})
        return context

    def form_valid(self, form):
        devotee = is_devotee(self.request.user)
        # A devotee can only raise requests for the number they registered with.
        phone_number = self.request.user.username if devotee else form.cleaned_data['phone_number']

        # check account present with phone number or not.
        account = get_or_create_account(phone_number, description=form.cleaned_data['description'])

        # hard code as of now
        mandir = Mandir.objects.filter(status=True, id=1).first()
        amount = form.cleaned_data['amount']

        vrat_name = form.cleaned_data['vrat_name']
        if vrat_name:
            boil_date = vrat_name.vrat_date
        else:
            boil_date = form.cleaned_data['boli_date']

        _, record_created = self.model.objects.get_or_create(
            mandir=mandir,
            account=account,
            title=form.cleaned_data['title'],
            description=form.cleaned_data['description'],
            amount=amount,
            boli_date=boil_date,
            request_by_user=True
        )
        if record_created:
            if settings.SEND_SMS:
                message = DAILE_MSG.format(amount, boil_date)
                send_normal_sms(phone_number, message, sender='SHRSJM')
            messages.success(self.request, "Your Boli request has been submitted.")
            url = reverse('record-list') + ("#record" if devotee else "?phone_number={}#record".format(phone_number))
            return HttpResponseRedirect(url)

        messages.info(self.request, "You have already submitted this request.")
        return super(RaiseBoliCreateView, self).form_valid(form)


def contact(request):
    form_class = ContactForm

    # new logic!
    if request.method == 'POST':
        form = form_class(data=request.POST)

        if form.is_valid():
            contact_name = request.POST.get('contact_name', '')
            contact_email = request.POST.get('contact_email', '')
            form_content = request.POST.get('message', '')

            # Email the profile with the
            # contact information
            template = get_template('contact_template.txt')

            context = {
                'contact_name': contact_name,
                'contact_email': contact_email,
                'form_content': form_content,
            }

            content = template.render(context)

            email = EmailMessage(
                "Feedback submitted on Punya Unday Funds", content,
                "Punya Unday Funds", ['jain.scs@gmail.com'],
                headers={'Reply-To': contact_email}
            )

            email.send()
            messages.success(request, "Thank you for contacting us !!")
            return redirect('contact-us')
        else:
            form_class = form
            messages.error(request, "Please provide correct email address !!")

    mandir = get_user_mandir(request.user)
    from datetime import date as _d
    _today = _d.today()
    _promotions = Promotion.objects.filter(
        mandir=mandir,
        is_active=True,
        start_date__lte=_today,
        end_date__gte=_today,
    ).order_by('-priority', '-start_date')[:3] if mandir else []
    return render(request, 'contact.html', {
        'form': form_class,
        'mandir': mandir,
        'mandirs': [mandir] if mandir else [],
        'promotions': _promotions,
    })


def get_all_records(phone_number, record_ids=None):
    """
    This method will take phone and record_ids to allow user to mark one or more than one record as paid
    Args:
        phone_number (string): Phone number.
        records_id (list): in case user want to mark more than one as paid.

    Return:
        name (string): user name
        amount (int): Amount paid
        mandir(object): Mandir object
        records (object): list of all records
    """
    # get record info
    records = []
    if not record_ids:
        records = Record.objects.filter(account__phone_number=phone_number, paid=False)
    else:
        for id in record_ids:
            record = get_object_or_404(Record, id=id, paid=False, account__phone_number=phone_number)
            records.append(record)

    description = records[0].account.description
    if not description:
        description = records[0].description

    name = description.split(',')[0]
    mandir = records[0].mandir

    # calculate total amount
    amounts = []
    for record in records:
        if record.remaining_amt:
            amt = record.amount - record.remaining_amt
            amounts.append(amt)
        else:
            amounts.append(record.amount)
    amount = sum(amounts)

    return name, mandir, amount, records


@login_required
def payment_complete(request):
    form_class = PaymentForm

    # A devotee can only settle their own records, whatever the form says; committee
    # staff name the mobile number they are collecting for.
    devotee = is_devotee(request.user)
    phone_number = request.user.username if devotee else request.POST.get('phone_number')
    back_to = None if devotee else phone_number   # devotees never carry a number in the URL

    if request.method == 'POST':
        form = form_class(data=request.POST)
        record_id = request.POST.get('record_id', '')

        if not form.is_valid():
            messages.error(request, f"There is something wrong: {form.errors}")
            return redirect_to_record(back_to)

        # Extract form data
        mod_pay = form.cleaned_data.get('payment_mode')
        devotee_email = form.cleaned_data.get('send_to')
        send_to = [devotee_email]
        id_details = form.cleaned_data.get('id_details')
        pan_card = form.cleaned_data.get('pan_card')
        partial_payment = form.cleaned_data.get('partial_payment') or 0
        remark = form.cleaned_data.get('remark')

        # derive record ids
        record_ids = record_id.split(",") if not (record_id == '01') else None

        try:
            # ---------- Load All Records ----------
            name, mandir, paid_amount, records = get_all_records(
                phone_number,
                record_ids=record_ids
            )

            # ---------- Prepare Email Context ----------
            mandir_email = mandir.email
            send_to = build_email_recipients(send_to, mandir_email)

            payment_detail = build_payment_detail(mod_pay, id_details)
            paid_amount = compute_paid_amount(records, partial_payment)
            if int(paid_amount) <= 0:
                raise ValueError("Payment amount must be greater than zero.")

            payment_date = datetime.now()
            account = records[0].account
            rows = per_record_payment(records, partial_payment, paid_amount)

            # ---------- Records, PAN and receipt are saved together (all or nothing) ----------
            with transaction.atomic():
                receipt = create_receipt(
                    mandir=mandir, account=account, name=name, phone_number=phone_number,
                    email=devotee_email, pan_card=pan_card, payment_mode=mod_pay, reference=id_details,
                    remark=remark, paid_on=timezone.now(), rows=rows, user=request.user)

                context = {
                    'name': name,
                    'mod_pay': mod_pay,
                    'payment_detail': payment_detail,
                    'amount': paid_amount,
                    'mandir': mandir,
                    'records': records,
                    'remark': remark,
                    'receipt': receipt,
                }

                # Render email message
                template = get_template('payment_template.txt')
                content = template.render(context)

                update_records(
                    records=records,
                    paid_amount=paid_amount,
                    partial_payment=partial_payment,
                    payment_date=payment_date,
                    transaction_id=id_details,
                    email_content=content
                )
                update_pan_card(records, pan_card)

        except Exception as e:
            messages.error(request, "Error updating the record. Please contact admin.")
            # Optional: log exception
            print("PAYMENT ERROR:", e)
            return redirect_to_record(back_to)

        # ---------- Email the receipt (best effort: the payment is already saved) ----------
        from_email = f"{mandir.name} <{mandir.email}>"
        if email_receipt(receipt, send_to, content, from_email):
            messages.success(request, f"Payment of ₹{format_rupees(receipt.amount)} recorded. "
                                      f"Receipt {receipt.number} has been emailed to {devotee_email}.")
        else:
            messages.warning(request, f"Payment of ₹{format_rupees(receipt.amount)} recorded. Receipt "
                                      f"{receipt.number} is ready below, but we could not email it right now.")
        return redirect('receipt-detail', number=receipt.number)

    return redirect_to_record(back_to)


class AboutView(TemplateView):
    template_name = 'about_us.html'

    def get_context_data(self, **kwargs):
        context = super(AboutView, self).get_context_data(**kwargs)

        # Mandir object into the context
        mandir = Mandir.objects.filter(status=True, id=1).first()
        if self.request.user.is_authenticated:
            mandir = get_user_mandir(self.request.user)
        context.update({'mandir': mandir, 'mandirs': [mandir]})

        # Active promotions for the sidebar
        from datetime import date as _d
        _today = _d.today()
        context['promotions'] = Promotion.objects.filter(
            mandir=mandir,
            is_active=True,
            start_date__lte=_today,
            end_date__gte=_today,
        ).order_by('-priority', '-start_date')[:3]
        return context


class ReturnView(TemplateView):
    template_name = 'return_policy.html'

    def get_context_data(self, **kwargs):
        context = super(ReturnView, self).get_context_data(**kwargs)

        # Mandir object into the context
        mandir = Mandir.objects.filter(status=True, id=1).first()
        if self.request.user.is_authenticated:
            mandir = get_user_mandir(self.request.user)
        context.update({'mandir': mandir, 'mandirs': [mandir]})
        return context


def ajax_single_account(request):
    """
    gets single item
    """
    if not request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return HttpResponse(json.dumps({'result': False}))

    # only for logged-in users, and a devotee may only look up their own number
    user = request.user
    phone_number = request.GET.get('phone_number', None)
    if not user.is_authenticated or (is_devotee(user) and phone_number != user.username):
        return HttpResponse(json.dumps({'result': False}), status=403)

    # get item from slug
    account = Account.objects.filter(phone_number=phone_number).order_by('id').first()
    if account is None:
        raise Http404
    return HttpResponse(json.dumps(
        {
            'result': True,
            'description': account.description,
        }))
