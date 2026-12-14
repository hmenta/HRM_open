"""Vistas de Reclutamiento.

Secciones:
  * Tablero kanban de postulaciones por etapa (con movimiento por AJAX).
  * Búsquedas: listado con filtros y orden, alta, edición y detalle.
  * Postulantes: listado, alta, edición, ficha, CV (descarga, reemplazo y lectura con IA), notas por etapa, asignación a
    búsquedas y eliminación.
  * Portal público de postulación (sin sesión), con campo trampa y límite de envíos por IP.

Permisos: las vistas internas usan `role_required` (todos los roles para ver, solo EDIT_ROLES para modificar) y la baja de
postulantes `borrar_required`; ver recruitment/permissions.py. Los cambios de etapa siempre dejan un StageLog.
"""
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import HONEYPOT, CandidateForm, CvUploadForm, PortalApplyForm, PositionForm
from .models import Application, Candidate, Position, StageLog
from .permissions import (
    ALL_ROLES, EDIT_ROLES, borrar_busqueda_required, borrar_required, get_user_role, role_required,
)
from .services import (
    agente_habilitado, borrar_archivo_al_confirmar, eliminar_candidato, enrich_from_cv,
    reemplazar_cv, save_portal_candidate,
)
from .workflow import can_move, next_options


def _form_page(request, form, heading, cancel_url):
    """Muestra un formulario genérico con título y un botón «cancelar» que vuelve a `cancel_url`."""
    return render(request, "recruitment/form.html", {
        "form": form, "heading": heading, "cancel_url": cancel_url,
    })


# TABLERO KANBAN PARA EL PIPELINE DE SELECCIÓN

@role_required(*ALL_ROLES)
def kanban_board_view(request):
    """Tablero con una columna por etapa. Opcionalmente filtra por búsqueda (?position=<id>)."""
    apps = Application.objects.select_related("candidate", "position")
    position = request.GET.get("position", "")
    if position.isdigit():
        apps = apps.filter(position_id=position)
    apps = list(apps)
    columns = [
        (key, label, [a for a in apps if a.stage == key])
        for key, label in Application.Stage.choices
    ]
    return render(request, "recruitment/kanban_board.html", {
        "columns": columns,
        "positions": Position.objects.all(),
        "sel_position": position,
    })


@role_required(*EDIT_ROLES)
@require_POST
def update_stage_ajax(request, pk):
    """Mueve una postulación de columna (arrastrando en el tablero). Responde JSON: 200 si se movió, 400 si no se pudo."""
    application = get_object_or_404(Application, pk=pk)
    new_stage = request.POST.get("new_stage")

    if new_stage != application.stage and can_move(application.stage, new_stage):
        old_stage = application.stage
        with transaction.atomic():      # la etapa y su historial van juntos o no va ninguno
            application.stage = new_stage
            application.save()
            StageLog.objects.create(
                application=application,
                from_stage=old_stage,
                to_stage=new_stage,
                changed_by=request.user,
                comment="Movido en el tablero",
            )
        return JsonResponse({"status": "success", "message": "Etapa actualizada."})
    return JsonResponse({"status": "error", "message": "Transición no permitida."}, status=400)


# ---------- Búsquedas ----------

POSITIONS_PER_PAGE = 25
# Orden permitido en el listado de búsquedas (lista blanca: el valor de ?sort= nunca va directo a la consulta).
POSITION_SORT_FIELDS = {
    "title": "title", "client": "client", "status": "status", "vacancies": "vacancies",
    "apps": "n_apps", "start": "start_date", "closing": "closing_date", "created": "created_at",
}
POSITION_DATE_SORTS = {"start_date", "closing_date"}


def _sin_p(request):
    """Query string actual sin el número de página (para armar los enlaces de paginación)."""
    q = request.GET.copy()
    q.pop("p", None)
    return q.urlencode()


