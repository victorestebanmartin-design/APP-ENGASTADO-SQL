"""Entrar y salir del modo práctica, reiniciar su copia y simular la tarjeta.

La mecánica (copia de la planta, app gemela, qué no se puede hacer en ella)
está en app/demo.py. Este blueprint lo registran las dos apps: /demo/salir
tiene que funcionar estando dentro, y /demo/entrar estando fuera.
"""
import hashlib
import json
from datetime import datetime
from urllib.parse import urlsplit

from flask import current_app, jsonify, redirect, request
from sqlalchemy import text

from app import demo
from app.auth import requiere_pin_admin
from app.routes.base import bp, db, error_interno


def _volver():
    """Solo rutas de esta misma app: nada de redirigir a otra web."""
    destino = request.args.get('volver') or '/'
    partes = urlsplit(destino)
    if partes.scheme or partes.netloc or not destino.startswith('/') or destino.startswith('//'):
        return '/'
    return destino


@bp.route('/demo/entrar')
def demo_entrar():
    gemelo = current_app.extensions.get('demo')
    if gemelo is not None:
        try:
            gemelo.obtener()   # la primera vez hace la copia: mejor fallar aquí que a medias
        except Exception as e:
            return error_interno(e, 'No se pudo preparar el modo práctica')
    respuesta = redirect(_volver())
    respuesta.set_cookie(demo.COOKIE, '1', max_age=demo.DURACION_COOKIE, samesite='Lax', httponly=True)
    return respuesta


@bp.route('/demo/salir')
def demo_salir():
    respuesta = redirect(_volver())
    respuesta.delete_cookie(demo.COOKIE)
    respuesta.delete_cookie(COOKIE_PUESTO_DEMO)
    return respuesta


# Puesto del que hace un equipo que no es puesto (el servidor, un portátil
# para enseñar la app) mientras practica. Cookie propia y no las del PC
# (puesto_pc_id, pc_modulo): esas las lee también la app de verdad, y
# practicar no puede reconfigurar el equipo. La lee _pc_identidad solo en la
# copia.
COOKIE_PUESTO_DEMO = 'demo_puesto'


