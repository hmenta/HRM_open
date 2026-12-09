"""Entrega de archivos MEDIA con control de acceso (sin exposición pública de /media/)."""

import mimetypes
import os

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404

from accounts.roles import ROLE_ADMIN, ROLE_OPERATOR, can_manage_employees, user_has_role
from employees.models import (
    AbsenceCertificateDocument,
    CompanySettings,
    Employee,
    EmployeeDocument,
)


def _user_employee(user):
    return getattr(user, 'employee_profile', None)


def _is_hr_staff(user):
    return user_has_role(user, ROLE_ADMIN, ROLE_OPERATOR)


def _can_access_employee(user, employee):
    if can_manage_employees(user):
        return True
    emp = _user_employee(user)
    return bool(emp and emp.id == employee.id)


def _file_response(file_field, as_attachment=False, download_name=None):
    if not file_field or not getattr(file_field, 'name', None):
        raise Http404
    try:
        handle = file_field.open('rb')
    except FileNotFoundError as exc:
        raise Http404 from exc

    content_type, _ = mimetypes.guess_type(file_field.name)
    filename = download_name or os.path.basename(file_field.name)
    return FileResponse(
        handle,
        as_attachment=as_attachment,
        filename=filename,
        content_type=content_type or 'application/octet-stream',
    )


def company_logo_view(request):
    """Logo corporativo: público a propósito (portal de empleo / branding)."""
    cfg = CompanySettings.load()
    if not cfg.logo:
        raise Http404
    return _file_response(cfg.logo)


@login_required
def employee_photo_view(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    if not _can_access_employee(request.user, employee):
        raise PermissionDenied
    if not employee.photo:
        raise Http404
    return _file_response(employee.photo)


@login_required
def employee_document_view(request, pk):
    doc = get_object_or_404(EmployeeDocument.objects.select_related('employee'), pk=pk)
    if not _can_access_employee(request.user, doc.employee):
        raise PermissionDenied
    return _file_response(doc.document, as_attachment=False, download_name=os.path.basename(doc.document.name))


@login_required
def absence_document_view(request, pk):
    doc = get_object_or_404(
        AbsenceCertificateDocument.objects.select_related('absence_certificate__employee'),
        pk=pk,
    )
    certificate = doc.absence_certificate
    if _is_hr_staff(request.user):
        return _file_response(doc.file)
    emp = _user_employee(request.user)
    if emp and certificate.employee_id == emp.id:
        return _file_response(doc.file)
    raise PermissionDenied