@role_required(*ALL_ROLES)
def position_list(request):
    """Listado de búsquedas con filtros (?q=, ?status=), orden por columna (?sort=, con «-» para descendente) y paginado (?p=)."""
    positions = Position.objects.select_related("owner").annotate(
        n_apps=Count("applications"),
        n_hired=Count("applications", filter=Q(applications__stage=Application.Stage.HIRED)),
    )
    q = request.GET.get("q", "").replace("\x00", "").strip()[:100]      # PostgreSQL rechaza NUL
    status = request.GET.get("status", "")
    sort = request.GET.get("sort", "")

    if q:
        positions = positions.filter(
            Q(title__icontains=q) | Q(client__icontains=q)
            | Q(description__icontains=q) | Q(requirements__icontains=q)
        )
    if status in Position.Status.values:
        positions = positions.filter(status=status)
    else:
        status = ""

    # Orden: solo se aceptan los de la lista blanca; cualquier otro valor cae en «más nuevas primero».
    desc = sort.startswith("-")
    clave = sort.lstrip("-")
    if clave not in POSITION_SORT_FIELDS:
        clave, desc, sort = "created", True, ""
    campo = POSITION_SORT_FIELDS[clave]
    if campo in POSITION_DATE_SORTS:     # las fechas vacías van siempre al final
        orden = F(campo).desc(nulls_last=True) if desc else F(campo).asc(nulls_last=True)
    else:
        orden = F(campo).desc() if desc else F(campo).asc()
    positions = positions.order_by(orden, "-pk")

    # Encabezados de columna ordenables: el enlace de cada una invierte el sentido si ya es la columna activa, y conserva los filtros.
    base = {k: v for k, v in (("q", q), ("status", status)) if v}
    columnas = []
    for key, label in (("title", "Título"), ("client", "Cliente / Área"), ("status", "Estado"),
                       ("vacancies", "Vacantes"), ("start", "Inicio"), ("closing", "Cierre"), ("apps", "Postulaciones")):
        activa = key == clave
        siguiente = f"-{key}" if (activa and not desc) else key
        columnas.append({
            "label": label, "query": urlencode({**base, "sort": siguiente}),
            "flecha": ("▼" if desc else "▲") if activa else "",
            "aria": ("descendente" if desc else "ascendente") if activa else "none",
        })

    page = Paginator(positions, POSITIONS_PER_PAGE).get_page(request.GET.get("p"))
    return render(request, "recruitment/positions.html", {
        "page": page, "positions": page.object_list, "sin_p": _sin_p(request),
        "q": q, "sel_status": status, "statuses": Position.Status.choices, "sort": sort, "columnas": columnas,
    })


@role_required(*EDIT_ROLES)
def position_create(request):
    """Alta de búsqueda; quien la crea queda como responsable."""
    form = PositionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        position = form.save(commit=False)
        position.owner = request.user
        position.save()
        messages.success(request, "Búsqueda creada.")
        return redirect("recruitment:position_detail", pk=position.pk)
    return _form_page(request, form, "Nueva búsqueda", reverse("recruitment:position_list"))


@role_required(*EDIT_ROLES)
def position_edit(request, pk):
    """Edición de una búsqueda existente."""
    position = get_object_or_404(Position, pk=pk)
    form = PositionForm(request.POST or None, instance=position)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Búsqueda actualizada.")
        return redirect("recruitment:position_detail", pk=position.pk)
    return _form_page(request, form, "Editar búsqueda", reverse("recruitment:position_list"))


@borrar_busqueda_required
def position_delete(request, pk):
    """Elimina una búsqueda con sus postulaciones e historial; los postulantes quedan. GET confirma, POST borra. Exige delete_position."""
    position = get_object_or_404(Position, pk=pk)
    if request.method == "POST":
        titulo = str(position)
        position.delete()       # Application y StageLog caen en cascada; Candidate no depende de Position
        messages.success(request, f"Búsqueda «{titulo}» eliminada, con sus postulaciones e historial.")
        return redirect("recruitment:position_list")
    return render(request, "recruitment/position_confirm_delete.html", {
        "position": position,
        "n_apps": position.applications.count(),
        "n_hired": position.applications.filter(stage=Application.Stage.HIRED).count(),
        "n_logs": StageLog.objects.filter(application__position=position).count(),
    })


