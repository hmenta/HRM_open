"""Reglas para mover una postulación de una etapa a otra.

Hoy se permite pasar a cualquier etapa válida (ver `can_move`); el mapa TRANSITIONS describe el flujo "ideal" del modelo anterior,
que ya no se aplica y se conserva como referencia.
"""
# Mapeo de transiciones del pipeline de selección
TRANSITIONS = {
    "nuevo": {"en_revision", "no_aplica"},
    "en_revision": {"entrevista_1", "no_aplica"},
    "entrevista_1": {"entrevista_2", "oferta", "no_aplica"},
    "entrevista_2": {"oferta", "no_aplica"},
    "psico": {"medico", "no_aplica"},
    "medico": {"oferta", "no_aplica"},
    "oferta": {"contratado", "baja"},
    "contratado": set(),
    "no_aplica": {"nuevo"},
    "baja": {"nuevo"},  # Permite reactivar
}


def can_move(current, target):
    """True si `target` es una etapa válida de Application.Stage. `current` hoy no se usa: se puede ir hacia adelante, atrás o reabrir."""
    from .models import Application
    if not target:
        return False
    valid_stages = [v for v, _ in Application.Stage.choices]
    # Permite moverse a cualquier etapa válida del sistema (hacia adelante, hacia atrás o reabrir)
    return target in valid_stages 
   
   # Modelo anterior de pipeline con avance hacia adelante o descarte del candidato.
   # if not current or not target:
   #     return False
   # c = str(current).strip().lower()
   # t = str(target).strip().lower()
   # return t in TRANSITIONS.get(c, set())


def next_options(current):
    """Etapas a las que se puede mover una postulación, como pares (valor, rótulo): hoy, todas (incluida la actual)."""
    from .models import Application
    #if not current:
    #    return []
    #c = str(current).strip().lower()
    #allowed_set = TRANSITIONS.get(c, set())
    return [(v, label) for v, label in Application.Stage.choices]