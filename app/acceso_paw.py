"""Acceso privado a la copia de PythonAnywhere (PAW).

PAW enseña los datos de planta (anonimizados) a cualquiera que tenga la
dirección. Esto la cierra: sin un acceso vivo solo se ve la Visualización
(y lo que ella necesita para pintarse); todo lo demás manda a ``/acceso``.

Un acceso se consigue de dos formas, y siempre caduca:

* **Solicitud.** En ``/acceso`` se pone nombre y motivo. El navegador guarda
  un secreto en una cookie y espera. Un administrador la aprueba (en Admin de
  PAW, o en Admin de planta, que habla con PAW por el token de despliegue)
  eligiendo la duración, y ese mismo navegador entra solo: no hay código que
  mandar a nadie.
* **Código.** Un administrador lo crea en Admin (con nombre y duración), lo ve
  una sola vez y lo pasa por Teams o por teléfono.

Quien ya tiene sesión de Administración (PIN o usuario y contraseña) entra
sin más: por eso ``/admin/login`` y ``/admin/pin`` quedan abiertos.

Solo actúa con ``ESPEJO_RECEPTOR=1`` (y ``ACCESO_PAW`` no a 0). En planta no
hace nada. El fichero (``data/acceso_paw.json``) no viaja en la copia, así que
la copia siguiente no lo borra. De los secretos solo se guarda su sha256: son
aleatorios y largos, no contraseñas elegidas por personas.
"""
import hashlib
import hmac
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta

from flask import current_app, jsonify, redirect, request, url_for

from app.estado_json import actualizar as _json_actualizar, cargar as _json_cargar

FICHERO = 'acceso_paw.json'
COOKIE_ACCESO = 'acceso_paw'
COOKIE_SOLICITUD = 'acceso_paw_solicitud'

# (clave, texto, días)
DURACIONES = [
    ('1d', '1 día', 1),
    ('1s', '1 semana', 7),
    ('2s', '2 semanas', 14),
    ('1m', '1 mes', 30),
    ('3m', '3 meses', 90),
    ('6m', '6 meses', 180),
    ('1a', '1 año', 365),
]
DURACION_POR_DEFECTO = '1s'

_MAX_SOLICITUDES_PENDIENTES = 30
_MAX_GUARDADOS = 300
_SOLICITUD_VALIDA_DIAS = 7
_USO_CADA_S = 600            # última vez que se usó: se apunta como mucho cada 10 min
_CODIGO_ALFABETO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'   # sin 0/O ni 1/I

# Anti fuerza bruta de códigos y de solicitudes, por IP (en memoria)
_INTENTOS = {}
_INTENTOS_LOCK = threading.Lock()
_MAX_FALLOS = 10
_MAX_SOLICITUDES_IP = 5
_VENTANA_S = 15 * 60


# ── Utilidades ──────────────────────────────────────────────────────────────

def activo(app=None):
    app = app or current_app
    return bool(app.config.get('ESPEJO_RECEPTOR')) and bool(app.config.get('ACCESO_PAW', True))


def _ruta(app=None):
    app = app or current_app
    # La app gemela del modo práctica tiene otro DATA_DIR: el acceso es el real.
    return os.path.join(app.config.get('DATA_DIR_REAL') or app.config['DATA_DIR'], FICHERO)


def _ahora():
    return datetime.now()


def _iso(fecha):
    return fecha.isoformat(timespec='seconds')


def _hash(secreto):
    return hashlib.sha256(secreto.encode('utf-8')).hexdigest()


def _dias(duracion):
    for clave, _, dias in DURACIONES:
        if clave == duracion:
            return dias
    raise ValueError('Elige una duración de la lista.')


def _texto(valor, maximo, campo, obligatorio=True):
    if valor is None:
        valor = ''
    if not isinstance(valor, str):
        raise ValueError(f'{campo} no válido.')
    valor = ' '.join(valor.split())
    if obligatorio and not valor:
        raise ValueError(f'Falta {campo.lower()}.')
    if len(valor) > maximo:
        raise ValueError(f'{campo}: como mucho {maximo} caracteres.')
    return valor


def _ip():
    return (request.headers.get('X-Real-IP') or request.remote_addr or '?')[:64]


