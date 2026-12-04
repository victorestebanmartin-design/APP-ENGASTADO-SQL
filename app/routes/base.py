"""
Elementos compartidos por todos los módulos de rutas: el blueprint 'main',
el acceso a la base de datos y los helpers comunes.
"""
from flask import Blueprint, jsonify, current_app, has_app_context
from datetime import datetime
import os

import pandas as pd

try:
    from zoneinfo import ZoneInfo
    _TZ_LOCAL = ZoneInfo('Europe/Madrid')
except Exception:
    _TZ_LOCAL = None


# Blueprint compartido: todos los módulos registran sus rutas aquí, una sola
# vez, en el momento en que Python importa cada módulo por primera vez. Flask
# permite registrar el mismo objeto Blueprint en varias instancias de Flask
# (cada test crea su propia app), así que no hace falta recrearlo: si se
# recreara en cada init_routes(), los módulos de rutas (ya importados y
# cacheados por Python tras el primer test) seguirían decorando el blueprint
# viejo, y los tests posteriores al primero se quedarían sin rutas (404).
bp = Blueprint('main', __name__)


class _DBProxy:
    """Proxy al objeto DB de la app que atiende la petición.

    Permite que los módulos hagan 'from app.routes.base import db' en el
    momento del import, antes de que la base de datos esté inicializada.

    Dentro de una petición manda la BD de esa app: en el mismo proceso
    conviven la app de verdad y la del modo demo (app/demo.py), cada una con
    la suya. Fuera de contexto (hilos sin app_context) se usa la asignada en
    init_routes(), que es siempre la de verdad.
    """
    _real = None

    def __getattr__(self, name):
        if has_app_context():
            propia = current_app.extensions.get('db')
            if propia is not None:
                return getattr(propia, name)
        if _DBProxy._real is None:
            raise RuntimeError('Base de datos no inicializada (¿falta init_routes?)')
        return getattr(_DBProxy._real, name)


db = _DBProxy()


def set_db(db_real):
    """Apunta el proxy al objeto DB real (lo llama init_routes)."""
    _DBProxy._real = db_real


# ==================== MODULOS DE LA APP (permisos por operario) ====================
#
# Fuente unica de verdad de que modulos existen: la usan las casillas de
# permisos en Admin -> Operarios, el filtrado de la rejilla de /modules y el
# gate de login (requiere_operario, en app/auth.py). 'admin' esta incluido
# para controlar si el operario ve el boton de Admin en /modules; el panel
# de administracion en si esta protegido por su propio PIN, de forma ortogonal.
MODULOS_APP = {
    'engastado':     {'label': 'Engastado',      'endpoint': 'main.index_v3'},
    'mangueras':     {'label': 'Mangueras',       'endpoint': 'main.mangueras'},
    'manguitos':     {'label': 'Manguitos',       'endpoint': 'main.manguitos'},
    'admin':         {'label': 'Administración',  'endpoint': 'main.admin'},
    'produccion':    {'label': 'Producción',      'endpoint': None},  # popup Bonos+Ordenes
    'visualizacion': {'label': 'Visualización',   'endpoint': 'main.visualizacion'},
    'etiquetas':     {'label': 'Etiquetas',       'endpoint': 'main.etiquetas'},
    # Sin pantalla propia: habilita el botón «Generar bono» en Mangueras y
    # Manguitos. Como Admin, solo lo tiene quien lo recibe de forma explícita.
    'bonos':         {'label': 'Generar bonos',   'endpoint': None},
    # Calidad: report de trazabilidad y ensayos de tracción (configuración
    # e historial), lo que piden auditorías y clientes.
    'calidad':       {'label': 'Calidad',         'endpoint': 'main.calidad_pagina'},
    # Sin pantalla propia: quien lo tiene puede resolver un ensayo NOK
    # pasando su tarjeta (ver app/ensayos.py).
    'ensayos_supervisor': {'label': 'Supervisor de ensayos', 'endpoint': None},
}

# Módulos que NO se conceden a un operario sin permisos explícitos (NULL).
MODULOS_SOLO_EXPLICITOS = frozenset({'admin', 'bonos', 'calidad', 'ensayos_supervisor'})


def modulos_permitidos_de(modulos_permitidos_raw):
    """Parsea operarios.modulos_permitidos (JSON en texto, o None) a un set
    de slugs. None/valor invalido -> None, que significa "sin restriccion
    explicita" y se interpreta en la UI como "todos menos Administración"
    para no conceder admin por defecto tras migraciones. Una lista vacia
    explicita ('[]') si significa "ninguno"."""
    if modulos_permitidos_raw is None:
        return None
    try:
        import json as _json
        lista = _json.loads(modulos_permitidos_raw)
        if not isinstance(lista, list):
            return None
        return {m for m in lista if m in MODULOS_APP}
    except Exception:
        return None