@role_required(*ALL_ROLES)
def position_detail(request, pk):
    """Detalle de una búsqueda con sus postulaciones por etapa. `cupo_completo` avisa si las contrataciones cubren las vacantes."""
    position = get_object_or_404(Position, pk=pk)
    apps = list(position.applications.select_related("candidate"))
    columns = [
        (value, label, [a for a in apps if a.stage == value])
        for value, label in Application.Stage.choices
    ]
    hired = sum(1 for a in apps if a.stage == Application.Stage.HIRED)
    return render(request, "recruitment/position_detail.html", {
        "position": position, "columns": columns, "hired": hired,
        "cupo_completo": hired >= position.vacancies,
    })


# ---------- Postulantes ----------

@role_required(*ALL_ROLES)
def candidate_list(request):
    """Listado de postulantes (máximo 300) con búsqueda de texto (?q=, incluye el texto del CV) y filtros por búsqueda y etapa."""
    qs = Candidate.objects.all()
    q = request.GET.get("q", "").replace("\x00", "").strip()
    position = request.GET.get("position", "")
    stage = request.GET.get("stage", "")

    if q:
        qs = qs.filter(
            Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(email__icontains=q)
            | Q(current_title__icontains=q) | Q(skills__icontains=q) | Q(cv_text__icontains=q)
        )
    filtro_app = {}
    if position.isdigit():
        filtro_app["applications__position_id"] = position
    if stage in dict(Application.Stage.choices):
        filtro_app["applications__stage"] = stage
    if filtro_app:      # un solo filter: la búsqueda y la etapa deben cumplirse en la MISMA postulación
        qs = qs.filter(**filtro_app).distinct()

    return render(request, "recruitment/candidates.html", {
        "candidates": qs[:300],
        "q": q,
        "positions": Position.objects.all(),
        "stages": Application.Stage.choices,
        "sel_position": position,
        "sel_stage": stage,
    })


@role_required(*EDIT_ROLES)
def candidate_create(request):
    """Alta manual de un postulante. Si trae CV y el agente de IA está activo, se completan los campos vacíos desde el CV."""
    form = CandidateForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        candidate = form.save(commit=False)
        candidate.source = Candidate.Source.MANUAL
        candidate.save()
        if candidate.cv_file and agente_habilitado():
            enrich_from_cv(candidate)
        messages.success(request, "Postulante cargado.")
        return redirect("recruitment:candidate_detail", pk=candidate.pk)
    return _form_page(request, form, "Nuevo postulante", reverse("recruitment:candidate_list"))


@role_required(*EDIT_ROLES)
def candidate_edit(request, pk):
    """Edición de un postulante. Si se cambia el CV, se borra el archivo anterior al confirmar y (con IA activa) se vuelve a leer."""
    candidate = get_object_or_404(Candidate, pk=pk)
    cv_anterior = candidate.cv_file.name          # antes de que el formulario modifique la instancia
    storage = candidate.cv_file.storage
    form = CandidateForm(request.POST or None, request.FILES or None, instance=candidate)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            candidate = form.save()
            if "cv_file" in form.changed_data and cv_anterior and cv_anterior != candidate.cv_file.name:
                borrar_archivo_al_confirmar(storage, cv_anterior)
        if "cv_file" in form.changed_data and candidate.cv_file and agente_habilitado():
            enrich_from_cv(candidate)
        messages.success(request, "Postulante actualizado.")
        return redirect("recruitment:candidate_detail", pk=candidate.pk)
    return _form_page(
        request, form, 
        f"Editar postulante: {candidate}", 
        reverse("recruitment:candidate_detail", args=[candidate.pk])
    )

# Para desafectar a un candidato de una búsqueda: no se borra la postulación, pasa a la etapa «Baja».
@role_required(*EDIT_ROLES)
@require_POST
def application_delete(request, pk):
    """Desafecta al postulante de una búsqueda (la deja en «Baja» con su historial)."""
    application = get_object_or_404(Application, pk=pk)
    candidate_pk = application.candidate.pk
    position_title = application.position.title
    
    old_stage = application.stage
    
    # En lugar de borrar, pasamos la postulación a estado "baja" para conservar el historial
    application.stage = Application.Stage.BAJA
    application.save()
    
    # Registramos el movimiento en el historial (StageLog)
    StageLog.objects.create(
        application=application,
        from_stage=old_stage,
        to_stage=Application.Stage.BAJA,
        changed_by=request.user,
        comment="Candidato desafectado de la búsqueda",
    )
    
    messages.success(request, f"Candidato desafectado de la búsqueda '{position_title}' (historial conservado).")
    return redirect("recruitment:candidate_detail", pk=candidate_pk)