def _contar(clave, maximo):
    """Suma un intento de ``clave``; False si ya se pasó de ``maximo`` en la ventana."""
    ahora = time.time()
    with _INTENTOS_LOCK:
        recientes = [t for t in _INTENTOS.get(clave, []) if ahora - t < _VENTANA_S]
        if len(recientes) >= maximo:
            _INTENTOS[clave] = recientes
            return False
        recientes.append(ahora)
        _INTENTOS[clave] = recientes
        return True


def _bloqueada(clave, maximo):
    ahora = time.time()
    with _INTENTOS_LOCK:
        return len([t for t in _INTENTOS.get(clave, []) if ahora - t < _VENTANA_S]) >= maximo


def _datos():
    datos = _json_cargar(_ruta(), {})
    datos.setdefault('solicitudes', [])
    datos.setdefault('accesos', [])
    return datos


def _vivo(acceso, ahora=None):
    ahora = ahora or _ahora()
    return not acceso.get('revocado_at') and acceso['caduca_at'] > _iso(ahora)


def _recortar(lista):
    del lista[:-_MAX_GUARDADOS]


def _partir_cookie(valor):
    if not valor or '.' not in valor or len(valor) > 200:
        return None, None
    ident, secreto = valor.split('.', 1)
    return ident, secreto


# ── ¿Puede pasar esta petición? ─────────────────────────────────────────────

_PUBLICAS_PREFIJO = ('/static/', '/acceso', '/api/acceso-paw/publico/', '/api/internal/',
                     '/visualizacion')
_PUBLICAS_EXACTAS = {'/sw.js', '/favicon.ico', '/admin/login', '/admin/pin',
                     '/api/version/cambios'}
# Lo que la Visualización lee para pintarse (solo lectura)
_PUBLICAS_GET_PREFIJO = ('/api/bonos', '/api/excel/')


def es_publica(ruta, metodo):
    if ruta in _PUBLICAS_EXACTAS or ruta.startswith(_PUBLICAS_PREFIJO):
        return True
    return metodo in ('GET', 'HEAD') and ruta.startswith(_PUBLICAS_GET_PREFIJO)


def acceso_de_la_cookie():
    """El acceso vivo de la cookie de esta petición, o None."""
    ident, secreto = _partir_cookie(request.cookies.get(COOKIE_ACCESO))
    if not ident:
        return None
    ahora = _ahora()
    for acceso in _datos()['accesos']:
        if acceso['id'] == ident:
            if _vivo(acceso, ahora) and hmac.compare_digest(acceso['secreto_hash'], _hash(secreto)):
                _apuntar_uso(acceso, ahora)
                return acceso
            return None
    return None


def _apuntar_uso(acceso, ahora):
    ultimo = acceso.get('ultimo_uso')
    if ultimo and (ahora - datetime.fromisoformat(ultimo)).total_seconds() < _USO_CADA_S:
        return

    def _marcar(datos):
        for a in datos.get('accesos', []):
            if a['id'] == acceso['id']:
                a['ultimo_uso'] = _iso(ahora)
        return datos
    _json_actualizar(_ruta(), {}, _marcar)


def instalar(app):
    """Pone la puerta delante de todas las rutas (solo hace algo en PAW: se
    mira en cada petición, y en planta sale a la primera)."""
    @app.before_request
    def _puerta_de_acceso_paw():
        if not activo(app) or es_publica(request.path, request.method):
            return None
        from app.auth import sesion_admin_valida
        if sesion_admin_valida() or acceso_de_la_cookie():
            return None
        if request.path.startswith('/api/'):
            return jsonify(success=False, acceso_requerido=True,
                           error='Esta web es privada: pide acceso en /acceso.'), 401
        siguiente = request.full_path if request.query_string else request.path
        return redirect(url_for('main.acceso_paw', next=siguiente))


# ── Público: pedir acceso, esperar, entrar con código ──────────────────────

def _poner_cookie(respuesta, nombre, ident, secreto, caduca):
    segundos = max(60, int((caduca - _ahora()).total_seconds()))
    respuesta.set_cookie(nombre, f'{ident}.{secreto}', max_age=segundos, httponly=True,
                         secure=request.is_secure, samesite='Lax')
    return respuesta


