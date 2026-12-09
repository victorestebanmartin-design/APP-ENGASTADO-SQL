"""Buzón de decisiones de PythonAnywhere (PAW): aprobar o rechazar propuestas
de engastado desde PAW, y que se apliquen en el servidor de planta.

La copia de app/espejo_paw.py va en un solo sentido (planta → PAW) y PAW se
sustituye entera cada pocos minutos. Esto es la única vuelta, y solo para esa
acción:

**En PAW.** Con el PIN de Administración de PAW y el número de empleado de
quien decide, «Aprobar» o «Rechazar» no toca la copia ni el Excel: apunta la
decisión en ``data/buzon_paw.json``. Ese fichero no viaja en la copia, así que
la copia siguiente no lo borra. La propuesta se ve como «Enviada a planta».

**En planta.** Un hilo pregunta a PAW cada ``BUZON_PAW_SEGUNDOS`` (60) si hay
decisiones nuevas. Planta llama a PAW, no al revés: planta no abre ningún
puerto. Por cada una busca al operario real por su número de empleado, mira que
sea administrador y la aplica con ``resolver_engastado``, la misma función que
el botón de Admin. Contesta a PAW cómo ha ido y adelanta la copia para que se
vea enseguida.

Lo decidió planta: en PAW nadie puede entrar con su clave personal (la copia
las quita), así que vale el PIN de PAW más el número de empleado, y planta se
fía de ese número. Por eso queda escrito en la propuesta que se decidió desde
PythonAnywhere. Cada decisión lleva un id: si se corta la red a mitad, al
reintentar no se aplica dos veces (``buzon_paw_aplicadas.json``, en planta).
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import current_app, jsonify
from sqlalchemy import text

from app.estado_json import (actualizar as _json_actualizar, cargar as _json_cargar,
                             guardar as _json_guardar)

FICHERO_BUZON = 'buzon_paw.json'                  # en PAW: las decisiones
FICHERO_APLICADAS = 'buzon_paw_aplicadas.json'    # en planta: ya aplicadas
FICHERO_ESTADO = 'buzon_paw_estado.json'          # en planta: última consulta

TIPOS = ('engastado',)
_MAX_DECISIONES = 500
_TIMEOUT_S = 30
ORIGEN = 'Desde PythonAnywhere'

_RONDA = threading.Lock()


def _ahora():
    return datetime.now().isoformat(timespec='seconds')


def _ruta(app, nombre):
    return os.path.join(app.config['DATA_DIR'], nombre)


# ── PAW: apuntar decisiones ─────────────────────────────────────────────────

def _decisiones(app):
    return _json_cargar(_ruta(app, FICHERO_BUZON), {}).get('decisiones', [])


def _ultima_de(decisiones, tipo, propuesta_id):
    for decision in reversed(decisiones):
        if decision['tipo'] == tipo and decision['propuesta_id'] == propuesta_id:
            return decision
    return None


def _numero_empleado(datos):
    numero = datos.get('numero_empleado')
    if isinstance(numero, int):
        numero = str(numero)
    if not isinstance(numero, str) or not numero.strip() or len(numero.strip()) > 20:
        raise ValueError('Escribe tu número de empleado.')
    return numero.strip()


def encolar_desde_peticion(tipo, propuesta_id, datos):
    """Ruta de resolver en PAW: apunta la decisión en el buzón (202)."""
    from app.auth import sesion_admin_valida
    from app.routes.base import db, modulos_permitidos_de
    from app.routes.mangueras_propuestas import comentario_opcional
    if not sesion_admin_valida():
        return jsonify(success=False, error='Entra en Administración de PythonAnywhere con su PIN.'), 401
    accion = datos.get('accion')
    if accion not in ('aprobar', 'rechazar'):
        raise ValueError('Indica la decision.')
    motivo = comentario_opcional(datos)
    numero = _numero_empleado(datos)

    with db.engine.connect() as conn:
        propuesta = conn.execute(text(f'SELECT * FROM {tipo}_propuestas WHERE id=:id'),
                                 {'id': propuesta_id}).mappings().first()
        operario = conn.execute(text(
            'SELECT id, modulos_permitidos FROM operarios WHERE numero_empleado=:n AND activo=1'
        ), {'n': numero}).mappings().first()
    if not propuesta:
        return jsonify(success=False, error='Propuesta no encontrada.'), 404
    if propuesta['estado'] != 'pendiente':
        return jsonify(success=False, error='La propuesta ya fue resuelta.'), 409
    if not operario or 'admin' not in (modulos_permitidos_de(operario['modulos_permitidos']) or set()):
        return jsonify(success=False, error=f'El nº de empleado {numero} no es administrador en planta.'), 403
    if propuesta['autor_id'] == operario['id']:
        return jsonify(success=False, error='No puedes resolver tu propia propuesta.'), 403

    decision = {
        'id': uuid.uuid4().hex, 'tipo': tipo, 'propuesta_id': propuesta_id,
        'accion': accion, 'motivo': motivo, 'numero_empleado': numero,
        'pedida_at': _ahora(), 'estado': 'pendiente', 'resuelta_at': None, 'mensaje': None,
    }
    ya_pedida = []

    def _anadir(contenido):
        decisiones = contenido.setdefault('decisiones', [])
        previa = _ultima_de(decisiones, tipo, propuesta_id)
        if previa and previa['estado'] in ('pendiente', 'aplicada'):
            ya_pedida.append(previa)
            return contenido
        decisiones.append(decision)
        del decisiones[:-_MAX_DECISIONES]
        return contenido

    _json_actualizar(_ruta(current_app, FICHERO_BUZON), {}, _anadir)
    if ya_pedida:
        return jsonify(success=False, error='Ya hay una decisión enviada a planta para esta propuesta.'), 409
    return jsonify(success=True, encolada=True,
                   mensaje='Enviada a planta: se aplicará en un minuto o dos.'), 202


def anotar_en_propuestas(tipo, propuestas):
    """Añade a cada propuesta lo que dice el buzón de ella (``buzon``).

    Una decisión aplicada deja de enseñarse en cuanto llega la copia que ya
    trae la propuesta resuelta."""
    decisiones = _decisiones(current_app)
    for propuesta in propuestas:
        decision = _ultima_de(decisiones, tipo, propuesta['id'])
        if decision and propuesta['estado'] == 'pendiente':
            propuesta['buzon'] = {k: decision[k] for k in
                                  ('estado', 'accion', 'numero_empleado', 'pedida_at', 'resuelta_at', 'mensaje')}


def pendientes_para_planta(app):
    return [d for d in _decisiones(app) if d['estado'] == 'pendiente']


def registrar_resultado(app, decision_id, estado, mensaje):
    """Planta contesta cómo fue. Devuelve False si no existe esa decisión."""
    if estado not in ('aplicada', 'fallida'):
        raise ValueError('Estado no válido.')
    encontrada = []

    def _marcar(contenido):
        for decision in contenido.get('decisiones', []):
            if decision['id'] == decision_id:
                decision.update(estado=estado, resuelta_at=_ahora(), mensaje=str(mensaje or '')[:500])
                encontrada.append(decision)
        return contenido

    _json_actualizar(_ruta(app, FICHERO_BUZON), {}, _marcar)
    return bool(encontrada)


# ── Planta: recoger y aplicar ───────────────────────────────────────────────

def _base_paw(app):
    url = app.config.get('ESPEJO_PAW_URL') or ''
    return url.split('/api/', 1)[0]


def _segundos(app):
    try:
        return float(app.config.get('BUZON_PAW_SEGUNDOS', 60) or 0)
    except (TypeError, ValueError):
        return 60.0


def motivo_desactivado(app):
    """Por qué este servidor no recoge el buzón de PAW, o None si lo recoge."""
    from app.espejo_paw import motivo_desactivado as motivo_espejo
    if _segundos(app) <= 0:
        return 'Desactivado (BUZON_PAW_SEGUNDOS=0 en el .env).'
    return motivo_espejo(app)


def _peticion(app, ruta, cuerpo=None):
    from app.espejo_paw import _contexto_ssl, _token
    datos = None if cuerpo is None else json.dumps(cuerpo).encode('utf-8')
    req = Request(_base_paw(app) + ruta, data=datos, method='GET' if cuerpo is None else 'POST',
                  headers={'X-Deploy-Token': _token(), 'Content-Type': 'application/json'})
    with urlopen(req, timeout=_TIMEOUT_S, context=_contexto_ssl()) as resp:
        return json.loads(resp.read().decode('utf-8'))


def aplicar_decision(app, decision):
    """Aplica en planta una decisión del buzón. Devuelve (estado, mensaje).

    Idempotente por id: una decisión ya aplicada devuelve el resultado que
    tuvo, sin volver a tocar nada."""
    from app.routes.base import db, modulos_permitidos_de
    from app.routes.engastado_propuestas import RechazoResolver, resolver_engastado
    ruta = _ruta(app, FICHERO_APLICADAS)
    hecha = _json_cargar(ruta, {}).get(decision.get('id'))
    if hecha:
        return hecha['estado'], hecha['mensaje']

    if decision.get('tipo') not in TIPOS or decision.get('accion') not in ('aprobar', 'rechazar') \
            or not isinstance(decision.get('propuesta_id'), int):
        estado, mensaje = 'fallida', 'Decisión no válida.'
    else:
        with db.engine.connect() as conn:
            operario = conn.execute(text(
                'SELECT id, nombre, modulos_permitidos FROM operarios '
                'WHERE numero_empleado=:n AND activo=1'
            ), {'n': str(decision.get('numero_empleado') or '')}).mappings().first()
        if not operario or 'admin' not in (modulos_permitidos_de(operario['modulos_permitidos']) or set()):
            estado = 'fallida'
            mensaje = f"El nº de empleado {decision.get('numero_empleado')} no es administrador en planta."
        else:
            comentario = (decision.get('motivo') or '').strip()
            motivo = ORIGEN + (': ' + comentario if comentario else '')
            try:
                aplicados = resolver_engastado(decision['propuesta_id'], decision['accion'], motivo,
                                               {'id': operario['id'], 'nombre': operario['nombre']})
                estado = 'aplicada'
                mensaje = (f'Aprobada en planta ({aplicados} cable{"s" if aplicados != 1 else ""}).'
                           if decision['accion'] == 'aprobar' else 'Rechazada en planta.')
            except RechazoResolver as exc:
                estado, mensaje = 'fallida', str(exc)
            except Exception as exc:     # un Excel ilegible: que se vea en PAW
                app.logger.exception('Buzón de PAW: no se pudo aplicar %s', decision.get('id'))
                estado, mensaje = 'fallida', f'Error en planta: {exc}'

    def _guardar(contenido):
        contenido[decision.get('id')] = {'estado': estado, 'mensaje': mensaje, 'at': _ahora()}
        for vieja in sorted(contenido, key=lambda k: contenido[k]['at'])[:-_MAX_DECISIONES]:
            contenido.pop(vieja, None)
        return contenido

    _json_actualizar(ruta, {}, _guardar)
    return estado, mensaje


def hacer_ronda(app):
    """Recoge las decisiones de PAW, las aplica y contesta. Devuelve el estado
    guardado, o None si ya había una ronda en marcha."""
    if not _RONDA.acquire(blocking=False):
        return None
    try:
        estado = {'fecha': _ahora()}
        try:
            with app.app_context():
                pendientes = _peticion(app, '/api/internal/buzon-paw').get('decisiones', [])
                aplicadas = 0
                for decision in pendientes:
                    resultado, mensaje = aplicar_decision(app, decision)
                    aplicadas += resultado == 'aplicada'
                    _peticion(app, '/api/internal/buzon-paw/resultado',
                              {'id': decision.get('id'), 'estado': resultado, 'mensaje': mensaje})
            estado.update(ok=True, recibidas=len(pendientes), aplicadas=aplicadas)
            if aplicadas:
                app.logger.info('Buzón de PAW: %d decisión(es) aplicada(s)', aplicadas)
                from app.espejo_paw import hacer_ronda as mandar_copia
                mandar_copia(app)     # que PAW lo vea ya, sin esperar a la copia siguiente
        except HTTPError as e:
            estado.update(ok=False, detalle=f'PythonAnywhere ha respondido {e.code}.')
        except (URLError, OSError, ValueError) as e:
            estado.update(ok=False, detalle=f'No se llega a PythonAnywhere ({getattr(e, "reason", e)}).')
        _json_guardar(_ruta(app, FICHERO_ESTADO), estado)
        return estado
    finally:
        _RONDA.release()


def _bucle(app):
    from app.espejo_paw import ESPERA_ARRANQUE_S
    time.sleep(ESPERA_ARRANQUE_S)
    while True:
        try:
            hacer_ronda(app)
        except Exception:
            app.logger.exception('Buzón de PAW: fallo en esta ronda (se reintenta)')
        time.sleep(max(30, _segundos(app)))


def arrancar(app):
    """Lanza el hilo que recoge el buzón (daemon). Se llama desde run_sql.py."""
    motivo = motivo_desactivado(app)
    if motivo:
        app.logger.info('Buzón de PythonAnywhere: no se recoge. %s', motivo)
        return
    threading.Thread(target=_bucle, args=(app,), name='buzon-paw', daemon=True).start()
    app.logger.info('Buzón de PythonAnywhere: se recoge cada %s s', _segundos(app))