STAGE_NOTE_MAX = 2000      # largo máximo de la nota de una etapa
# Etapas en las que la postulación ya terminó: en la ficha se muestran aparte y solo para leer.
CLOSED_STAGES = (Application.Stage.BAJA, Application.Stage.NO_APLICA, Application.Stage.HIRED)


def _bloques_de_notas(app, solo_con_nota):
    """[(etapa, rótulo, texto)] de una postulación: las etapas con nota y, si se puede editar, también la actual."""
    notas = app.stage_notes if isinstance(app.stage_notes, dict) else {}
    bloques = []
    for value, label in Application.Stage.choices:
        texto = notas.get(value, "")
        if not isinstance(texto, str):
            texto = ""
        if texto or (not solo_con_nota and value == app.stage):
            bloques.append((value, label, texto))
    return bloques


@role_required(*ALL_ROLES)
def candidate_detail(request, pk):
    """Ficha del postulante: postulaciones activas (con acciones y notas), cerradas, historial de etapas y datos del CV."""
    candidate = get_object_or_404(Candidate, pk=pk)
    puede_editar = get_user_role(request.user) in EDIT_ROLES

    todas = list(candidate.applications.select_related("position"))
    # Las postulaciones cerradas/finalizadas no se operan: se listan aparte, solo lectura
    applications = [a for a in todas if a.stage not in CLOSED_STAGES]
    cerradas = [a for a in todas if a.stage in CLOSED_STAGES]

    for app in applications:
        app.next_options = next_options(app.stage)
        app.note_blocks = _bloques_de_notas(app, solo_con_nota=not puede_editar)
    for app in cerradas:
        app.note_blocks = _bloques_de_notas(app, solo_con_nota=True)

    # El historial (logs) sigue trayendo TODO el recorrido histórico del candidato sin perder nada
    logs = StageLog.objects.filter(application__candidate=candidate).select_related(
        "application__position", "changed_by"
    )

    positions_open = Position.objects.filter(status=Position.Status.OPEN)

    return render(request, "recruitment/candidate_detail.html", {
        "candidate": candidate,
        "applications": applications,
        "cerradas": cerradas,
        "logs": logs,
        "positions_open": positions_open,
        "agente_ia": agente_habilitado(),
        "nota_max": STAGE_NOTE_MAX,
        "cv_form": CvUploadForm(),
    })


@role_required(*EDIT_ROLES)
@require_POST
def application_save_stage_note(request, pk):
    """Guarda (o borra, si viene vacía) la nota de una etapa de la postulación. Se valida la etapa y el largo."""
    application = get_object_or_404(Application, pk=pk)
    stage = request.POST.get("stage", "")
    text = request.POST.get("note", "").strip()
    destino = redirect("recruitment:candidate_detail", pk=application.candidate_id)

    if stage not in Application.Stage.values:
        messages.error(request, "La etapa de la nota no es válida.")
        return destino
    if len(text) > STAGE_NOTE_MAX:
        messages.error(request, f"La nota supera los {STAGE_NOTE_MAX} caracteres.")
        return destino

    notas = dict(application.stage_notes) if isinstance(application.stage_notes, dict) else {}
    if text:
        notas[stage] = text
    else:
        notas.pop(stage, None)
    application.stage_notes = notas
    application.save(update_fields=["stage_notes", "updated_at"])
    messages.success(request, "Nota guardada." if text else "Nota borrada.")
    return destino


@role_required(*EDIT_ROLES)
@require_POST
def candidate_parse_cv(request, pk):
    """Botón «leer CV con IA» de la ficha: completa los campos vacíos y avisa el resultado con un mensaje."""
    candidate = get_object_or_404(Candidate, pk=pk)
    if not agente_habilitado():
        messages.error(request, "El lector de CV por IA no está habilitado.")
    elif not candidate.cv_file:
        messages.error(request, "El postulante no tiene CV adjunto.")
    else:
        ok, mensaje = enrich_from_cv(candidate)
        (messages.success if ok else messages.error)(request, mensaje)
    return redirect("recruitment:candidate_detail", pk=candidate.pk)