def solicitar(datos):
    """Crea una solicitud. Devuelve (respuesta, código)."""
    nombre = _texto(datos.get('nombre'), 80, 'Nombre')
    motivo = _texto(datos.get('motivo'), 300, 'Motivo')
    if not _contar('sol:' + _ip(), _MAX_SOLICITUDES_IP):
        return jsonify(success=False, error='Demasiadas solicitudes desde aquí. Espera un rato.'), 429
    secreto = secrets.token_urlsafe(24)
    ahora = _ahora()
    solicitud = {'id': uuid.uuid4().hex[:12], 'nombre': nombre, 'motivo': motivo,
                 'creada_at': _iso(ahora), 'estado': 'pendiente', 'secreto_hash': _hash(secreto),
                 'resuelta_at': None, 'resuelta_por': None, 'acceso_id': None}
    llena = []

    def _anadir(contenido):
        lista = contenido.setdefault('solicitudes', [])
        if sum(s['estado'] == 'pendiente' for s in lista) >= _MAX_SOLICITUDES_PENDIENTES:
            llena.append(1)
            return contenido
        lista.append(solicitud)
        _recortar(lista)
        return contenido

    _json_actualizar(_ruta(), {}, _anadir)
    if llena:
        return jsonify(success=False, error='Hay demasiadas solicitudes sin contestar. Avisa al administrador.'), 429
    respuesta = jsonify(success=True, estado='pendiente')
    return _poner_cookie(respuesta, COOKIE_SOLICITUD, solicitud['id'], secreto,
                         ahora + timedelta(days=_SOLICITUD_VALIDA_DIAS)), 201


def estado_solicitud():
    """Cómo va la solicitud de este navegador. Si está aprobada, le da el acceso."""
    if acceso_de_la_cookie():
        return jsonify(success=True, estado='dentro'), 200
    ident, secreto = _partir_cookie(request.cookies.get(COOKIE_SOLICITUD))
    if not ident:
        return jsonify(success=True, estado='ninguna'), 200
    datos = _datos()
    solicitud = next((s for s in datos['solicitudes'] if s['id'] == ident), None)
    if not solicitud or not hmac.compare_digest(solicitud['secreto_hash'], _hash(secreto)):
        return jsonify(success=True, estado='ninguna'), 200
    if solicitud['estado'] != 'aprobada':
        return jsonify(success=True, estado=solicitud['estado'], nombre=solicitud['nombre']), 200
    acceso = next((a for a in datos['accesos'] if a['id'] == solicitud['acceso_id']), None)
    if not acceso or not _vivo(acceso):
        return jsonify(success=True, estado='caducada', nombre=solicitud['nombre']), 200
    respuesta = jsonify(success=True, estado='dentro', caduca_at=acceso['caduca_at'])
    _poner_cookie(respuesta, COOKIE_ACCESO, acceso['id'], secreto, datetime.fromisoformat(acceso['caduca_at']))
    respuesta.delete_cookie(COOKIE_SOLICITUD)
    return respuesta, 200


def entrar_con_codigo(datos):
    clave = 'cod:' + _ip()
    if _bloqueada(clave, _MAX_FALLOS):
        return jsonify(success=False, error='Demasiados códigos incorrectos. Espera 15 minutos.'), 429
    codigo = ''.join(ch for ch in str(datos.get('codigo') or '').upper() if ch.isalnum())
    if not codigo or len(codigo) > 40:
        return jsonify(success=False, error='Escribe el código.'), 400
    huella = _hash(codigo)
    for acceso in _datos()['accesos']:
        if acceso.get('origen') == 'codigo' and hmac.compare_digest(acceso['secreto_hash'], huella):
            if not _vivo(acceso):
                return jsonify(success=False, error='Ese código ya no vale: ha caducado o se ha retirado.'), 403
            respuesta = jsonify(success=True, caduca_at=acceso['caduca_at'])
            return _poner_cookie(respuesta, COOKIE_ACCESO, acceso['id'], codigo,
                                 datetime.fromisoformat(acceso['caduca_at'])), 200
    _contar(clave, _MAX_FALLOS)
    return jsonify(success=False, error='Código incorrecto.'), 403


# ── Administración (en PAW directamente, o desde planta por el token) ──────

def _publica(acceso):
    return {k: acceso.get(k) for k in ('id', 'nombre', 'origen', 'creado_at', 'creado_por',
                                       'caduca_at', 'ultimo_uso', 'revocado_at')}


