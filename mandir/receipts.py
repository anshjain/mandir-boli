# -*- coding: utf-8 -*-
"""
Payment receipts: creating them, the data they show, and the PDF.

``receipt_context`` is the single source for what a receipt says; the HTML page and the PDF both
render it, so they can never disagree.
"""
import os
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone

from mandir.models import Receipt, ReceiptItem

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fonts')

ONES = ['', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten', 'Eleven', 'Twelve',
        'Thirteen', 'Fourteen', 'Fifteen', 'Sixteen', 'Seventeen', 'Eighteen', 'Nineteen']
TENS = ['', '', 'Twenty', 'Thirty', 'Forty', 'Fifty', 'Sixty', 'Seventy', 'Eighty', 'Ninety']


def receipt_timezone():
    """Receipts show Indian time even though the server runs on UTC."""
    return ZoneInfo(getattr(settings, 'RECEIPT_TIMEZONE', 'Asia/Kolkata'))


def localize(moment):
    """An aware / naive (UTC) datetime in the receipt timezone."""
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, dt_timezone.utc)
    return moment.astimezone(receipt_timezone())


def amount_in_words(amount):
    """5100 -> 'Rupees Five Thousand One Hundred Only' (Indian lakh / crore grouping)."""
    amount = int(amount)
    if amount == 0:
        return 'Rupees Zero Only'

    def below_thousand(n):
        words = []
        if n >= 100:
            words.append(ONES[n // 100] + ' Hundred')
            n %= 100
        if n >= 20:
            words.append(TENS[n // 10] + (' ' + ONES[n % 10] if n % 10 else ''))
        elif n:
            words.append(ONES[n])
        return ' '.join(words)

    parts = []
    for unit, size in (('Crore', 10000000), ('Lakh', 100000), ('Thousand', 1000)):
        chunk, amount = divmod(amount, size)
        if chunk:
            parts.append(below_thousand(chunk) + ' ' + unit)
    if amount:
        parts.append(below_thousand(amount))
    return 'Rupees ' + ' '.join(parts) + ' Only'


def mask_pan(pan):
    """ABCDE1234F -> XXXXX1234F (a receipt is often forwarded; never print a full PAN)."""
    pan = (pan or '').strip()
    return 'X' * max(len(pan) - 5, 0) + pan[-5:] if pan else ''


def per_record_payment(records, partial_payment, paid_amount):
    """
    [(record, amount being paid towards it, balance left after paying)] computed *before* the records are
    updated, mirroring ``update_records``: a partial payment deducts ``paid_amount`` from the record, a full
    payment settles whatever is still due.
    """
    rows = []
    for record in records:
        due = record.remaining_amt or record.amount
        paying = paid_amount if partial_payment else due
        rows.append((record, paying, max(due - paying, 0)))
    return rows


@transaction.atomic
def create_receipt(mandir, account, name, phone_number, email, pan_card, payment_mode, reference, remark,
                   paid_on, rows, user=None):
    """Create the receipt and its lines. ``rows`` comes from ``per_record_payment``."""
    pan = (pan_card or '').strip()
    receipt = Receipt.objects.create(
        mandir=mandir, account=account, paid_by_name=(name or '').strip()[:255] or phone_number,
        phone_number=phone_number, email=email or '',
        pan_card=pan if pan and '*' not in pan else (account.pan_card or '' if account else ''),
        amount=sum(paying for _record, paying, _balance in rows),
        payment_mode=payment_mode or '', reference=(reference or '')[:255], remark=(remark or '')[:200],
        paid_on=paid_on, created_by=user if user and user.is_authenticated else None)
    ReceiptItem.objects.bulk_create([
        ReceiptItem(receipt=receipt, record=record, title=str(record.title)[:100], boli_date=record.boli_date,
                    boli_amount=record.amount, amount_paid=paying, balance=balance)
        for record, paying, balance in rows])
    return receipt


def receipt_context(receipt):
    """Everything a receipt shows, as plain values."""
    mandir = receipt.mandir
    paid_local = localize(receipt.paid_on)
    items = list(receipt.items.all())
    return {
        'receipt': receipt,
        'number': receipt.number,
        'date': paid_local.strftime('%d %b %Y'),
        'time': paid_local.strftime('%I:%M %p'),
        'mandir_name': mandir.name,
        'committee_name': mandir.committee_name or '',
        'mandir_place': ', '.join(p for p in (mandir.city, mandir.state, mandir.pin_code) if p),
        'mandir_phone': mandir.contract_number or '',
        'mandir_email': mandir.email or '',
        'name': receipt.paid_by_name,
        'phone': receipt.phone_number,
        'email': receipt.email,
        'pan': mask_pan(receipt.pan_card),
        'items': [{
            'title': item.title,
            'boli_date': item.boli_date.strftime('%d %b %Y') if item.boli_date else '-',
            'boli_amount': item.boli_amount,
            'paid': item.amount_paid,
            'balance': item.balance,
        } for item in items],
        'total': receipt.amount,
        'in_words': amount_in_words(receipt.amount),
        'mode': receipt.payment_mode,
        'reference': receipt.reference,
        'remark': receipt.remark,
    }


def format_rupees(value):
    """Indian digit grouping: 1234567 -> '12,34,567'."""
    digits = str(int(value))
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ','.join(groups + [tail])


# --------------------------------------------------------------------------------------------- PDF

GREEN = (27, 94, 32)
RED = (200, 16, 46)
INK = (34, 34, 34)
MUTED = (110, 110, 110)
LINE = (214, 205, 184)
PAPER = (255, 253, 245)


def build_receipt_pdf(receipt):
    """Return the receipt as PDF bytes (A4)."""
    from fpdf import FPDF

    ctx = receipt_context(receipt)
    pdf = FPDF(orientation='P', unit='mm', format='A4')
    pdf.set_margins(15, 15, 15)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_title('Payment receipt {}'.format(ctx['number']))
    pdf.set_author(ctx['mandir_name'])

    pdf.add_font('Noto', '', os.path.join(FONT_DIR, 'NotoSans-Regular.ttf'))
    pdf.add_font('Noto', 'B', os.path.join(FONT_DIR, 'NotoSans-Bold.ttf'))
    pdf.add_font('NotoDev', '', os.path.join(FONT_DIR, 'NotoSansDevanagari-Regular.ttf'))
    pdf.add_font('NotoDev', 'B', os.path.join(FONT_DIR, 'NotoSansDevanagari-Bold.ttf'))
    pdf.set_fallback_fonts(['NotoDev'])
    try:                                    # proper Devanagari conjuncts need HarfBuzz
        import uharfbuzz  # noqa: F401
        pdf.set_text_shaping(True)
    except ImportError:
        pass

    pdf.add_page()
    page_w = pdf.w - pdf.l_margin - pdf.r_margin

    def text(size=10, bold=False, color=INK):
        pdf.set_font('Noto', 'B' if bold else '', size)
        pdf.set_text_color(*color)

    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.4)

    # ---- header: logo + temple name
    top = 16
    logo_w = 0
    logo = getattr(receipt.mandir, 'logo', None)
    try:
        if logo and os.path.exists(logo.path):
            pdf.image(logo.path, x=15, y=top, w=22, h=22)
            logo_w = 26
    except Exception:                       # a missing / unreadable logo must never block a receipt
        logo_w = 0
    pdf.set_xy(15 + logo_w, top)
    text(15, True, GREEN)
    pdf.multi_cell(page_w - logo_w, 7, ctx['mandir_name'], align='C', new_x='LMARGIN', new_y='NEXT')
    text(9, False, MUTED)
    pdf.set_x(15 + logo_w)
    details = ' | '.join(p for p in (ctx['mandir_place'], ('Ph: ' + ctx['mandir_phone']) if ctx['mandir_phone'] else '',
                                     ctx['mandir_email']) if p)
    pdf.multi_cell(page_w - logo_w, 5, details, align='C', new_x='LMARGIN', new_y='NEXT')
    pdf.set_y(max(pdf.get_y(), top + 22 if logo_w else 0) + 3)

    # ---- title band
    pdf.set_fill_color(*GREEN)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font('Noto', 'B', 12)
    pdf.cell(page_w, 9, 'PAYMENT RECEIPT  |  भुगतान रसीद', fill=True, align='C', new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)

    # ---- number / date
    text(10, True)
    pdf.cell(page_w / 2, 6, 'Receipt No. / रसीद क्रमांक: ' + ctx['number'])
    pdf.cell(page_w / 2, 6, 'Date / दिनांक: {}, {}'.format(ctx['date'], ctx['time']), align='R',
             new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)

    # ---- received from
    def field(label, value):
        if not value:
            return
        text(9, False, MUTED)
        pdf.cell(38, 5.5, label)
        text(10, True)
        pdf.cell(page_w - 38, 5.5, value, new_x='LMARGIN', new_y='NEXT')

    field('Received from', ctx['name'])
    field('Mobile', '+91 ' + ctx['phone'])
    field('Email', ctx['email'])
    field('PAN', ctx['pan'])
    pdf.ln(3)

    # ---- items table
    widths = [10, 56, 28, 30, 28, 28]
    heads = ['#', 'Boli / बोली', 'Boli date', 'Boli amount', 'Paid now', 'Balance']
    pdf.set_fill_color(*PAPER)
    pdf.set_draw_color(*LINE)
    text(9, True, GREEN)
    for width, head in zip(widths, heads):
        pdf.cell(width, 7, head, border=1, fill=True, align='C' if head != 'Boli / बोली' else 'L')
    pdf.ln()
    text(9, False)
    for number, item in enumerate(ctx['items'], 1):
        cells = [str(number), item['title'], item['boli_date'],
                 '₹ ' + format_rupees(item['boli_amount']), '₹ ' + format_rupees(item['paid']),
                 '₹ ' + format_rupees(item['balance']) if item['balance'] else '-']
        aligns = ['C', 'L', 'C', 'R', 'R', 'R']
        for width, cell, align in zip(widths, cells, aligns):
            pdf.cell(width, 7, cell, border=1, align=align)
        pdf.ln()

    # ---- total
    pdf.ln(1)
    text(11, True)
    pdf.cell(sum(widths[:4]), 8, 'Total received / कुल प्राप्त राशि', align='R')
    text(12, True, RED)
    pdf.cell(sum(widths[4:]), 8, '₹ ' + format_rupees(ctx['total']), align='R', new_x='LMARGIN', new_y='NEXT')
    text(9, False, MUTED)
    pdf.multi_cell(page_w, 5, ctx['in_words'], align='R', new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)

    # ---- payment details
    field('Payment mode', ctx['mode'])
    field('Reference', ctx['reference'])
    if ctx['remark']:
        text(9, False, MUTED)
        pdf.cell(38, 5.5, 'Remark')
        text(10, False)
        pdf.multi_cell(page_w - 38, 5.5, ctx['remark'], new_x='LMARGIN', new_y='NEXT')

    # ---- footer (follows the content, so a long "pay all" receipt never overlaps it)
    pdf.ln(10)
    if pdf.get_y() > pdf.h - 36:
        pdf.add_page()
    text(10, True, GREEN)
    pdf.cell(page_w, 6, 'जय जिनेन्द्र! आपके सहयोग के लिए हार्दिक धन्यवाद।', align='C', new_x='LMARGIN', new_y='NEXT')
    if ctx['committee_name']:
        text(9, True, INK)
        pdf.cell(page_w, 5.5, ctx['committee_name'], align='C', new_x='LMARGIN', new_y='NEXT')
    text(8, False, MUTED)
    pdf.multi_cell(page_w, 4.2,
                   'This is a computer-generated receipt and does not need a signature. Payment details are as '
                   'reported at the time of payment and are subject to verification by the committee.',
                   align='C', new_x='LMARGIN', new_y='NEXT')

    if pdf.page == 1:                       # frame the receipt (single-page receipts only)
        pdf.rect(10, 10, pdf.w - 20, pdf.get_y() + 4 - 10)

    return bytes(pdf.output())


# ------------------------------------------------------------------------------------------- email

def receipt_filename(receipt):
    return '{}.pdf'.format(receipt.number)


def email_receipt(receipt, recipients, content, sender):
    """
    Email the receipt PDF (and the thank-you note) to ``recipients``. Returns True on success; a failure is
    swallowed on purpose: the payment has already been saved and the devotee can still download the receipt.
    """
    try:
        message = EmailMessage('Thanks for the Payment - Receipt {}'.format(receipt.number), content, sender,
                               [r for r in recipients if r])
        message.content_subtype = 'html'
        message.attach(receipt_filename(receipt), build_receipt_pdf(receipt), 'application/pdf')
        message.send()
    except Exception as exc:                # noqa: BLE001 - SMTP / PDF problems must not undo a payment
        print('RECEIPT EMAIL ERROR:', exc)
        return False
    Receipt.objects.filter(pk=receipt.pk).update(emailed_at=timezone.now())
    return True