@bp.route('/api/demo/estado', methods=['GET'])
def api_demo_estado():
    """Si esta pantalla está en práctica y de cuándo es la copia."""
    config = current_app.config
    datos = demo.copia_actual(config.get('DATA_DIR_REAL') or config['DATA_DIR'])
    return jsonify({'success': True, 'en_demo': bool(config.get('MODO_DEMO')),
                    'copia': datos, 'duracion_min': demo.DURACION_COOKIE // 60})


@bp.route('/api/demo/reiniciar', methods=['POST'])
@requiere_pin_admin
def api_demo_reiniciar():
    """Copia nueva de la planta. Solo desde la app de verdad (en la gemela
    está bloqueado: app/demo.py:_BLOQUEADAS)."""
    gemelo = current_app.extensions.get('demo')
    if gemelo is None:
        return jsonify({'success': False, 'error': 'El modo práctica no está disponible aquí'}), 409
    try:
        gemelo.reiniciar()
        return jsonify({'success': True, 'copia': demo.copia_actual(current_app.config['DATA_DIR'])})
    except Exception as e:
        return error_interno(e, 'No se pudo rehacer la copia del modo práctica')


# ── Tarjeta simulada (solo dentro de la demo) ───────────────────────────────

def _solo_en_demo():
    if not current_app.config.get('MODO_DEMO'):
        return jsonify({'success': False, 'error': 'Esto solo existe en el modo práctica'}), 404
    return None


@bp.route('/api/demo/puestos', methods=['GET'])
def api_demo_puestos():
    fuera = _solo_en_demo()
    if fuera:
        return fuera
    from app.routes.puestos import _pc_identidad
    with db.engine.connect() as conn:
        filas = conn.execute(text(
            "SELECT id, nombre FROM puestos WHERE COALESCE(activo, 1) = 1 ORDER BY nombre COLLATE NOCASE")).fetchall()
    modulo, puesto_id, puesto_nombre = _pc_identidad()
    return jsonify({'success': True, 'puestos': [{'id': f[0], 'nombre': f[1]} for f in filas],
                    'actual': {'modulo': modulo, 'puesto_id': puesto_id, 'puesto_nombre': puesto_nombre},
                    'elegido': request.cookies.get(COOKIE_PUESTO_DEMO) or None})


@bp.route('/api/demo/puesto', methods=['POST'])
def api_demo_puesto():
    """Hacer de un puesto mientras se practica (o dejar de hacerlo, sin id)."""
    fuera = _solo_en_demo()
    if fuera:
        return fuera
    puesto_id = ((request.get_json(silent=True) or {}).get('puesto_id') or '').strip()
    respuesta = jsonify({'success': True})
    if not puesto_id:
        respuesta.delete_cookie(COOKIE_PUESTO_DEMO)
        return respuesta
    with db.engine.connect() as conn:
        if not conn.execute(text("SELECT 1 FROM puestos WHERE id = :p"), {'p': puesto_id}).fetchone():
            return jsonify({'success': False, 'error': 'Ese puesto no existe en la copia'}), 404
    respuesta.set_cookie(COOKIE_PUESTO_DEMO, puesto_id, max_age=demo.DURACION_COOKIE,
                         samesite='Lax', httponly=True)
    return respuesta


@bp.route('/api/demo/operarios', methods=['GET'])
def api_demo_operarios():
    fuera = _solo_en_demo()
    if fuera:
        return fuera
    with db.engine.connect() as conn:
        filas = conn.execute(text(
            "SELECT nombre FROM operarios WHERE COALESCE(activo, 1) = 1 ORDER BY nombre COLLATE NOCASE")).fetchall()
    return jsonify({'success': True, 'operarios': [f[0] for f in filas]})


def _lector_de_este_pc(modulo, puesto_id, puesto_nombre, ip):
    """device_id del lector que le toca a este PC en la copia.

    Si el puesto no tiene lector (o no lo tenía cuando se copió) se da de alta
    uno de mentira en la copia: así practicar no depende del hardware."""
    from app.routes.operarios import _rfid_devices_file_path
    ruta = _rfid_devices_file_path()
    try:
        with open(ruta, encoding='utf-8') as f:
            devs = json.load(f)
    except (OSError, ValueError):
        devs = {}
    for device_id, dev in devs.items():
        if puesto_id and dev.get('puesto_id') == puesto_id and not dev.get('modulo'):
            return device_id
        if not puesto_id and dev.get('modulo') == modulo and (dev.get('pc_ip') or ip) == ip:
            return device_id
    device_id = 'demo' + hashlib.sha1(f'{puesto_id}|{modulo}|{ip}'.encode()).hexdigest()[:12]
    devs[device_id] = ({'puesto_id': puesto_id, 'puesto_nombre': puesto_nombre} if puesto_id
                       else {'modulo': modulo, 'pc_ip': ip})
    devs[device_id].update({'nombre': 'Lector simulado (modo práctica)',
                            'creado': datetime.now().isoformat(timespec='seconds')})
    with open(ruta, 'w', encoding='utf-8') as f:
        json.dump(devs, f, ensure_ascii=False, indent=2)
    return device_id


@bp.route('/api/demo/tarjeta', methods=['POST'])
def api_demo_tarjeta():
    """Hace como si el operario pasara su tarjeta por el lector de este puesto.

    Va por la misma ruta que la placa (api_engastado_v3_entrada), así que en
    la pantalla pasa exactamente lo mismo que con la tarjeta de verdad,
    rechazos incluidos (sin permisos, ya dentro en otro puesto…)."""
    fuera = _solo_en_demo()
    if fuera:
        return fuera
    from app.routes.operarios import api_engastado_v3_entrada
    from app.routes.puestos import _ip_cliente, _pc_identidad
    nombre = ((request.get_json(silent=True) or {}).get('operario') or '').strip()
    try:
        modulo, puesto_id, puesto_nombre = _pc_identidad()
        from app.routes.puestos import ROL_SERVIDOR
        if not modulo or modulo == ROL_SERVIDOR:
            # El servidor no tiene permiso de módulo: su «lector» rechazaría a
            # todos («Acceso denegado a Servidor»). Primero, de qué puesto hace.
            return jsonify({'success': False, 'elegir_puesto': True,
                            'error': 'Este equipo no es un puesto',
                            'consejo': 'Elige de qué puesto quieres hacer mientras practicas.'}), 409
        with db.engine.begin() as conn:
            fila = conn.execute(text(
                "SELECT id, tag_uid FROM operarios WHERE nombre = :n AND COALESCE(activo, 1) = 1"),
                {'n': nombre}).fetchone()
            if not fila:
                return jsonify({'success': False, 'error': 'No se encuentra ese operario en la copia',
                                'consejo': 'Si se dio de alta hace poco, reinicia la copia del modo práctica desde Admin.'}), 404
            tag = fila[1]
            if not tag:
                # Sin tarjeta grabada: una de mentira, solo en la copia.
                tag = 'DE' + hashlib.sha1(fila[0].encode()).hexdigest()[:10].upper()
                conn.execute(text("UPDATE operarios SET tag_uid = :t WHERE id = :id"), {'t': tag, 'id': fila[0]})
        device_id = _lector_de_este_pc(modulo, puesto_id, puesto_nombre, _ip_cliente())
        with current_app.test_request_context(
                '/api/puestos/engastado_v3/entrada', method='POST',
                json={'tag_uid': tag, 'device_id': device_id},
                environ_base={'REMOTE_ADDR': request.remote_addr or ''}):
            return api_engastado_v3_entrada()
    except Exception as e:
        return error_interno(e, 'No se pudo simular la tarjeta')