def resumen():
    """Lo que enseña la pantalla de Accesos a PAW."""
    datos = _datos()
    ahora = _ahora()
    pendientes = [s for s in datos['solicitudes'] if s['estado'] == 'pendiente']
    resueltas = [s for s in datos['solicitudes'] if s['estado'] != 'pendiente'][-20:]
    limpiar = ('secreto_hash',)
    return {
        'pendientes': [{k: v for k, v in s.items() if k not in limpiar} for s in reversed(pendientes)],
        'resueltas': [{k: v for k, v in s.items() if k not in limpiar} for s in reversed(resueltas)],
        'accesos': [_publica(a) for a in reversed(datos['accesos']) if _vivo(a, ahora)],
        'duraciones': [{'clave': c, 'texto': t} for c, t, _ in DURACIONES],
        'duracion_por_defecto': DURACION_POR_DEFECTO,
    }


def contar_pendientes():
    return sum(s['estado'] == 'pendiente' for s in _datos()['solicitudes'])


def _nuevo_codigo():
    letras = ''.join(secrets.choice(_CODIGO_ALFABETO) for _ in range(12))
    return '-'.join(letras[i:i + 4] for i in range(0, 12, 4))


def accion(datos, por):
    """Aplica una acción de administración. Devuelve un dict con el resultado
    (o lanza ValueError con el motivo). ``por`` es quién la hace."""
    tipo = datos.get('tipo')
    por = _texto(por, 80, 'Quién') or 'Administración'
    ahora = _ahora()
    resultado = {}

    if tipo in ('aprobar', 'rechazar'):
        ident = str(datos.get('id') or '')
        dias = _dias(datos.get('duracion') or DURACION_POR_DEFECTO) if tipo == 'aprobar' else 0

        def _resolver(contenido):
            solicitud = next((s for s in contenido.get('solicitudes', []) if s['id'] == ident), None)
            if not solicitud:
                raise ValueError('Solicitud no encontrada.')
            if solicitud['estado'] != 'pendiente':
                raise ValueError('Esa solicitud ya está contestada.')
            solicitud.update(estado='aprobada' if tipo == 'aprobar' else 'rechazada',
                             resuelta_at=_iso(ahora), resuelta_por=por)
            if tipo == 'aprobar':
                acceso = {'id': uuid.uuid4().hex[:12], 'nombre': solicitud['nombre'], 'origen': 'solicitud',
                          'secreto_hash': solicitud['secreto_hash'], 'creado_at': _iso(ahora),
                          'creado_por': por, 'caduca_at': _iso(ahora + timedelta(days=dias)),
                          'ultimo_uso': None, 'revocado_at': None}
                contenido.setdefault('accesos', []).append(acceso)
                _recortar(contenido['accesos'])
                solicitud['acceso_id'] = acceso['id']
                resultado['caduca_at'] = acceso['caduca_at']
            return contenido

        _json_actualizar(_ruta(), {}, _resolver)
        return resultado

    if tipo == 'codigo':
        nombre = _texto(datos.get('nombre'), 80, 'Nombre')
        dias = _dias(datos.get('duracion') or DURACION_POR_DEFECTO)
        codigo = _nuevo_codigo()
        acceso = {'id': uuid.uuid4().hex[:12], 'nombre': nombre, 'origen': 'codigo',
                  'secreto_hash': _hash(codigo.replace('-', '')), 'creado_at': _iso(ahora),
                  'creado_por': por, 'caduca_at': _iso(ahora + timedelta(days=dias)),
                  'ultimo_uso': None, 'revocado_at': None}

        def _anadir(contenido):
            contenido.setdefault('accesos', []).append(acceso)
            _recortar(contenido['accesos'])
            return contenido

        _json_actualizar(_ruta(), {}, _anadir)
        return {'codigo': codigo, 'caduca_at': acceso['caduca_at']}

    if tipo == 'revocar':
        ident = str(datos.get('id') or '')

        def _revocar(contenido):
            acceso = next((a for a in contenido.get('accesos', []) if a['id'] == ident), None)
            if not acceso:
                raise ValueError('Acceso no encontrado.')
            acceso['revocado_at'] = _iso(ahora)
            acceso['revocado_por'] = por
            return contenido

        _json_actualizar(_ruta(), {}, _revocar)
        return resultado

    raise ValueError('Acción no válida.')
