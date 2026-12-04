"""Registro de formación: quién ha hecho cada tutorial, cuándo y en qué versión.

Lo pide un cliente o una auditoría: «¿cómo sabéis que este operario sabe usar
la app?». Cada tutorial terminado deja una fila en `formacion_registros`, con el
nombre copiado (como el report de carros: si mañana se renombra al operario,
el registro sigue diciendo quién lo hizo).

Los registros viven SIEMPRE en la base de datos de verdad, también cuando el
tutorial se hace en el modo demo (app/demo.py): la práctica es de mentira, la
formación no. Por eso aquí se escribe con la ruta de `ruta_bd()`, que en la
demo apunta a la BD real.

Cada tutorial lleva su versión. Si se rehace un tutorial porque la pantalla ha
cambiado mucho, se sube su versión aquí y el informe marca a quien lo hizo con
la anterior como «versión anterior», sin borrarle lo que hizo.
"""
import sqlite3
from datetime import datetime

from flask import current_app


# Catálogo de tutoriales. `modulo` es el permiso de MODULOS_APP que lo hace
# obligatorio para un operario: el informe solo le pide los de sus módulos.
# `paginas`: rutas en las que el botón «?» lo ofrece. Además, todos se
# ofrecen en /login («pasa tu tarjeta») si el PC es de su módulo: el
# tutorial empieza por pasar la tarjeta. Los pasos (lo que se señala y se
# explica) están en static/js/tutoriales/<id>.js.
TUTORIALES = {
    'engastado': {'titulo': 'Engastado', 'modulo': 'engastado', 'version': 1, 'paginas': ['/v3']},
}


def de_la_pagina(ruta):
    """Ids de los tutoriales que se ofrecen en esa ruta."""
    if ruta == '/login':
        try:
            from app.routes.puestos import _pc_identidad
            modulo = _pc_identidad()[0]
        except Exception:
            return []
        return [t for t, d in TUTORIALES.items() if d['modulo'] == modulo]
    return [t for t, d in TUTORIALES.items()
            if any(ruta == p or ruta.startswith(p + '/') for p in d.get('paginas', ()))]


SQL_MIGRACION = """
    CREATE TABLE IF NOT EXISTS formacion_registros (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        operario_id      TEXT NOT NULL,
        operario_nombre  TEXT NOT NULL,
        tutorial         TEXT NOT NULL,
        tutorial_version INTEGER NOT NULL,
        en_demo          INTEGER NOT NULL DEFAULT 0,
        puesto_nombre    TEXT,
        completado_at    TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_formacion_operario
        ON formacion_registros(operario_id, tutorial);
"""


def ruta_bd():
    """BD donde se guarda la formación: la real, aunque estemos en la demo."""
    return current_app.config.get('FORMACION_DB_PATH') or current_app.config['DB_PATH']


def _conectar():
    conn = sqlite3.connect(ruta_bd(), timeout=10)
    conn.executescript(SQL_MIGRACION)
    return conn


def registrar(operario_nombre, tutorial, puesto_nombre=None):
    """Apunta un tutorial terminado. Devuelve (registro, error).

    El operario va por nombre, que es como lo conocen las pantallas (y como
    está en los logins). Se busca en la BD real: la de la demo es una copia y
    podría no tener a uno dado de alta después de reiniciarla."""
    if tutorial not in TUTORIALES:
        return None, 'Ese tutorial no existe'
    with _conectar() as conn:
        fila = conn.execute(
            "SELECT id, nombre FROM operarios WHERE nombre = ? AND COALESCE(activo, 1) = 1",
            ((operario_nombre or '').strip(),)).fetchone()
        if not fila:
            return None, 'No se encuentra ese operario (o está dado de baja)'
        registro = {
            'operario_id': fila[0],
            'operario_nombre': fila[1],
            'tutorial': tutorial,
            'tutorial_version': TUTORIALES[tutorial]['version'],
            'en_demo': 1 if current_app.config.get('MODO_DEMO') else 0,
            'puesto_nombre': puesto_nombre,
            'completado_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
        conn.execute(
            "INSERT INTO formacion_registros (operario_id, operario_nombre, tutorial, "
            "tutorial_version, en_demo, puesto_nombre, completado_at) VALUES "
            "(:operario_id, :operario_nombre, :tutorial, :tutorial_version, :en_demo, "
            ":puesto_nombre, :completado_at)", registro)
    return registro, None


def _tutoriales_de(modulos_raw):
    """Tutoriales que le tocan a un operario según sus módulos permitidos."""
    from app.routes.base import MODULOS_APP, MODULOS_SOLO_EXPLICITOS, modulos_permitidos_de
    modulos = modulos_permitidos_de(modulos_raw)
    if modulos is None:
        modulos = {m for m in MODULOS_APP if m not in MODULOS_SOLO_EXPLICITOS}
    return [t for t, d in TUTORIALES.items() if d['modulo'] in modulos]


def informe():
    """Estado de formación de todos los operarios activos.

    Por cada operario y cada tutorial que le toca: 'al_dia' (última vez con la
    versión vigente), 'version_anterior' o 'pendiente'. La última vez manda:
    repetirlo con la versión nueva lo pone al día.
    """
    with _conectar() as conn:
        operarios = conn.execute(
            "SELECT id, nombre, numero_empleado, modulos_permitidos FROM operarios "
            "WHERE COALESCE(activo, 1) = 1 ORDER BY nombre COLLATE NOCASE").fetchall()
        ultimos = {}
        for op_id, tut, ver, demo, puesto, cuando in conn.execute(
                "SELECT operario_id, tutorial, tutorial_version, en_demo, puesto_nombre, "
                "completado_at FROM formacion_registros ORDER BY completado_at"):
            ultimos[(op_id, tut)] = {'version': ver, 'en_demo': bool(demo),
                                     'puesto': puesto, 'fecha': cuando}
            ultimos.setdefault((op_id, '#veces_' + tut), 0)
            ultimos[(op_id, '#veces_' + tut)] += 1

    filas = []
    for op_id, nombre, numero, modulos_raw in operarios:
        cursos = []
        for tut in _tutoriales_de(modulos_raw):
            ultimo = ultimos.get((op_id, tut))
            if not ultimo:
                estado = 'pendiente'
            elif ultimo['version'] >= TUTORIALES[tut]['version']:
                estado = 'al_dia'
            else:
                estado = 'version_anterior'
            cursos.append({'tutorial': tut, 'titulo': TUTORIALES[tut]['titulo'],
                           'estado': estado, 'ultimo': ultimo,
                           'veces': ultimos.get((op_id, '#veces_' + tut), 0)})
        filas.append({'id': op_id, 'nombre': nombre, 'numero_empleado': numero,
                      'cursos': cursos})
    return {
        'tutoriales': [{'id': t, **d} for t, d in TUTORIALES.items()],
        'operarios': filas,
        'generado': datetime.now().strftime('%d/%m/%Y %H:%M'),
    }