def modulos_permitidos_operario(nombre):
    """Set de modulos que ese operario tiene permitidos.

    Devuelve el mismo criterio que usa la rejilla de /modules: sin permisos
    explicitos en BD (NULL) => todos menos 'admin', para no conceder el panel
    de administracion por defecto tras una migracion. Un operario inexistente
    o sin nombre no tiene ninguno.
    """
    from sqlalchemy import text as _text
    if not nombre:
        return set()
    with db.engine.connect() as conn:
        row = conn.execute(_text(
            "SELECT modulos_permitidos FROM operarios WHERE nombre=:n AND activo=1"
        ), {'n': nombre}).fetchone()
    if not row:
        return set()
    calculados = modulos_permitidos_de(row[0])
    if calculados is None:
        return {m for m in MODULOS_APP.keys() if m not in MODULOS_SOLO_EXPLICITOS}
    return calculados


def operario_puede(nombre, modulo):
    """True si ese operario puede entrar a ese modulo."""
    return modulo in modulos_permitidos_operario(nombre)


def puede_generar_bonos():
    """True si quien está en esta sesión tiene el permiso «bonos» (decide si
    Mangueras y Manguitos pintan el botón «Generar bono»)."""
    from flask import session
    return operario_puede(session.get('operario_actual'), 'bonos')


def _ahora_iso() -> str:
    """Hora local real (Europe/Madrid) en isoformat naive.

    El servidor (PythonAnywhere) corre en UTC; sin esto las fechas se guardaban
    2 horas por detrás. Devolvemos la hora local de España para que el report
    anote la hora real.
    """
    if _TZ_LOCAL is not None:
        return datetime.now(_TZ_LOCAL).replace(tzinfo=None).isoformat()
    return datetime.now().isoformat()


def _detectar_hoja(filepath: str) -> str:
    """Devuelve 'Format' si existe en el archivo, sino la primera hoja disponible."""
    # with: sin cerrarlo, el Excel se queda abierto hasta que pase el
    # recolector y en Windows no se puede sustituir ni borrar mientras tanto.
    with pd.ExcelFile(filepath) as xl:
        return 'Format' if 'Format' in xl.sheet_names else xl.sheet_names[0]


def allowed_file(filename):
    """Verificar si el archivo tiene una extensión permitida"""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in current_app.config['ALLOWED_EXTENSIONS']


def _ruta_upload_segura(nombre_archivo):
    """Ruta absoluta del archivo dentro de UPLOAD_FOLDER, o None si el
    nombre está vacío o intenta salirse de la carpeta (path traversal)."""
    nombre_archivo = (nombre_archivo or '').strip()
    if not nombre_archivo:
        return None
    base = os.path.abspath(current_app.config['UPLOAD_FOLDER'])
    ruta = os.path.abspath(os.path.join(base, nombre_archivo))
    if os.path.commonpath([ruta, base]) != base:
        return None
    return ruta


def _ruta_progreso_bono(nombre_bono):
    """Ruta del JSON de progreso de un bono, garantizada dentro de DATA_DIR.

    Neutraliza cualquier intento de path traversal en el nombre del bono:
    os.path.basename descarta separadores y '..', de modo que la ruta nunca
    se sale de la carpeta de datos. Siempre devuelve una ruta válida (no None),
    para que los llamadores no necesiten un guard extra.
    """
    base = os.path.abspath(current_app.config['DATA_DIR'])
    # Los nombres pueden llevar '/' (p. ej. "ZEFIRO 26/10"): se sustituye para
    # que no se lea como carpeta y dos bonos no acaben en el mismo fichero.
    nombre = (nombre_bono or '').replace('/', '_').replace('\\', '_')
    seguro = os.path.basename(f'progreso_bono_{nombre}.json')
    return os.path.join(base, seguro)


def _es_error_nombre_bono_duplicado(error):
    """Detectar si un IntegrityError proviene del UNIQUE de bonos.nombre"""
    mensaje = str(getattr(error, 'orig', error)).lower()
    return 'unique' in mensaje and 'bonos.nombre' in mensaje


def error_interno(e, mensaje_usuario='Error interno del servidor', status=500, clave='message'):
    """
    Maneja un error sin filtrar detalles internos al cliente.

    Genera un ID corto de error, registra el traceback completo en el log
    con ese ID, y devuelve un JSON genérico (sin str(e)) con la referencia.
    Por defecto responde 500; se puede pasar status=200 para endpoints cuyo
    JS no comprueba el código HTTP y trataría un 500 como fallo de red.
    El parámetro clave permite usar otra clave JSON (p.ej. 'error') cuando el
    consumidor lee el mensaje desde ahí en vez de 'message'.
    """
    import uuid
    error_id = uuid.uuid4().hex[:8]
    current_app.logger.exception(f"[{error_id}] {mensaje_usuario}: {e}")
    return jsonify({
        'success': False,
        clave: f'{mensaje_usuario} (ref: {error_id})'
    }), status