@role_required(*EDIT_ROLES)
@require_POST
def candidate_replace_cv(request, pk):
    """Reemplaza el CV del postulante por uno nuevo (validado igual que al cargarlo); el archivo viejo se elimina."""
    candidate = get_object_or_404(Candidate, pk=pk)
    form = CvUploadForm(request.POST, request.FILES)
    if form.is_valid():
        reemplazar_cv(candidate, form.cleaned_data["cv_file"])
        messages.success(request, "CV reemplazado. El anterior se eliminó.")
    else:
        messages.error(request, " ".join(form.errors.get("cv_file", ["No se pudo reemplazar el CV."])))
    return redirect("recruitment:candidate_detail", pk=candidate.pk)


@borrar_required
def candidate_delete(request, pk):
    """Elimina un postulante con todo lo suyo. Por GET pide confirmación; la baja se hace por POST. Exige delete_candidate."""
    candidate = get_object_or_404(Candidate, pk=pk)
    if request.method == "POST":
        nombre = str(candidate)
        eliminar_candidato(candidate)
        messages.success(request, f"Postulante «{nombre}» eliminado, con sus postulaciones e historial.")
        return redirect("recruitment:candidate_list")
    return render(request, "recruitment/candidate_confirm_delete.html", {
        "candidate": candidate,
        "n_apps": candidate.applications.count(),
        "n_logs": StageLog.objects.filter(application__candidate=candidate).count(),
    })


@role_required(*ALL_ROLES)
def candidate_cv(request, pk):
    """Descarga el archivo del CV (404 si no tiene o si el archivo ya no está en el disco)."""
    candidate = get_object_or_404(Candidate, pk=pk)
    if not candidate.cv_file:
        raise Http404("El candidato no tiene CV adjunto.")
    try:
        return FileResponse(candidate.cv_file.open("rb"), as_attachment=True)
    except FileNotFoundError:
        raise Http404("El archivo del CV no está en el servidor.")


@role_required(*EDIT_ROLES)
@require_POST
def assign_candidate_position(request, pk):
    """Postula al candidato a una búsqueda abierta.

    Si ya estaba activo en esa búsqueda solo avisa; si estaba en «Baja» o «No aplica» lo reactiva en «Nuevo»; si nunca
    estuvo, crea la postulación. Todo cambio deja registro en el historial.
    """
    candidate = get_object_or_404(Candidate, pk=pk)
    position_id = request.POST.get("position_id", "")

    if position_id.isdigit():
        position = get_object_or_404(Position, pk=position_id, status=Position.Status.OPEN)
        
        # Buscamos si ya existía una postulación previa (activa, dada de baja o cerrada) para esta búsqueda
        application = Application.objects.filter(candidate=candidate, position=position).first()
        
        if application and application.stage not in (Application.Stage.BAJA, Application.Stage.NO_APLICA):
            messages.info(request, f"El postulante ya está en la búsqueda '{position.title}' (etapa: {application.get_stage_display()}).")
        elif application:
            old_stage = application.stage
            # Si estaba dada de baja o cerrada, la reactivamos a la etapa "nuevo"
            application.stage = Application.Stage.NEW
            application.save()
            
            # Registramos el movimiento en el historial
            StageLog.objects.create(
                application=application,
                from_stage=old_stage,
                to_stage=Application.Stage.NEW,
                changed_by=request.user,
                comment="Candidato reasignado / reactivado en la búsqueda",
            )
            messages.success(request, f"Candidato reasignado a la búsqueda '{position.title}'.")
        else:
            # Si nunca estuvo postulado a esta búsqueda, creamos el registro nuevo
            application, nueva = Application.objects.get_or_create(
                candidate=candidate, position=position, defaults={"stage": Application.Stage.NEW},
            )
            if nueva:
                StageLog.objects.create(
                    application=application,
                    from_stage="",
                    to_stage=Application.Stage.NEW,
                    changed_by=request.user,
                    comment="Postulación creada",
                )
                messages.success(request, f"Candidato postulado exitosamente a '{position.title}'.")
            
    return redirect("recruitment:candidate_detail", pk=candidate.pk)


