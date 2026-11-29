# -*- coding: utf-8 -*-
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mandir.access import get_user_mandir, is_devotee
from mandir.models import Receipt
from mandir.receipts import (build_receipt_pdf, email_receipt, format_rupees, localize, receipt_context,
                             receipt_filename)


def receipts_visible_to(user):
    """
    Receipts this user may see: a devotee sees their own (matched on the mobile number they log in
    with); committee staff see those of their temple; superusers see everything.
    """
    queryset = Receipt.objects.select_related('mandir')
    if is_devotee(user):
        return queryset.filter(phone_number=user.username)
    if user.is_superuser:
        return queryset
    return queryset.filter(mandir=get_user_mandir(user))


def get_receipt_or_404(request, number):
    """404 (not 403) for somebody else's receipt, so numbers cannot be probed."""
    return get_object_or_404(receipts_visible_to(request.user).prefetch_related('items'), number=number)


def brand_context(request, **extra):
    mandir = get_user_mandir(request.user)
    context = {'mandir': mandir, 'mandirs': [mandir] if mandir else []}
    context.update(extra)
    return context


@login_required
def receipt_list(request):
    """A devotee's receipts, or (for the committee) the latest receipts with a number / mobile search."""
    query = (request.GET.get('q') or '').strip()
    receipts = receipts_visible_to(request.user)
    if query and not is_devotee(request.user):
        receipts = receipts.filter(Q(number__icontains=query) | Q(phone_number__icontains=query) |
                                   Q(paid_by_name__icontains=query))
    rows = [{'receipt': receipt, 'date': localize(receipt.paid_on).strftime('%d %b %Y'),
             'amount': format_rupees(receipt.amount),
             'titles': ', '.join(item.title for item in receipt.items.all())}
            for receipt in receipts.prefetch_related('items')[:100]]
    return render(request, 'receipts.html', brand_context(request, rows=rows, query=query))


@login_required
def receipt_detail(request, number):
    receipt = get_receipt_or_404(request, number)
    context = receipt_context(receipt)
    context.update(brand_context(request))
    context['total_display'] = format_rupees(receipt.amount)
    for item in context['items']:
        item.update(boli_amount_display=format_rupees(item['boli_amount']), paid_display=format_rupees(item['paid']),
                    balance_display=format_rupees(item['balance']))
    context['email_to'] = receipt.email or request.user.email
    return render(request, 'receipt_detail.html', context)


@login_required
def receipt_pdf(request, number):
    """Download the receipt (add ?inline=1 to open it in the browser instead)."""
    receipt = get_receipt_or_404(request, number)
    response = HttpResponse(build_receipt_pdf(receipt), content_type='application/pdf')
    disposition = 'inline' if request.GET.get('inline') else 'attachment'
    response['Content-Disposition'] = '{}; filename="{}"'.format(disposition, receipt_filename(receipt))
    return response


@login_required
@require_POST
def receipt_email(request, number):
    """Send the receipt again, to the address it was issued to (never to an address typed in a form)."""
    receipt = get_receipt_or_404(request, number)
    address = receipt.email or request.user.email
    if not address:
        messages.error(request, 'There is no email address on this receipt. Add one in your profile first.')
    elif email_receipt(receipt, [address], 'Please find your payment receipt {} attached.'.format(receipt.number),
                       '{} <{}>'.format(receipt.mandir.name, receipt.mandir.email or 'noreply@example.com')):
        messages.success(request, 'Receipt emailed to {}.'.format(address))
    else:
        messages.error(request, 'We could not send the email right now. Please download the receipt instead.')
    return redirect('receipt-detail', number=receipt.number)