# ---------- Acciones de Flujo y Portal ----------

@role_required(*EDIT_ROLES)
@require_POST
def application_move(request, pk):
    """Cambia la etapa de una postulación desde la ficha (con comentario opcional) y registra el cambio en el historial."""
    application = get_object_or_404(Application, pk=pk)
    to_stage = request.POST.get("to_stage")
    # Se limita al largo del campo y se quita NUL: PostgreSQL rechaza lo que SQLite dejaba pasar.
    comment = request.POST.get("comment", "").replace("\x00", "").strip()[:StageLog._meta.get_field("comment").max_length]

    current_stage = str(application.stage).strip().lower()
    target_stage = str(to_stage).strip().lower()

    if target_stage == current_stage:
        messages.info(request, "La postulación ya está en esa etapa.")
    elif target_stage and can_move(current_stage, target_stage):
        old_stage = application.stage
        with transaction.atomic():      # la etapa y su historial van juntos o no va ninguno
            application.stage = target_stage
            application.save()
            StageLog.objects.create(
                application=application,
                from_stage=old_stage,
                to_stage=target_stage,
                changed_by=request.user,
                comment=comment,
            )
        messages.success(request, "¡Etapa actualizada con éxito!")
    else:
        messages.error(request, f"Transición no permitida de '{current_stage}' a '{target_stage}'.")

    return redirect("recruitment:candidate_detail", pk=application.candidate.pk)


# Límite de envíos del portal público (contados en la caché, que vive en la memoria del proceso).
PORTAL_MAX_ENVIOS = 5          # por dirección IP
PORTAL_VENTANA_SEG = 3600      # por hora


def _ip_cliente(request):
    """IP del cliente: nginx agrega la suya al final de X-Forwarded-For (lo anterior lo puede falsear el cliente)."""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return xff.split(",")[-1].strip() if xff else request.META.get("REMOTE_ADDR", "")


def _portal_o_404():
    """Hace que el portal responda 404 cuando está apagado (PORTAL_ENABLED=False)."""
    if not getattr(settings, "PORTAL_ENABLED", True):
        raise Http404("El portal de empleo no está habilitado.")


def portal_apply(request):
    """Formulario público de postulación (no pide sesión).

    Defensas: campo trampa (honeypot) para bots y tope de envíos por IP y por hora. Si todo sale bien, redirige a «gracias».
    """
    _portal_o_404()
    if request.method == "POST" and request.POST.get(HONEYPOT, "").strip():
        # Campo trampa lleno: es un bot. Se descarta en silencio mostrando la página de gracias.
        return redirect("recruitment:portal_thanks")
    form = PortalApplyForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        # Contador por IP en la caché: add() lo crea solo si no existe (con vencimiento) e incr() suma este envío.
        clave = f"portal-envios:{_ip_cliente(request)}"
        cache.add(clave, 0, PORTAL_VENTANA_SEG)
        if cache.incr(clave) > PORTAL_MAX_ENVIOS:
            form.add_error(None, "Se alcanzó el máximo de envíos por hora desde esta conexión. Probá más tarde.")
        else:
            save_portal_candidate({
                "first_name": form.cleaned_data["first_name"],
                "last_name": form.cleaned_data["last_name"],
                "email": form.cleaned_data["email"],
                "phone": form.cleaned_data.get("phone", ""),
                "cv_file": form.cleaned_data["cv_file"],
                "position": form.cleaned_data.get("position"),
            })
            return redirect("recruitment:portal_thanks")

    # Solo título y descripción: el campo «cliente» es interno y no se publica.
    abiertas = Position.vigentes().only("id", "title", "description").order_by("title")
    return render(request, "portal/apply.html", {
        "form": form, "abiertas": abiertas, "honeypot": HONEYPOT,
    })


def portal_thanks(request):
    """Página de agradecimiento después de postularse."""
    _portal_o_404()
    return render(request, "portal/thanks.html")
